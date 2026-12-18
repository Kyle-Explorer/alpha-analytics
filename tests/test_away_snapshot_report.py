from __future__ import annotations

import os
import sqlite3
import struct
import zlib
from datetime import datetime, timedelta
from pathlib import Path

from collector.alerts import EmailSendResult, build_email_message
from collector.away_snapshot_report import (
    META_LAST_SENT_KEY,
    SnapshotResult,
    _analysis_card_clip_bounds,
    active_slot_keys,
    batch_attachments,
    build_email_body,
    check_away_snapshot_health,
    cleanup_old_snapshot_dirs,
    get_tier0_tokens,
    is_valid_analysis_card_element,
    maybe_record_last_sent,
    needed_viewport_height,
    parse_send_times,
    process_snapshot_slot,
    scheduled_send_key,
    validate_snapshot_png,
)
from db.models import Database
from db.repositories import away_snapshots as snapshot_runs
from db.timezone import APP_TZ


def _email_config() -> dict:
    return {
        "alerts": {
            "email": {
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "username": "from@example.com",
                "password": "secret",
                "from_addr": "from@example.com",
                "to_addrs": ["to@example.com"],
                "use_tls": True,
            }
        }
    }


def test_build_email_message_supports_png_attachment(tmp_path: Path):
    png = tmp_path / "BTC_1.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    msg = build_email_message(
        _email_config(),
        "subject",
        "body",
        attachments=[png],
    )
    assert msg is not None
    assert msg["Subject"] == "subject"
    assert msg.is_multipart()
    attachments = list(msg.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "BTC_1.png"
    assert attachments[0].get_content_type() == "image/png"
    assert msg["Message-ID"]


def test_build_email_message_returns_none_when_email_missing():
    assert build_email_message({}, "subject", "body") is None


def test_build_email_body_omits_token_name_list():
    tokens = [{"id": 1, "symbol": "BTC"}, {"id": 2, "symbol": "ETH"}]
    body = build_email_body(
        tokens=tokens,
        results=[
            SnapshotResult(token_id=1, symbol="BTC", path=Path("BTC.png")),
            SnapshotResult(token_id=2, symbol="ETH", path=Path("ETH.png")),
        ],
        truncated=False,
    )
    assert "0 级代币数：2" in body
    assert "成功截图：2" in body
    assert "## 本次代币" not in body
    assert "- BTC (id=1)" not in body
    assert "- ETH (id=2)" not in body


def test_get_tier0_tokens_filters_archived_offline_and_stocks():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE tokens (
            id INTEGER PRIMARY KEY,
            symbol TEXT,
            name TEXT,
            tier INTEGER,
            spot_pair TEXT,
            is_stock INTEGER DEFAULT 0,
            offline INTEGER DEFAULT 0,
            is_manual INTEGER DEFAULT 0
        )
        """
    )
    rows = [
        (1, "BTC", "BTC", 0, "BTCUSDT", 0, 0, 0),
        (2, "ETH", "ETH", 1, "ETHUSDT", 0, 0, 0),
        (3, "OFF", "OFF", 0, "OFFUSDT", 0, 1, 0),
        (4, "MAN", "MAN", 0, "MANUSDT", 0, 1, 1),
        (5, "STK", "STK", 0, "", 1, 0, 0),
    ]
    conn.executemany(
        """
        INSERT INTO tokens (
            id, symbol, name, tier, spot_pair, is_stock, offline, is_manual
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    tokens = get_tier0_tokens(conn)
    # Offline tier-0 stays in away mail; stocks and non-tier-0 excluded.
    assert [t["symbol"] for t in tokens] == ["BTC", "MAN", "OFF"]


def test_scheduled_send_key_uses_configured_times():
    cfg = {"away_snapshot_report": {"send_times": ["09:00", "21:00", "bad"]}}
    assert parse_send_times(cfg) == ["09:00", "21:00"]
    send_time = datetime(2026, 8, 12, 9, 0, tzinfo=APP_TZ)
    assert scheduled_send_key(cfg, now=send_time) == "2026-08-12|09:00"
    not_due = datetime(2026, 8, 12, 9, 1, tzinfo=APP_TZ)
    assert scheduled_send_key(cfg, now=not_due) is None


def test_analysis_card_clip_bounds_cover_all_plotly_charts():
    clip = _analysis_card_clip_bounds(
        heading_rect={"left": 120, "top": 80, "right": 600, "bottom": 120},
        wrapper_rect={"left": 100, "top": 60, "right": 900, "bottom": 700},
        plot_rects=[
            {"left": 150, "top": 160, "right": 880, "bottom": 520},
            {"left": 160, "top": 560, "right": 870, "bottom": 980},
        ],
        doc_width=1200,
        doc_height=1600,
        scroll_x=0,
        scroll_y=0,
    )
    assert clip["x"] == 88
    assert clip["y"] == 48
    assert clip["width"] == 824
    assert clip["height"] == 1004


def test_clip_bounds_cover_tall_single_plotly_beyond_viewport():
    clip = _analysis_card_clip_bounds(
        heading_rect={"left": 80, "top": 60, "right": 700, "bottom": 100},
        wrapper_rect={"left": 70, "top": 50, "right": 1100, "bottom": 700},
        plot_rects=[
            {"left": 90, "top": 140, "right": 1080, "bottom": 2800},
        ],
        doc_width=1440,
        doc_height=3000,
        scroll_x=0,
        scroll_y=0,
    )
    assert clip["y"] == 38
    assert clip["height"] >= 2800 - 38
    assert clip["height"] > 1800


def test_needed_viewport_height_covers_full_plotly_not_first_screen():
    height = needed_viewport_height(plot_bottom=2800, doc_height=1800, min_height=1800)
    assert height >= 2880
    assert height > 1800
    assert needed_viewport_height(plot_bottom=400, doc_height=500, min_height=3200) == 3200


def test_heading_only_wrapper_is_not_a_valid_screenshot_candidate():
    heading_rect = {"left": 80, "top": 60, "right": 700, "bottom": 100}
    plot_rects = [{"left": 90, "top": 140, "right": 1080, "bottom": 2800}]
    assert not is_valid_analysis_card_element(
        wrapper_rect=heading_rect,
        heading_rect=heading_rect,
        plot_rects=plot_rects,
    )
    assert not is_valid_analysis_card_element(
        wrapper_rect={"left": 70, "top": 50, "right": 1100, "bottom": 180},
        heading_rect=heading_rect,
        plot_rects=plot_rects,
    )
    assert is_valid_analysis_card_element(
        wrapper_rect={"left": 70, "top": 50, "right": 1100, "bottom": 2860},
        heading_rect=heading_rect,
        plot_rects=plot_rects,
    )


def test_maybe_record_last_sent_skips_when_record_send_key_false():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT)")
    maybe_record_last_sent(
        conn,
        "2026-09-08|force",
        sent=True,
        record_send_key=False,
    )
    maybe_record_last_sent(
        conn,
        "2026-09-08|09:00",
        sent=True,
        record_send_key=True,
    )
    rows = dict(conn.execute("SELECT key, value FROM app_meta").fetchall())
    assert META_LAST_SENT_KEY in rows
    assert rows[META_LAST_SENT_KEY] == "2026-09-08|09:00"


def _write_png(path: Path, width: int, height: int, extra_bytes: int = 0) -> Path:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + (b"\x00\x80\xff" * width) for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
        + (b"\x00" * extra_bytes)
    )
    return path


