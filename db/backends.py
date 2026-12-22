"""SQLite (local) and Turso (libSQL) connection backends with sqlite3-compatible API."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_TLS = threading.local()
_DEADLINE: ContextVar[float | None] = ContextVar("collector_deadline", default=None)
_DASHBOARD_CONNECTIONS: ContextVar[dict | None] = ContextVar("dashboard_connections", default=None)


@contextmanager
def dashboard_connections():
    """Reuse idle Turso connections within one render, never across users or reruns."""
    idle = {}
    token = _DASHBOARD_CONNECTIONS.set(idle)
    try:
        yield
    finally:
        _DASHBOARD_CONNECTIONS.reset(token)
        for conn in idle.values():
            with suppress(Exception):
                conn.close()


@contextmanager
def write_deadline(expires_at: float):
    token = _DEADLINE.set(expires_at)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def _check_deadline() -> None:
    deadline = _DEADLINE.get()
    if deadline is not None and time.time() >= deadline:
        raise TimeoutError("Collector lease expired")


class TursoReadError(ValueError):
    """Transient dashboard transport failure, never a failed SQL statement."""


def transient_turso_error(exc: Exception) -> bool:
    """libSQL reports Hrana transport failures and SQL errors as ValueError."""
    if isinstance(exc, TursoReadError):
        return True
    message = str(exc).lower()
    return isinstance(exc, ValueError) and "hrana:" in message and any(
        marker in message for marker in (
            "tls handshake eof", "connection closed before message completed",
            "connection reset by peer", "connection timed out",
            "peer closed connection without sending tls close_notify",
        )
    )


class DictRow:
    """Row compatible with sqlite3.Row: index by int or column name."""

    __slots__ = ("_keys", "_values")

    def __init__(self, keys: Sequence[str], values: Sequence[Any]):
        self._keys = tuple(keys)
        self._values = tuple(values)

    def __getitem__(self, key: int | str):
        if isinstance(key, int):
            return self._values[key]
        idx = self._keys.index(key)
        return self._values[idx]

    def keys(self):
        return self._keys

    def get(self, key: str, default: Any = None) -> Any:
        if key not in self._keys:
            return default
        return self[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


class _CursorAdapter:
    """sqlite3 / libsql cursor with dict rows and iteration (libsql cursors are not iterable)."""

    def __init__(self, inner: Any, *, is_remote: bool, retry=None):
        self._inner = inner
        self._remote = is_remote
        self._retry = retry

    @property
    def lastrowid(self) -> int | None:
        return getattr(self._inner, "lastrowid", None)

    @property
    def rowcount(self) -> int:
        return int(getattr(self._inner, "rowcount", -1))

    def _adapt(self, row: Any) -> Any:
        if row is None:
            return None
        if hasattr(row, "keys"):
            return row
        desc = getattr(self._inner, "description", None) or []
        keys = [col[0] for col in desc]
        if keys and isinstance(row, (tuple, list)):
            return DictRow(keys, row)
        return row

    def _fetch(self, method):
        # A retry may discard an incomplete first fetch. Once any row was
        # returned to the caller, restarting this SELECT would duplicate rows.
        while True:
            retry, self._retry = self._retry, None
            try:
                return getattr(self._inner, method)()
            except ValueError as exc:
                if retry is None or not transient_turso_error(exc):
                    raise
                replacement = retry()
                if replacement is None:
                    raise
                self._inner, self._retry = replacement._inner, replacement._retry

    def fetchone(self) -> Any:
        return self._adapt(self._fetch("fetchone"))

    def fetchall(self) -> list[Any]:
        return [self._adapt(r) for r in self._fetch("fetchall")]

    def __iter__(self) -> Iterator[Any]:
        if not self._remote:
            for row in self._inner:
                yield self._adapt(row)
            return
        while True:
            row = self.fetchone()
            if row is None:
                break
            yield row


class SqliteConnectionWrapper:
    """Thin wrapper so Turso and SQLite share commit/execute surface."""

    def __init__(self, inner: Any, *, is_remote: bool):
        self._inner = inner
        self.is_remote = is_remote
        self._reconnect = None
        self._read_retries = 0
        self._statement = 0

    def execute(self, sql: str, params: Sequence[Any] | None = None):
        _check_deadline()
        if params is None:
            params = ()
        elif self.is_remote and not isinstance(params, tuple):
            params = tuple(params)
        self._statement += 1
        # Any write, explicit transaction or multi-statement SQL disarms
        # reconnect for the rest of this unit of work.
        if self._reconnect and (
            not re.match(r"\s*SELECT\s", sql, re.IGNORECASE)
            or ";" in sql.rstrip().removesuffix(";")
        ):
            self._reconnect = None
        reopen = False
        while True:
            try:
                if reopen:
                    self._inner = self._reconnect()._inner
                cur = self._inner.execute(sql, params)
                break
            except ValueError as exc:
                if not (self._reconnect and self._read_retries and transient_turso_error(exc)):
                    raise
                with suppress(Exception):
                    self.close()
                self._read_retries -= 1
                time.sleep(0.2 if self._read_retries else 0.6)
                _check_deadline()
                reopen = True
        if not self.is_remote:
            return cur
        if _tls_state().in_collection_cycle:
            # The collector shares a connection across nested operations.
            # Retain its existing first-statement-only retry rule.
            self._reconnect = None
        statement = self._statement
        reconnect = self._reconnect

        def retry_fetch():
            if (not reconnect or self._reconnect is not reconnect
                    or self._statement != statement or not self._read_retries):
                return None
            self._read_retries -= 1
            with suppress(Exception):
                self.close()
            time.sleep(0.2 if self._read_retries else 0.6)
            _check_deadline()
            self._inner = reconnect()._inner
            return self.execute(sql, params)

        return _CursorAdapter(cur, is_remote=True, retry=retry_fetch if reconnect else None)

    def executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]):
        _check_deadline()
        self._reconnect = None
        return self._inner.executemany(sql, params_seq)

    def executescript(self, script: str) -> None:
        _check_deadline()
        self._reconnect = None
        self._inner.executescript(script)

    def commit(self) -> None:
        _check_deadline()
        self._inner.commit()

    def rollback(self) -> None:
        self._inner.rollback()

    def close(self) -> None:
        self._inner.close()


@dataclass
class _ThreadConnState:
    conn: SqliteConnectionWrapper | None = None
    in_collection_cycle: bool = False


def _tls_state() -> _ThreadConnState:
    state = getattr(_TLS, "alpha_db", None)
    if state is None:
        state = _ThreadConnState()
        _TLS.alpha_db = state
    return state


def turso_credentials_from_config(config: dict[str, Any]) -> tuple[str | None, str | None]:
    db_cfg = config.get("database") or {}
    url = (db_cfg.get("turso_url") or "").strip() or None
    token = (db_cfg.get("turso_auth_token") or "").strip() or None
    return url, token


def _strip_wal_pragmas(script: str) -> str:
    lines = []
    for line in script.splitlines():
        stripped = line.strip().upper()
        if stripped.startswith("PRAGMA JOURNAL_MODE"):
            continue
        lines.append(line)
    return "\n".join(lines)


def _open_sqlite(db_path: Path) -> SqliteConnectionWrapper:
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return SqliteConnectionWrapper(conn, is_remote=False)


def _open_turso(url: str, auth_token: str) -> SqliteConnectionWrapper:
    try:
        import libsql_experimental as libsql  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "Turso is configured but libsql-experimental is not installed. "
            "Run: pip install libsql-experimental"
        ) from exc
    raw = libsql.connect(database=url, auth_token=auth_token)
    return SqliteConnectionWrapper(raw, is_remote=True)


def open_connection(
    *,
    db_path: Path,
    turso_url: str | None,
    turso_auth_token: str | None,
) -> SqliteConnectionWrapper:
    if turso_url and turso_auth_token:
        try:
            return _open_turso(turso_url, turso_auth_token)
        except ValueError as exc:
            if not transient_turso_error(exc):
                raise
            # No SQL has been submitted yet. Some driver versions connect
            # here, others delay the handshake until execute().
            time.sleep(0.2)
            _check_deadline()
            return _open_turso(turso_url, turso_auth_token)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return _open_sqlite(db_path)


def schema_init_key(
    db_path: Path,
    turso_url: str | None,
    turso_auth_token: str | None,
) -> str:
    if turso_url and turso_auth_token:
        return f"turso:{turso_url}"
    return str(db_path.resolve())


def prepare_schema_script(script: str, *, is_remote: bool) -> str:
    if is_remote:
        return _strip_wal_pragmas(script)
    return script


@contextmanager
def collection_cycle() -> Iterator[None]:
    state = _tls_state()
    if state.conn is not None:
        try:
            state.conn.close()
        except Exception:
            pass
        state.conn = None
    state.in_collection_cycle = True
    try:
        yield
    finally:
        state.in_collection_cycle = False
        if state.conn is not None:
            try:
                state.conn.close()
            except Exception:
                pass
            state.conn = None


def reset_thread_connection_state() -> None:
    """Test helper: drop thread-local DB reuse state."""
    state = _tls_state()
    if state.conn is not None:
        try:
            state.conn.close()
        except Exception:
            pass
    state.conn = None
    state.in_collection_cycle = False


@contextmanager
def managed_connection(
    *,
    db_path: Path,
    turso_url: str | None,
    turso_auth_token: str | None,
) -> Iterator[SqliteConnectionWrapper]:
    state = _tls_state()
    if state.in_collection_cycle:
        if state.conn is None:
            state.conn = open_connection(
                db_path=db_path,
                turso_url=turso_url,
                turso_auth_token=turso_auth_token,
            )
        conn = state.conn
        if conn.is_remote and turso_url and turso_auth_token:
            conn._reconnect = lambda: _open_turso(turso_url, turso_auth_token)
            conn._read_retries = 1
        try:
            yield conn
            conn.commit()
        except Exception:
            if conn.is_remote:
                state.conn = None
                with suppress(Exception):
                    conn.rollback()
                with suppress(Exception):
                    conn.close()
            else:
                conn.rollback()
            raise
        return

    idle = _DASHBOARD_CONNECTIONS.get() if turso_url and turso_auth_token else None
    key = (turso_url, turso_auth_token)
    # A nested checkout must never borrow another block's active transaction.
    conn = idle.pop(key, None) if idle is not None else None
    if conn is None:
        conn = open_connection(
            db_path=db_path,
            turso_url=turso_url,
            turso_auth_token=turso_auth_token,
        )
    if conn.is_remote and turso_url and turso_auth_token:
        conn._reconnect = lambda: _open_turso(turso_url, turso_auth_token)
        conn._read_retries = 2
    try:
        yield conn
        conn._reconnect = None
        conn.commit()
    except BaseException:
        conn._reconnect = None
        # Cleanup on a broken transport must not mask the original error.
        with suppress(Exception):
            conn.rollback()
        with suppress(Exception):
            conn.close()
        raise
    else:
        if idle is not None and key not in idle:
            idle[key] = conn
        else:
            conn.close()


def is_turso_configured(turso_url: str | None, turso_auth_token: str | None) -> bool:
    return bool(turso_url and turso_auth_token)
