"""No secrets or network. Exercise the remote row adapter with a local libSQL file."""

from datetime import timedelta
from pathlib import Path
import subprocess

import pytest
import yaml

from collector import alerts, cloud_analysis, cloud_cycle, daily_report, fetch_snapshots, scheduler
from collector.client import BinanceClient
from collector.tier_manager import is_due_for_collection
from db import backends
from db.models import get_db, load_config
from db.timezone import now_datetime, now_iso


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    import libsql_experimental as libsql

    path = tmp_path / "cloud.db"
    monkeypatch.setenv("ALPHA_SERVERLESS", "true")
    monkeypatch.setenv("TURSO_DATABASE_URL", f"libsql://{tmp_path.name}.invalid")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "invalid")
    monkeypatch.delenv("ALPHA_MAC_BACKUP", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(backends, "_open_turso", lambda *args: backends.SqliteConnectionWrapper(
        libsql.connect(database=str(path)), is_remote=True,
    ))
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "database": {"path": "unused.db"}, "daily_report": {"enabled": True},
        "collector": {"request_delay_seconds": 0, "abort_consecutive_failures": 1},
    }))
    db = get_db(load_config(config_path))
    return db, config_path


def test_missing_credentials_fail_closed(tmp_path):
    with pytest.raises(RuntimeError, match="TURSO"):
        get_db({"database": {"path": str(tmp_path / "no.db")}, "runtime": {"serverless": True}})
    assert not (tmp_path / "no.db").exists()


def test_lease_expiry_owner_and_freshness(cloud):
    db, _ = cloud
    with cloud_cycle.collection_slot(db, backup=False) as first:
        assert first
        with cloud_cycle.collection_slot(db, backup=True) as second:
            assert not second
        with db.connect() as conn:
            db.set_meta(conn, cloud_cycle.LEASE, "1:crashed")
        with cloud_cycle.collection_slot(db, backup=True) as recovered:
            assert recovered
            with db.connect() as conn:
                db.set_meta(conn, cloud_cycle.LEASE, "9999999999:someone-else")
    with db.connect() as conn:
        assert db.get_meta(conn, cloud_cycle.LEASE) == "9999999999:someone-else"
        db.set_meta(conn, cloud_cycle.LEASE, "0:expired")
        db.set_meta(conn, cloud_cycle.LAST_CAPTURE, (now_datetime() - timedelta(minutes=30)).isoformat())
    with cloud_cycle.collection_slot(db, backup=True) as backup:
        assert not backup
    with cloud_cycle.collection_slot(db, backup=False) as primary:
        assert primary
    with pytest.raises(TimeoutError), backends.write_deadline(0), db.connect() as conn:
        db.set_meta(conn, "test", "expired")


def test_tier_jitter_only_for_cloud():
    token = {"tier": 1, "last_collected_at": now_iso()}
    now = now_datetime() + timedelta(minutes=29)
    assert not is_due_for_collection(token, {}, now)
    assert is_due_for_collection(token, {"runtime": {"serverless": True}}, now)


def _token(db, conn, symbol, **extra):
    return db.upsert_token(conn, dict(
        alpha_id=symbol, symbol=symbol, chain_id="56", contract_address=symbol, **extra,
    ))


def _stub_network(monkeypatch):
    monkeypatch.setattr(fetch_snapshots, "sync_token_list", lambda *_: 1)
    monkeypatch.setattr(fetch_snapshots, "sync_spot_universe", lambda *_: {"skipped": 1})
    monkeypatch.setattr(fetch_snapshots, "refresh_spot_only_tiers", lambda *_: 0)
    monkeypatch.setattr(BinanceClient, "fetch_token_list", lambda *_: [])
    monkeypatch.setattr(BinanceClient, "fetch_dynamic_info", lambda *_: {"price": "1", "holders": 123})

    def blocked(*args, **kwargs):
        raise RuntimeError("HTTP 451")

    monkeypatch.setattr(BinanceClient, "_request_futures_json", blocked)