def _snapshot_config(**overrides) -> dict:
    cfg = {
        "enabled": True,
        "send_times": ["09:00", "21:00"],
        "retry_interval_minutes": 10,
        "retry_window_hours": 8,
        "max_attachments_per_batch": 6,
        "max_batch_bytes": 8_000_000,
        "min_png_width": 320,
        "min_png_height": 400,
        "missing_slot_grace_minutes": 20,
        "pending_alert_hours": 2,
        "dashboard_url": "http://localhost:8501",
    }
    cfg.update(overrides)
    return {"away_snapshot_report": cfg}


def _last_sent(conn) -> str | None:
    row = conn.execute(
        "SELECT value FROM app_meta WHERE key = ?",
        (META_LAST_SENT_KEY,),
    ).fetchone()
    return row["value"] if row else None


def test_active_slot_keys_cover_retry_window():
    cfg = _snapshot_config()
    assert active_slot_keys(cfg, now=datetime(2026, 8, 12, 9, 1, tzinfo=APP_TZ)) == [
        "2026-08-12|09:00"
    ]
    assert active_slot_keys(cfg, now=datetime(2026, 8, 12, 8, 59, tzinfo=APP_TZ)) == []
    assert active_slot_keys(cfg, now=datetime(2026, 8, 13, 2, 0, tzinfo=APP_TZ)) == [
        "2026-08-12|21:00"
    ]
    send_time = datetime(2026, 8, 12, 9, 0, tzinfo=APP_TZ)
    assert scheduled_send_key(cfg, now=send_time) == "2026-08-12|09:00"


