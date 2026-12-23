"""Inject transport failures into local libSQL. No production network or credentials."""

import asyncio
import json
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from dashboard import bootstrap, db_cache
from dashboard.labels_util import load_labels
from db import backends, dashboard_reads
from db.models import Database
from db.timezone import now_iso

TLS = "Hrana: `http error: `error trying to connect: tls handshake eof``"
BODY_EOF = (
    "Hrana: `cursor error: `cursor error: `error reading a body from connection: "
    "peer closed connection without sending TLS close_notify: "
    "https://docs.rs/rustls/latest/rustls/manual/_03_howto/index.html#unexpected-eof```"
)
APP = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    import libsql_experimental as libsql

    db = Database(tmp_path / "unused.db", turso_url=f"libsql://{tmp_path.name}.invalid",
                  turso_auth_token="test")
    faults = SimpleNamespace(queries=[], remaining=0, match="", failures=0, opens=0, writes=0, error=TLS, fetch=None)

    class Local:
        def __init__(self):
            self.raw = libsql.connect(database=str(tmp_path / "dashboard.db"))

        def execute(self, sql, params=()):
            query = " ".join(sql.split())
            faults.queries.append(query)
            if not query.startswith("SELECT"):
                faults.writes += 1
            if faults.remaining and faults.match in query:
                faults.remaining -= 1
                faults.failures += 1
                if faults.fetch:
                    cursor = self.raw.execute(sql, params)

                    def fail():
                        cursor.fetchone()  # The driver consumed part of the result.
                        raise ValueError(faults.error)

                    wrapped = SimpleNamespace(description=cursor.description, fetchone=cursor.fetchone)
                    setattr(wrapped, faults.fetch, fail)
                    return wrapped
                raise ValueError(faults.error)
            return self.raw.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.raw, name)

    def connect(*_):
        faults.opens += 1
        return backends.SqliteConnectionWrapper(Local(), is_remote=True)

    monkeypatch.setattr(backends, "_open_turso", connect)
    db.init_schema()
    with db.connect() as conn:
        db.ensure_bootstrap_started(conn)
        for symbol in ("AAA", "BBB"):
            tid = db.upsert_token(conn, dict(alpha_id=symbol, symbol=symbol, chain_id="56",
                                             contract_address=symbol))
            db.insert_snapshot(conn, dict(token_id=tid, captured_at=now_iso(), price=123.0,
                                          market_cap=1000, top10_pct=95.0, has_futures=1,
                                          funding_rate=0.0001, holders=100))
    monkeypatch.setattr(bootstrap, "init_db", lambda: (db, {}, load_labels()))
    monkeypatch.setattr(db_cache, "get_db", lambda _, *, dashboard: db)
    monkeypatch.setattr(db_cache, "load_config", lambda: {})
    return db, faults


def test_screenshot_query_reconnects(dashboard):
    db, faults = dashboard
    faults.match = "SELECT * FROM tokens WHERE 1=1"
    faults.remaining = 1
    before = faults.opens
    with db.connect() as conn:
        assert [r["symbol"] for r in db.get_tokens(conn, include_offline=True)] == ["AAA", "BBB"]
    assert faults.opens == before + 2 and faults.failures == 1


def test_later_read_and_write_safety(dashboard):
    db, faults = dashboard
    faults.match = "SELECT 2"
    faults.remaining = 2
    with db.connect() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
        assert conn.execute("SELECT 2").fetchone()[0] == 2
    assert faults.failures == 2
    faults.remaining = 3
    with pytest.raises(ValueError, match="handshake"), db.connect() as conn:
        db.set_meta(conn, "example", "1")
        conn.execute("SELECT 2")
    assert faults.remaining == 2
    faults.match = "INSERT"
    with pytest.raises(ValueError, match="handshake"), db.connect() as conn:
        db.set_meta(conn, "example", "2")
    assert faults.remaining == 1
    faults.match = "SELECT"
    faults.error = "Hrana: SQL error: no such table"
    with pytest.raises(ValueError, match="SQL error"), db.connect() as conn:
        conn.execute("SELECT 1")
    assert faults.remaining == 0


