"""Inject transport failures into local libSQL. No production network or credentials."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import bootstrap, db_cache
from dashboard.labels_util import load_labels
from db import backends
from db.models import Database
from db.timezone import now_iso

TLS = "Hrana: `http error: `error trying to connect: tls handshake eof``"
APP = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    import libsql_experimental as libsql

    db = Database(tmp_path / "unused.db", turso_url=f"libsql://{tmp_path.name}.invalid",
                  turso_auth_token="test")
    faults = SimpleNamespace(queries=[], remaining=0, match="", failures=0, opens=0, writes=0, error=TLS)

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
    monkeypatch.setattr(db_cache, "get_db", lambda _: db)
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
    faults.match = "SELECT * FROM tokens WHERE 1=1"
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
    faults.match = "SELECT * FROM tokens WHERE 1=1"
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
    monkeypatch.setattr(recovery, "st", SimpleNamespace(session_state=session))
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


def test_dashboard_schema_requires_completed_migration_and_matching_ddl(dashboard):
    db, faults = dashboard
    key = backends.schema_init_key(db.db_path, db.turso_url, db.turso_auth_token)

    def start():
        Database._initialized_paths.discard(key)
        faults.queries.clear()
        db.init_schema(dashboard=True)
        return len(faults.queries)

    assert start() > 1
    assert start() == 1
    with db.connect() as conn:
        conn.execute("CREATE TABLE ddl_changed (id INTEGER)")
    assert start() > 1
    assert start() == 1
    with db.connect() as conn:
        db.set_meta(conn, "dashboard_schema_stamp", "old")
    assert start() > 1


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