def test_validate_snapshot_png_rejects_empty_and_tiny_images(tmp_path: Path):
    missing = tmp_path / "missing.png"
    assert validate_snapshot_png(missing) == "截图文件不存在"

    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    assert validate_snapshot_png(empty) == "截图文件为空"

    not_png = tmp_path / "plain.png"
    not_png.write_text("hello", encoding="utf-8")
    assert "PNG" in (validate_snapshot_png(not_png) or "")

    tiny = _write_png(tmp_path / "tiny.png", 10, 10)
    assert "尺寸过小" in (validate_snapshot_png(tiny) or "")

    ok = _write_png(tmp_path / "ok.png", 400, 500)
    assert validate_snapshot_png(ok) is None


def test_batch_attachments_splits_by_count_and_bytes(tmp_path: Path):
    items = []
    for index in range(3):
        path = _write_png(tmp_path / f"T{index}.png", 320, 400, extra_bytes=100)
        items.append(SnapshotResult(index + 1, f"T{index}", path))
    batches = batch_attachments(items, max_count=2, max_bytes=8_000_000)
    assert [len(batch) for batch in batches] == [2, 1]

    bulky = _write_png(tmp_path / "big.png", 320, 400, extra_bytes=50)
    small = _write_png(tmp_path / "small.png", 320, 400)
    split = batch_attachments(
        [
            SnapshotResult(1, "BIG", bulky),
            SnapshotResult(2, "SMALL", small),
        ],
        max_count=6,
        max_bytes=bulky.stat().st_size,
    )
    assert len(split) == 2
    assert split[0][0].symbol == "BIG"
    assert split[1][0].symbol == "SMALL"


def test_cleanup_old_snapshot_dirs_keeps_recent(tmp_path: Path):
    old = tmp_path / "2026-09-01_09-00"
    old.mkdir()
    (old / "x.png").write_bytes(b"x")
    recent = tmp_path / "2026-09-14_09-00"
    recent.mkdir()
    (recent / "y.png").write_bytes(b"y")
    old_mtime = datetime(2026, 9, 1, 9, 0, tzinfo=APP_TZ).timestamp()
    os.utime(old, (old_mtime, old_mtime))
    removed = cleanup_old_snapshot_dirs(
        tmp_path,
        retention_days=7,
        now=datetime(2026, 9, 14, 12, 0, tzinfo=APP_TZ),
    )
    assert old in removed
    assert not old.exists()
    assert recent.exists()