def test_degraded_cycle_then_incremental_analysis(cloud, monkeypatch):
    db, path = cloud
    _stub_network(monkeypatch)
    with db.connect() as conn:
        tid = _token(db, conn, "AAA")
        _token(db, conn, "BBB", is_spot_only=1)
        db.insert_snapshot(conn, dict(token_id=tid, captured_at=(now_datetime() - timedelta(hours=1)).isoformat(),
                                      price=2, has_futures=1, funding_rate=-0.01, futures_open_interest=200))
        db.set_meta(conn, "last_collector_status", "aborted")
    assert scheduler.run_collection_cycle(path) == 1
    assert scheduler.run_collection_cycle(path) == 0
    with db.connect() as conn:
        assert db.get_meta(conn, "last_collector_status") == "ok"
        assert db.get_json_meta(conn, cloud_cycle.QUALITY)["deferred_spot"] == 1
        latest = db.get_latest_snapshot_for_token(conn, tid)
        assert latest["has_futures"] == 1 and latest["funding_rate"] is None
        assert latest["snapshot_source"] == "live_no_futures_catalog"
        assert db.enrich_table_rows(conn, [latest])[0]["futures_open_interest"] is None
        assert not conn.execute("SELECT * FROM harvest_scores").fetchall()
    assert cloud_analysis.analyze_changed(db, load_config(path)) == 1
    assert cloud_analysis.analyze_changed(db, load_config(path)) == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM harvest_scores").fetchone()[0] == 1
        assert db.get_meta(conn, cloud_analysis.ANALYZED) == latest["captured_at"]


def test_abort_cannot_look_successful(cloud, monkeypatch):
    db, path = cloud
    _stub_network(monkeypatch)
    with db.connect() as conn:
        _token(db, conn, "ABC")

    def failed(*args):
        raise RuntimeError("network unavailable")

    monkeypatch.setattr(BinanceClient, "fetch_dynamic_info", failed)
    with pytest.raises(scheduler.CollectionAborted):
        scheduler.run_collection_cycle(path)
    with db.connect() as conn:
        assert not db.get_meta(conn, alerts.META_SUCCESS)
        assert not db.get_meta(conn, cloud_cycle.LAST_CAPTURE)
        assert db.get_meta(conn, "last_collector_status") == "aborted"
        assert not db.get_meta(conn, cloud_cycle.LEASE)


def test_daily_bounds_and_kline_batches(cloud):
    db, _ = cloud
    end = now_datetime()
    start = end - timedelta(days=1)
    with db.connect() as conn:
        tid = _token(db, conn, "K")
        for i, price in enumerate((3, None, 0, 8, 12)):
            db.insert_snapshot(conn, dict(token_id=tid, price=price,
                                          captured_at=(start + timedelta(hours=6*i)).isoformat()))
        assert daily_report._window_bounds(conn, start, end, "price") == {tid: (3.0, 8.0)}
        candles = [[i*3600000, 1, 2, 0.5, 1, 8] for i in range(500)]
        assert db.upsert_spot_klines(conn, tid, candles) == 500
        candles[-1][4] = 2
        db.upsert_spot_klines(conn, tid, candles)
        assert tuple(conn.execute("SELECT COUNT(*), SUM(close) FROM spot_klines").fetchone()) == (500, 501)


def test_mail_failure_does_not_mark_sent(cloud, monkeypatch):
    db, path = cloud
    monkeypatch.setattr(daily_report, "build_daily_report_body", lambda *a, **kw: "test")
    monkeypatch.setattr(daily_report, "send_email_alert", lambda *_: False)
    with pytest.raises(RuntimeError, match="SMTP"):
        daily_report.send_daily_report(path)
    with db.connect() as conn:
        assert db.get_meta(conn, daily_report.META_LAST_WINDOW) is None