def test_app_cold_failure_retry_then_cached_analysis(dashboard):
    _, faults = dashboard
    faults.match = "SELECT json_group_array(json_array("
    faults.remaining = 10
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception and faults.failures == 3
    assert app.error and "Turso" in app.error[0].value and "Hrana" not in app.error[0].value
    faults.remaining = 1
    app.button(key="retry_turso").click().run()
    assert not app.exception and not app.error and app.get("plotly_chart")
    assert faults.failures == 4
    before = faults.writes
    faults.match = ""
    faults.remaining = 100
    app.run()
    assert not app.exception and not app.error
    assert any("只读缓存" in x.value for x in app.warning)
    assert any("快照时间" in x.value for x in app.caption)
    assert app.get("plotly_chart") and faults.writes == before
    faults.remaining = 0
    app.button(key="retry_cached_reads").click().run()
    assert not app.exception and not app.error and app.get("plotly_chart")
    assert not any("只读缓存" in x.value for x in app.warning)


def test_detail_cache_never_crosses_tokens(dashboard):
    _, faults = dashboard
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception and app.get("plotly_chart")
    faults.match = "SELECT * FROM harvest_scores"
    faults.remaining = 10
    app.button(key="analysis_refresh").click().run()
    assert not app.exception and any("只读缓存" in x.value for x in app.warning)
    assert app.get("plotly_chart")
    app.text_input(key="analysis_search").set_value("BBB").run()
    assert not app.exception and app.error and not app.get("plotly_chart")


def test_overview_last_good_data(dashboard):
    _, faults = dashboard
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.session_state["nav_page"] = "数据概览"
    app.run()
    assert not app.exception and app.metric[0].value == "2"
    faults.remaining = 10
    app.run()
    assert not app.exception and not app.error
    assert app.metric[0].value == "2" and app.dataframe
    assert any("只读缓存" in x.value for x in app.warning)


def test_preference_write_failure_does_not_block_chart(dashboard):
    _, faults = dashboard
    faults.match = "INSERT INTO app_meta"
    faults.remaining = 1
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert faults.failures == 1 and not app.exception and not app.error
    assert app.get("plotly_chart") and any("偏好未确认保存" in x.value for x in app.caption)
    before = faults.writes
    app.run()
    assert not app.exception and faults.writes == before


def test_different_database_cannot_reuse_session_snapshot(dashboard):
    db, faults = dashboard
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception and app.get("plotly_chart")
    db.turso_url = "libsql://different.invalid"
    faults.match = "SELECT json_group_array(json_array("
    faults.remaining = 10
    app.run()
    assert not app.exception and app.error and not app.get("plotly_chart")