def test_zero_valid_pngs_do_not_send_or_write_marker(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    sent: list[list[Path]] = []

    def capture(tokens, **kwargs):
        return [SnapshotResult(int(t["id"]), str(t["symbol"]), None, "timeout") for t in tokens]

    def send(_config, _subject, _body, attachments):
        sent.append(list(attachments))
        return EmailSendResult(sent=True, message_id="<should-not-send>")

    with db.connect() as conn:
        status = process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=[{"id": 1, "symbol": "BTC"}],
            now=datetime(2026, 9, 14, 9, 0, tzinfo=APP_TZ),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        run = snapshot_runs.get_run(conn, "2026-09-14|09:00")
        assert status == snapshot_runs.STATUS_PENDING
        assert sent == []
        assert _last_sent(conn) is None
        assert run is not None
        assert run["attempt_count"] == 1
        assert run["attachment_count"] == 0
        assert "1" in run["failed"]


def test_tiny_png_is_not_attached(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    sent: list[list[str]] = []

    def capture(tokens, output_dir, **kwargs):
        path = _write_png(Path(output_dir) / "BTC_1.png", 20, 20)
        return [SnapshotResult(1, "BTC", path)]

    def send(_config, _subject, _body, attachments):
        sent.append([path.name for path in attachments])
        return EmailSendResult(sent=True, message_id="<x>")

    with db.connect() as conn:
        process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=[{"id": 1, "symbol": "BTC"}],
            now=datetime(2026, 9, 14, 9, 0, tzinfo=APP_TZ),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        run = snapshot_runs.get_run(conn, "2026-09-14|09:00")
        assert sent == []
        assert run is not None
        assert "尺寸过小" in run["failed"]["1"]
        assert _last_sent(conn) is None


def test_partial_success_sends_then_retries_without_duplicate(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    captured_ids: list[list[int]] = []
    sent_names: list[list[str]] = []

    def capture(tokens, output_dir, **kwargs):
        captured_ids.append([int(t["id"]) for t in tokens])
        results = []
        for token in tokens:
            token_id = int(token["id"])
            symbol = str(token["symbol"])
            if token_id == 2 and len(captured_ids) == 1:
                results.append(SnapshotResult(token_id, symbol, None, "playwright timeout"))
                continue
            path = _write_png(Path(output_dir) / f"{symbol}_{token_id}.png", 400, 500)
            results.append(SnapshotResult(token_id, symbol, path))
        return results

    def send(_config, subject, _body, attachments):
        sent_names.append([path.name for path in attachments])
        assert "批次" in subject
        return EmailSendResult(sent=True, message_id=f"<batch-{len(sent_names)}@test>")

    tokens = [{"id": 1, "symbol": "BTC"}, {"id": 2, "symbol": "ETH"}]
    first = datetime(2026, 9, 14, 9, 0, tzinfo=APP_TZ)
    with db.connect() as conn:
        status = process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=tokens,
            now=first,
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        assert status == snapshot_runs.STATUS_PENDING
        assert captured_ids == [[1, 2]]
        assert sent_names == [["BTC_1.png"]]
        assert _last_sent(conn) is None
        run = snapshot_runs.get_run(conn, "2026-09-14|09:00")
        assert run is not None
        assert run["delivered_token_ids"] == [1]
        assert "2" in run["failed"]

        skipped = process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=tokens,
            now=first + timedelta(minutes=5),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        assert skipped == snapshot_runs.STATUS_PENDING
        assert captured_ids == [[1, 2]]

        status = process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=tokens,
            now=first + timedelta(minutes=10),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        assert status == snapshot_runs.STATUS_COMPLETE
        assert captured_ids == [[1, 2], [2]]
        assert sent_names == [["BTC_1.png"], ["ETH_2.png"]]
        assert _last_sent(conn) == "2026-09-14|09:00"
        run = snapshot_runs.get_run(conn, "2026-09-14|09:00")
        assert run is not None
        assert run["status"] == snapshot_runs.STATUS_COMPLETE
        assert sorted(run["delivered_token_ids"]) == [1, 2]


def test_restart_resumes_undelivered_tokens_only(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    sent_names: list[list[str]] = []

    def capture_first(tokens, output_dir, **kwargs):
        results = []
        for token in tokens:
            token_id = int(token["id"])
            symbol = str(token["symbol"])
            if token_id == 2:
                results.append(SnapshotResult(token_id, symbol, None, "fail"))
            else:
                path = _write_png(Path(output_dir) / f"{symbol}_{token_id}.png", 400, 500)
                results.append(SnapshotResult(token_id, symbol, path))
        return results

    def capture_second(tokens, output_dir, **kwargs):
        assert [int(t["id"]) for t in tokens] == [2]
        path = _write_png(Path(output_dir) / "ETH_2.png", 400, 500)
        return [SnapshotResult(2, "ETH", path)]

    def send(_config, _subject, _body, attachments):
        sent_names.append([path.name for path in attachments])
        return EmailSendResult(sent=True, message_id=f"<{len(sent_names)}@test>")

    tokens = [{"id": 1, "symbol": "BTC"}, {"id": 2, "symbol": "ETH"}]
    with db.connect() as conn:
        process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=tokens,
            now=datetime(2026, 9, 14, 9, 0, tzinfo=APP_TZ),
            capture_fn=capture_first,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
    with db.connect() as conn:
        status = process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|09:00",
            tokens=tokens,
            now=datetime(2026, 9, 14, 9, 10, tzinfo=APP_TZ),
            capture_fn=capture_second,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        assert status == snapshot_runs.STATUS_COMPLETE
        assert sent_names == [["BTC_1.png"], ["ETH_2.png"]]
        assert _last_sent(conn) == "2026-09-14|09:00"


def test_attachment_batches_are_separate_emails(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    subjects: list[str] = []

    def capture(tokens, output_dir, **kwargs):
        results = []
        for token in tokens:
            path = _write_png(
                Path(output_dir) / f"{token['symbol']}_{token['id']}.png",
                400,
                500,
            )
            results.append(SnapshotResult(int(token["id"]), str(token["symbol"]), path))
        return results

    def send(_config, subject, _body, attachments):
        subjects.append(subject)
        assert len(attachments) <= 2
        return EmailSendResult(sent=True, message_id=f"<{len(subjects)}@test>")

    tokens = [
        {"id": 1, "symbol": "AAA"},
        {"id": 2, "symbol": "BBB"},
        {"id": 3, "symbol": "CCC"},
    ]
    with db.connect() as conn:
        status = process_snapshot_slot(
            conn,
            _snapshot_config(max_attachments_per_batch=2),
            "2026-09-14|09:00",
            tokens=tokens,
            now=datetime(2026, 9, 14, 9, 0, tzinfo=APP_TZ),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        assert status == snapshot_runs.STATUS_COMPLETE
        assert len(subjects) == 2
        assert "批次 1/2" in subjects[0]
        assert "批次 2/2" in subjects[1]
        run = snapshot_runs.get_run(conn, "2026-09-14|09:00")
        assert run is not None
        assert run["attachment_count"] == 3
        assert len(run["message_ids"]) == 2


def test_preview_slot_does_not_write_scheduled_marker(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()

    def capture(tokens, output_dir, **kwargs):
        path = _write_png(Path(output_dir) / "BTC_1.png", 400, 500)
        return [SnapshotResult(1, "BTC", path)]

    def send(_config, _subject, _body, attachments):
        return EmailSendResult(sent=True, message_id="<preview@test>")

    with db.connect() as conn:
        status = process_snapshot_slot(
            conn,
            _snapshot_config(),
            "2026-09-14|preview|203015",
            tokens=[{"id": 1, "symbol": "BTC"}],
            force=True,
            record_send_key=False,
            now=datetime(2026, 9, 14, 20, 30, 15, tzinfo=APP_TZ),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        assert status == snapshot_runs.STATUS_COMPLETE
        assert _last_sent(conn) is None


def test_window_expiry_marks_partial_failed_without_success_marker(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()

    def capture(tokens, **kwargs):
        return [SnapshotResult(1, "BTC", None, "still failing")]

    def send(_config, _subject, _body, attachments):
        raise AssertionError("should not send")

    with db.connect() as conn:
        process_snapshot_slot(
            conn,
            _snapshot_config(retry_window_hours=8),
            "2026-09-14|09:00",
            tokens=[{"id": 1, "symbol": "BTC"}],
            now=datetime(2026, 9, 14, 9, 0, tzinfo=APP_TZ),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        status = process_snapshot_slot(
            conn,
            _snapshot_config(retry_window_hours=8),
            "2026-09-14|09:00",
            tokens=[{"id": 1, "symbol": "BTC"}],
            now=datetime(2026, 9, 14, 17, 10, tzinfo=APP_TZ),
            capture_fn=capture,
            send_fn=send,
            output_root=tmp_path / "snaps",
        )
        run = snapshot_runs.get_run(conn, "2026-09-14|09:00")
        assert status == snapshot_runs.STATUS_PARTIAL_FAILED
        assert run is not None
        assert run["status"] == snapshot_runs.STATUS_PARTIAL_FAILED
        assert _last_sent(conn) is None


def test_snapshot_health_alerts_missing_and_partial_but_not_complete(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    now = datetime(2026, 9, 14, 9, 30, tzinfo=APP_TZ)
    cfg = _snapshot_config()
    with db.connect() as conn:
        missing = check_away_snapshot_health(cfg, conn, now=now)
        assert any("漏发" in reason and "2026-09-14|09:00" in reason for reason in missing)

        snapshot_runs.create_run(
            conn,
            slot_key="2026-09-14|09:00",
            expected_tokens=[{"id": 1, "symbol": "BTC"}],
            output_dir=str(tmp_path / "snaps"),
        )
        snapshot_runs.update_run(
            conn,
            "2026-09-14|09:00",
            status=snapshot_runs.STATUS_PARTIAL_FAILED,
            delivered_token_ids=[1],
            failed={"2": "timeout"},
            attempt_count=3,
            attachment_count=1,
            attachment_bytes=1000,
            last_smtp_at=None,
            last_message_id=None,
            last_error="timeout",
            output_dir=str(tmp_path / "snaps"),
            message_ids=["<one@test>"],
        )
        partial = check_away_snapshot_health(cfg, conn, now=now)
        assert any("部分失败" in reason for reason in partial)
        assert not any("漏发" in reason for reason in partial)

        snapshot_runs.update_run(
            conn,
            "2026-09-14|09:00",
            status=snapshot_runs.STATUS_COMPLETE,
            delivered_token_ids=[1, 2],
            failed={},
            attempt_count=3,
            attachment_count=2,
            attachment_bytes=2000,
            last_smtp_at=now.isoformat(),
            last_message_id="<done@test>",
            last_error=None,
            output_dir=str(tmp_path / "snaps"),
            message_ids=["<one@test>", "<done@test>"],
        )
        healthy = check_away_snapshot_health(cfg, conn, now=now)
        assert healthy == []

        snapshot_runs.create_run(
            conn,
            slot_key="2026-09-14|preview|203015",
            expected_tokens=[{"id": 1, "symbol": "BTC"}],
            output_dir=str(tmp_path / "preview"),
            now=now,
        )
        snapshot_runs.update_run(
            conn,
            "2026-09-14|preview|203015",
            status=snapshot_runs.STATUS_PENDING,
            delivered_token_ids=[],
            failed={"1": "timeout"},
            attempt_count=1,
            attachment_count=0,
            attachment_bytes=0,
            last_smtp_at=None,
            last_message_id=None,
            last_error="零有效附件，跳过 SMTP",
            output_dir=str(tmp_path / "preview"),
            message_ids=[],
            now=now,
        )
        assert check_away_snapshot_health(cfg, conn, now=now) == []


def test_snapshot_health_treats_last_sent_marker_as_not_missing(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    now = datetime(2026, 9, 14, 9, 30, tzinfo=APP_TZ)
    cfg = _snapshot_config()
    with db.connect() as conn:
        maybe_record_last_sent(conn, "2026-09-14|09:00", sent=True)
        assert check_away_snapshot_health(cfg, conn, now=now) == []

        evening = datetime(2026, 9, 14, 21, 30, tzinfo=APP_TZ)
        reasons = check_away_snapshot_health(cfg, conn, now=evening)
        assert any("漏发" in reason and "2026-09-14|21:00" in reason for reason in reasons)
        assert not any("09:00" in reason for reason in reasons)


def test_snapshot_health_ignores_preview_pending_without_scheduled_complete(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    now = datetime(2026, 9, 14, 21, 30, tzinfo=APP_TZ)
    cfg = _snapshot_config()
    with db.connect() as conn:
        maybe_record_last_sent(conn, "2026-09-14|21:00", sent=True)
        snapshot_runs.create_run(
            conn,
            slot_key="2026-09-14|preview|205415",
            expected_tokens=[{"id": 1, "symbol": "BTC"}],
            output_dir=str(tmp_path / "preview"),
            now=now - timedelta(hours=2),
        )
        snapshot_runs.update_run(
            conn,
            "2026-09-14|preview|205415",
            status=snapshot_runs.STATUS_PENDING,
            delivered_token_ids=[],
            failed={"1": "timeout"},
            attempt_count=1,
            attachment_count=0,
            attachment_bytes=0,
            last_smtp_at=None,
            last_message_id=None,
            last_error="零有效附件，跳过 SMTP",
            output_dir=str(tmp_path / "preview"),
            message_ids=[],
            now=now - timedelta(hours=2),
        )
        assert check_away_snapshot_health(cfg, conn, now=now) == []


def test_snapshot_health_alerts_zero_attachments(tmp_path: Path):
    db = Database(tmp_path / "snap.db")
    db.init_schema()
    now = datetime(2026, 9, 14, 9, 30, tzinfo=APP_TZ)
    with db.connect() as conn:
        snapshot_runs.create_run(
            conn,
            slot_key="2026-09-14|09:00",
            expected_tokens=[{"id": 1, "symbol": "BTC"}],
            output_dir=str(tmp_path / "snaps"),
        )
        snapshot_runs.update_run(
            conn,
            "2026-09-14|09:00",
            status=snapshot_runs.STATUS_PENDING,
            delivered_token_ids=[],
            failed={"1": "timeout"},
            attempt_count=1,
            attachment_count=0,
            attachment_bytes=0,
            last_smtp_at=None,
            last_message_id=None,
            last_error="零有效附件，跳过 SMTP",
            output_dir=str(tmp_path / "snaps"),
            message_ids=[],
        )
        reasons = check_away_snapshot_health(_snapshot_config(), conn, now=now)
        assert any("零附件" in reason for reason in reasons)