@pytest.mark.parametrize("decision,dry,runs", [
    ("busy", False, 0), ("recent", False, 0), ("dispatch", True, 0), ("dispatch", False, 1),
])
def test_dispatch_only_when_needed(tmp_path, decision, dry, runs):
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\nif [ "$1" = api ]; then echo "$DECISION"; else echo "$*"; fi\n')
    gh.chmod(0o700)
    script = Path(__file__).resolve().parents[1] / "scripts/trigger_cloud_collect.sh"
    cmd = [str(script)] + (["--dry-run"] if dry else [])
    result = subprocess.check_output(cmd, text=True, env={
        "HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin", "DECISION": decision,
    })
    assert result.count("workflow run collect.yml") == runs


def test_cron_install_and_remove_preserve_unrelated_entries(tmp_path):
    import shutil

    source = Path(__file__).resolve().parents[1] / "scripts"
    scripts = tmp_path / "with space" / "scripts"
    scripts.mkdir(parents=True)
    installer = scripts / "install_cloud_collect_cron.sh"
    shutil.copy(source / installer.name, installer)
    shutil.copy(source / "trigger_cloud_collect.sh", scripts)
    for name, body in {
        "gh": 'test "$1" = api && echo dispatch',
        "crontab": 'if [ "$1" = -l ]; then cat "$HOME/jobs"; else cp "$1" "$HOME/jobs"; fi',
    }.items():
        stub = tmp_path / name
        stub.write_text("#!/bin/sh\n" + body + "\n")
        stub.chmod(0o700)
    unrelated = "0 2 * * * /other/scripts/trigger_cloud_collect.sh\n"
    jobs = tmp_path / "jobs"
    jobs.write_text(unrelated)
    env = {"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"}
    for _ in range(2):
        subprocess.run([str(installer)], env=env, check=True)
    assert jobs.read_text().count("*/5 ") == 1
    subprocess.run([str(installer), "--remove"], env=env, check=True)
    assert jobs.read_text() == unrelated


def test_analysis_retry_and_fp_cadence(cloud, monkeypatch):
    db, path = cloud
    _stub_network(monkeypatch)
    with db.connect() as conn:
        _token(db, conn, "NEW")
        old_id = _token(db, conn, "OLD", tier=10)
        db.mark_token_collected(conn, old_id, (now_datetime() - timedelta(days=10)).isoformat())
    assert scheduler.run_collection_cycle(path) == 1
    with monkeypatch.context() as m:
        def fail(*args):
            raise RuntimeError("scoring failed")
        m.setattr(cloud_analysis, "compute_harvest_score", fail)
        with pytest.raises(RuntimeError, match="scoring failed"):
            cloud_analysis.analyze_changed(db, load_config(path))
    with db.connect() as conn:
        assert not db.get_meta(conn, cloud_analysis.ANALYZED)
    calls = []
    monkeypatch.setattr(cloud_analysis, "load_config", lambda: load_config(path))
    monkeypatch.setattr(cloud_analysis, "score_futures_probability", lambda: calls.append(1) or 1)
    cloud_analysis.main()
    cloud_analysis.main()
    assert calls == [1]


def test_budget_leaves_unattempted_tokens_due(cloud, monkeypatch):
    db, path = cloud
    _stub_network(monkeypatch)
    with db.connect() as conn:
        _token(db, conn, "A")
        _token(db, conn, "B")
    clock = [0]
    monkeypatch.setattr(fetch_snapshots.time, "monotonic", lambda: clock[0])

    def slow(*_):
        clock[0] += 11 * 60
        return {"price": "2"}

    monkeypatch.setattr(BinanceClient, "fetch_dynamic_info", slow)
    assert scheduler.run_collection_cycle(path) == 1
    with db.connect() as conn:
        assert db.get_json_meta(conn, cloud_cycle.QUALITY)["deferred_budget"] == 1
        assert conn.execute("SELECT COUNT(*) FROM tokens WHERE last_collected_at IS NULL").fetchone()[0] == 1
