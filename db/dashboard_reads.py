"""Time-bounded, stateless SELECTs for the Turso Cloud dashboard.

Native libSQL waits inside the cursor can block the Python interpreter. Keep
transactions, migrations, writes and non-dashboard clients on the native driver.
"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from db.backends import DictRow, TursoReadError

_REQUEST_SECONDS = 4.0
_RENDER_SECONDS = 12.0
_CURRENT = ContextVar("dashboard_http", default=None)


class _Rows:
    def __init__(self, result):
        names = [col["name"] for col in result["cols"]]
        rows = []
        for row in result["rows"]:
            if len(row) != len(names):
                raise ValueError("Incomplete dashboard row")
            rows.append(DictRow(names, [_decode(cell) for cell in row]))
        self.rows = iter(rows)

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)


def _decode(cell):
    kind = cell["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(cell["value"])
    if kind in ("float", "text"):
        return cell["value"]
    raise ValueError("Unsupported dashboard column type")


def _arg(value):
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, int):
        return {"type": "integer", "value": str(int(value))}
    raise TypeError("Unsupported dashboard query argument")


class _Reader:
    def __init__(self, host, token):
        self.endpoint = f"https://{host}/v2/pipeline"
        self.client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, follow_redirects=False,
        )
        self.loop = asyncio.new_event_loop()
        # Charge network time only. First-run DDL and chart computation
        # must not use up a later query's allowance.
        self.remaining = _RENDER_SECONDS

    def close(self):
        try:
            self.loop.run_until_complete(self.client.aclose())
        finally:
            self.loop.close()

    def execute(self, sql, params=()):
        # Only fixed, single SELECT statements from the dashboard repositories.
        if not re.match(r"\s*SELECT\s", sql, re.I) or ";" in sql:
            raise ValueError("Dashboard HTTP accepts a single SELECT")
        stmt = {"sql": sql, "args": [_arg(value) for value in params]}
        body = {"requests": [{"type": "execute", "stmt": stmt}, {"type": "close"}]}
        for attempt in range(2):
            started = time.monotonic()
            if self.remaining <= 0:
                raise TursoReadError("Dashboard read budget exhausted")
            try:
                response = self.loop.run_until_complete(asyncio.wait_for(
                    self.client.post(self.endpoint, json=body),
                    timeout=min(self.remaining, _REQUEST_SECONDS),
                ))
            except (asyncio.TimeoutError, httpx.TimeoutException):
                raise TursoReadError("Dashboard read timed out") from None
            except httpx.RequestError:
                if not attempt:
                    continue
                raise TursoReadError("Dashboard connection interrupted") from None
            finally:
                self.remaining -= time.monotonic() - started
            if response.status_code in (408, 429) or response.status_code >= 500:
                raise TursoReadError("Turso temporarily unavailable")
            if response.status_code != 200:
                raise DashboardAccessError(response.status_code)
            try:
                item = response.json()["results"][0]
                if item["type"] == "error":
                    raise DashboardQueryError(item["error"]["message"])
                return _Rows(item["response"]["result"])
            except (KeyError, IndexError, TypeError, ValueError):
                if not attempt:
                    continue
                raise TursoReadError("Incomplete dashboard response") from None


class DashboardAccessError(RuntimeError):
    pass


class DashboardQueryError(RuntimeError):
    pass


@contextmanager
def dashboard_http():
    readers = {}
    marker = _CURRENT.set(readers)
    try:
        yield
    finally:
        _CURRENT.reset(marker)
        for reader in readers.values():
            reader.close()


@contextmanager
def dashboard_read(db):
    readers = _CURRENT.get()
    match = re.fullmatch(r"(?:libsql|https)://([a-zA-Z0-9.-]+\.turso\.io)/?", db.turso_url or "")
    if readers is None or not db.uses_turso or not match:
        with db.connect() as conn:
            yield conn
        return
    key = (match[1], db.turso_auth_token)
    if key not in readers:
        readers[key] = _Reader(*key)
    yield readers[key]