def test_handshake_before_first_statement(dashboard, monkeypatch):
    db, _ = dashboard
    connect = backends._open_turso
    attempts = []

    def flaky(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise ValueError(TLS)
        return connect(*args)

    monkeypatch.setattr(backends, "_open_turso", flaky)
    with db.connect() as conn:
        assert len(db.get_tokens(conn, include_offline=True)) == 2
    assert len(attempts) == 2


def test_transaction_never_reconnected(dashboard):
    db, faults = dashboard
    faults.match = "SELECT 1"
    faults.remaining = 3
    with pytest.raises(ValueError, match="handshake"), db.connect() as conn:
        conn.execute("BEGIN")
        conn.execute("SELECT 1")
    assert faults.failures == 1


def test_chart_reruns_and_revision_invalidation(dashboard):
    db, faults = dashboard
    baseline = faults.opens
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception and faults.opens == baseline + 1
    faults.queries.clear()
    app.radio(key="analysis_time_range").set_value("30m").run()
    assert not app.exception and app.get("plotly_chart")
    assert faults.opens == baseline + 2 and len(faults.queries) <= 4
    assert all("FROM snapshots" not in q for q in faults.queries)
    for key in ("cloud_collector_capture_at", "cloud_repair_capture_at", "cloud_analyzed_capture_at"):
        with db.connect() as conn:
            db.set_meta(conn, key, now_iso())
        faults.queries.clear()
        app.run()
        assert not app.exception and any("FROM snapshots" in q for q in faults.queries)
    faults.queries.clear()
    app.button(key="analysis_refresh").click().run()
    assert not app.exception and any("FROM snapshots" in q for q in faults.queries)


def test_fast_read_expiry_and_isolation(dashboard, monkeypatch):
    from dashboard import recovery
    db, _ = dashboard
    session = {}
    clock = [0.0]
    monkeypatch.setattr(recovery, "st", SimpleNamespace(session_state=session, spinner=nullcontext))
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def get(tid):
        reads = recovery.DashboardReads(db)
        reads.revision = ("revision",)
        return reads.load("detail", object, token_id=tid, ttl=30)

    first = get(1)
    assert get(1) is first and get(2) is not first
    clock[0] = 31
    other = get(1)
    assert other is not first
    for i in (2, 3, 4):
        get(i)
    assert get(1) is not other
    current = get(1)
    recovery.DashboardReads.invalidate()
    assert get(1) is not current


def test_dashboard_startup_never_migrates_cloud_database(dashboard):
    db, faults = dashboard
    key = backends.schema_init_key(db.db_path, db.turso_url, db.turso_auth_token)
    Database._initialized_paths.discard(key)
    faults.queries.clear()
    before = faults.opens
    db.init_schema(dashboard=True)
    assert faults.opens == before and not faults.queries
    assert key not in Database._initialized_paths
    db.init_schema()
    assert faults.queries and key in Database._initialized_paths


def test_local_dashboard_can_still_initialize_sqlite(tmp_path):
    db = Database(tmp_path / "local.db")
    db.init_schema(dashboard=True)
    with db.connect() as conn:
        assert db.get_tokens(conn) == []


def test_unavailable_notes_do_not_break_the_chart(dashboard):
    _, faults = dashboard
    faults.match = "FROM token_notes"
    faults.remaining = 3
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception and not app.error and app.get("plotly_chart")
    assert any("笔记和提醒" in item.value for item in app.warning)


def test_render_connections_only_reuse_idle_matching_handles(dashboard):
    db, faults = dashboard
    with backends.dashboard_connections():
        with db.connect() as first:
            with db.connect() as nested:
                assert nested is not first
        with db.connect() as next_block:
            assert next_block is nested
        db.turso_auth_token = "different"
        with db.connect() as other:
            assert other is not next_block
        faults.remaining = 3
        with pytest.raises(ValueError), db.connect() as broken:
            broken.execute("SELECT 1")
        with db.connect() as recovered:
            assert recovered is not broken
    with backends.dashboard_connections(), db.connect() as second:
        assert second is not recovered


def test_mid_body_eof_replays_only_unobserved_select(dashboard):
    db, faults = dashboard
    faults.error = BODY_EOF
    faults.fetch = "fetchall"
    faults.match = "SELECT * FROM tokens WHERE 1=1"
    faults.remaining = 1
    with db.connect() as conn:
        assert [r["symbol"] for r in db.get_tokens(conn, include_offline=True)] == ["AAA", "BBB"]
    faults.match = "SELECT symbol FROM tokens"
    faults.remaining = 10
    with pytest.raises(ValueError, match="close_notify"), db.connect() as conn:
        cur = conn.execute("SELECT symbol FROM tokens ORDER BY symbol")
        assert cur.fetchone()[0] == "AAA"
        cur.fetchall()
    assert faults.remaining == 9
    with pytest.raises(ValueError, match="close_notify"), db.connect() as conn:
        db.set_meta(conn, "written", "yes")
        conn.execute("SELECT symbol FROM tokens").fetchall()
    assert faults.remaining == 8
    with pytest.raises(ValueError, match="close_notify"), db.connect() as conn:
        conn.execute("SELECT symbol FROM tokens").fetchall()
    assert faults.remaining == 5


def test_picker_cursor_eof_then_reconnect(dashboard):
    _, faults = dashboard
    faults.error = BODY_EOF
    faults.fetch = "fetchone"
    faults.match = "SELECT json_group_array"
    faults.remaining = 3
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception and app.error and faults.failures == 3
    faults.remaining = 1
    app.button(key="retry_turso").click().run()
    assert not app.exception and app.get("plotly_chart") and faults.failures == 4


def test_compact_picker_and_inactive_window(dashboard):
    db, _ = dashboard
    with db.connect() as conn:
        conn.execute("UPDATE tokens SET is_stock=1 WHERE symbol='BBB'")
        conn.execute("UPDATE tokens SET offline=1, tier=10 WHERE symbol='AAA'")
        conn.execute("UPDATE snapshots SET captured_at='2023-05-25T01:00:00+08:00'")
        token, = db.get_analysis_tokens(conn)
        assert token["symbol"] == "AAA"
        full, = db.get_tokens(conn, include_offline=True)
        assert all(full[key] == value for key, value in token.items())
        for day in [14, 15]:
            db.insert_snapshot(conn, dict(token_id=token["id"], price=1.0,
                                          captured_at=f"2023-05-{day}T01:00:00+08:00"))
        rows = db.get_snapshot_history(conn, token["id"], chart_days=10, token=token)
        assert [row["captured_at"][8:10] for row in rows] == ["15", "25"]
        assert len(db.get_snapshot_history(conn, token["id"], token=token)) == 3


def test_dashboard_http_timeout_and_recovery(dashboard, monkeypatch):
    db, faults = dashboard
    db.turso_url = "libsql://fixture-only.turso.io"
    # Exercise the actual dashboard bootstrap on a migrated database without
    # a dashboard_schema_stamp. The old path attempted native DDL here.
    from db.models import get_db
    cfg = {"database": {"path": str(db.db_path), "turso_url": db.turso_url,
                        "turso_auth_token": db.turso_auth_token}}
    monkeypatch.setattr(bootstrap, "init_db", lambda: (get_db(cfg, dashboard=True), cfg, load_labels()))
    mode = ["stall"]
    queries = []

    def cell(value):
        if value is None:
            return {"type": "null"}
        if isinstance(value, int):
            return {"type": "integer", "value": str(value)}
        return {"type": "float" if isinstance(value, float) else "text", "value": value}

    async def endpoint(request):
        assert str(request.url) == "https://fixture-only.turso.io/v2/pipeline"
        assert request.headers["authorization"] == "Bearer test"
        execute, close = json.loads(request.content)["requests"]
        assert close == {"type": "close"}
        stmt = execute["stmt"]
        sql = stmt["sql"]
        assert sql.strip().startswith("SELECT")
        queries.append(sql)
        if "json_group_array" in sql:
            if mode[0] == "stall":
                await asyncio.sleep(65)
            if mode[0] == "broken":
                return httpx.Response(200, content=b'{"results":[')
            if mode[0] == "once":
                mode[0] = "ok"
                raise httpx.RemoteProtocolError("truncated")
        args = [int(v["value"]) if v["type"] == "integer" else v["value"] for v in stmt["args"]]
        with sqlite3.connect(db.db_path.parent / "dashboard.db") as raw:
            cursor = raw.execute(sql, args)
            result = {"cols": [{"name": col[0]} for col in cursor.description],
                      "rows": [[cell(v) for v in row] for row in cursor.fetchall()]}
        return httpx.Response(200, json={"results": [
            {"type": "ok", "response": {"type": "execute", "result": result}},
            {"type": "ok", "response": {"type": "close"}},
        ]})

    client = httpx.AsyncClient
    monkeypatch.setattr(dashboard_reads.httpx, "AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(endpoint), **kw))
    monkeypatch.setattr(dashboard_reads, "_REQUEST_SECONDS", 0.2)
    before = faults.writes
    app = AppTest.from_file(str(APP), default_timeout=10).run()
    assert not app.exception and app.title and app.error and faults.writes == before
    assert "读取超时" in app.error[0].value
    assert sum("json_group_array" in q for q in queries) == 1
    mode[0] = "once"
    app.button(key="retry_turso").click().run()
    assert not app.exception and app.get("plotly_chart") and not app.error
    assert sum("json_group_array" in q for q in queries) == 3
    assert any("FROM snapshots" in q for q in queries)
    assert any("FROM token_notes" in q for q in queries)
    assert not any("dashboard_schema_stamp" in q for q in queries)
    app.radio(key="analysis_time_range").set_value("2h").run()
    assert not app.exception and app.get("plotly_chart")
    assert any("FROM snapshots" in sql and "captured_at >= ?" in sql for sql in faults.queries)
    app.radio(key="analysis_time_range").set_value("30m").run()
    before = faults.writes
    mode[0] = "broken"
    app.button(key="analysis_refresh").click().run()
    assert not app.exception and app.get("plotly_chart") and faults.writes == before
    assert any("只读缓存" in x.value for x in app.warning)
    with dashboard_reads.dashboard_http(), dashboard_reads.dashboard_read(db) as conn:
        with pytest.raises(ValueError, match="single SELECT"):
            conn.execute("SELECT 1; DELETE FROM tokens")
        conn.remaining = 0
        with pytest.raises(backends.TursoReadError):
            conn.execute("SELECT 1")
