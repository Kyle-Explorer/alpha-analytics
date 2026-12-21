from __future__ import annotations

import argparse
import os
import smtplib
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.models import get_db, is_serverless_mode, load_config
from db.timezone import now_datetime, now_iso, parse_ts

META_SUCCESS = "last_collector_success_at"
META_FAILURE = "last_collector_failure_at"
META_FAILURE_MSG = "last_collector_failure_message"
META_LAST_ALERT = "last_collector_alert_at"
META_LAST_RESTART = "last_collector_watchdog_restart_at"
META_ABORT_AT = "last_collector_abort_at"
META_ABORT_REASON = "last_collector_abort_reason"
META_ABORT_COUNT = "last_collector_abort_count"
META_ABORT_ERRORS = "last_collector_abort_errors"
META_SNAPSHOT_ALERT = "last_away_snapshot_alert_at"


@dataclass(frozen=True)
class EmailSendResult:
    sent: bool
    message_id: str | None = None
    error: str | None = None
    to_addrs: tuple[str, ...] = ()


def alerts_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("alerts") or {}


def _email_settings(config: dict[str, Any]) -> dict[str, Any] | None:
    cfg = alerts_config(config)
    email_cfg = cfg.get("email") or {}
    host = email_cfg.get("smtp_host")
    port = int(email_cfg.get("smtp_port", 587))
    username = email_cfg.get("username") or ""
    password = email_cfg.get("password") or ""
    from_addr = email_cfg.get("from_addr") or username
    to_addrs = email_cfg.get("to_addrs") or []
    use_tls = bool(email_cfg.get("use_tls", True))
    if not host or not username or not password or not to_addrs:
        return None
    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "from_addr": from_addr,
        "to_addrs": to_addrs,
        "use_tls": use_tls,
    }


def build_email_message(
    config: dict[str, Any],
    subject: str,
    body: str,
    *,
    attachments: list[Path] | None = None,
) -> EmailMessage | None:
    settings = _email_settings(config)
    if settings is None:
        return None
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings["from_addr"]
    msg["To"] = ", ".join(settings["to_addrs"])
    msg["Message-ID"] = make_msgid(domain="alpha-analytics.local")
    msg.set_content(body, charset="utf-8")
    for path in attachments or []:
        data = path.read_bytes()
        maintype = "image" if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} else "application"
        subtype = path.suffix.lower().lstrip(".") or "octet-stream"
        if subtype == "jpg":
            subtype = "jpeg"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)
    return msg


def _send_message(
    config: dict[str, Any],
    msg: EmailMessage,
    *,
    log_prefix: str = "[watchdog]",
) -> EmailSendResult:
    settings = _email_settings(config)
    if settings is None:
        print(f"{log_prefix} Email not configured (smtp_host/username/password/to_addrs)", file=sys.stderr)
        return EmailSendResult(sent=False, error="email not configured")
    if "Message-ID" not in msg:
        msg["Message-ID"] = make_msgid(domain="alpha-analytics.local")
    message_id = str(msg["Message-ID"])
    to_addrs = tuple(str(addr) for addr in settings["to_addrs"])
    recipients = "[redacted]" if is_serverless_mode(config) else list(to_addrs)
    try:
        with smtplib.SMTP(settings["host"], settings["port"], timeout=30) as smtp:
            if settings["use_tls"]:
                smtp.starttls()
            smtp.login(settings["username"], settings["password"])
            smtp.send_message(msg)
    except Exception as exc:
        reason = type(exc).__name__ if is_serverless_mode(config) else str(exc)
        print(f"{log_prefix} SMTP failed to {recipients} message-id={message_id}: {reason}", file=sys.stderr)
        return EmailSendResult(sent=False, message_id=message_id, error=str(exc)[:500], to_addrs=to_addrs)
    print(f"{log_prefix} Email sent to {recipients} message-id={message_id}")
    return EmailSendResult(sent=True, message_id=message_id, to_addrs=to_addrs)


def record_collector_success(config_path: Path | None = None) -> None:
    config = load_config(config_path)
    db = get_db(config)
    with db.connect() as conn:
        db.set_meta(conn, META_SUCCESS, now_iso())
        db.set_meta(conn, "last_collector_status", "ok")


def record_collector_failure(exc: BaseException, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    db = get_db(config)
    message = f"{type(exc).__name__}: {exc}"
    with db.connect() as conn:
        db.set_meta(conn, META_FAILURE, now_iso())
        db.set_meta(conn, META_FAILURE_MSG, message[:2000])
        db.set_meta(conn, "last_collector_status", "failed")


def record_collector_abort(
    reason: str,
    count: int,
    errors: int,
    config_path: Path | None = None,
) -> None:
    """Record an early cycle abort (timeout / high failure rate)."""
    config = load_config(config_path)
    db = get_db(config)
    with db.connect() as conn:
        db.set_meta(conn, META_ABORT_AT, now_iso())
        db.set_meta(conn, META_ABORT_REASON, str(reason)[:500])
        db.set_meta(conn, META_ABORT_COUNT, str(int(count)))
        db.set_meta(conn, META_ABORT_ERRORS, str(int(errors)))
        if is_serverless_mode(config):
            db.set_meta(conn, "last_collector_status", "aborted")


def collector_process_running() -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-f", "collector/scheduler.py"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def _collector_pids() -> list[int]:
    try:
        result = subprocess.run(
            ["pgrep", "-f", "collector/scheduler.py"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return []
        return [int(p) for p in result.stdout.split() if p.strip().isdigit()]
    except Exception:
        return []


def _collector_oldest_age_seconds() -> float | None:
    """Wall-clock age of the oldest matching scheduler process, or None."""
    pids = _collector_pids()
    if not pids:
        return None
    ages: list[float] = []
    now = time.time()
    for pid in pids:
        try:
            # macOS: ps -o lstart= ; fallback etime
            out = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(pid)],
                capture_output=True,
                text=True,
                check=False,
            )
            raw = (out.stdout or "").strip()
            if not raw:
                continue
            # e.g. "Sun Jul 19 20:47:09 2026"
            started = time.mktime(time.strptime(raw))
            ages.append(max(0.0, now - started))
        except Exception:
            continue
    return max(ages) if ages else None


def restart_collector_process() -> bool:
    """Kill stuck/dead scheduler and start a fresh detached process."""
    logs = ROOT / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    pid_file = logs / "collector.pid"
    log_file = logs / "collector.log"

    for pid in _collector_pids():
        try:
            os.kill(pid, 15)
            print(f"[watchdog] Sent SIGTERM to collector PID {pid}")
        except OSError as exc:
            print(f"[watchdog] Could not signal PID {pid}: {exc}", file=sys.stderr)

    deadline = time.time() + 8
    while time.time() < deadline and _collector_pids():
        time.sleep(0.4)
    for pid in _collector_pids():
        try:
            os.kill(pid, 9)
            print(f"[watchdog] Force-killed collector PID {pid}")
        except OSError:
            pass

    log = open(log_file, "ab", buffering=0)
    cmd = [sys.executable, str(ROOT / "collector" / "scheduler.py")]
    if Path("/usr/bin/caffeinate").exists():
        cmd = ["/usr/bin/caffeinate", "-i", *cmd]
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    pid_file.write_text(f"{proc.pid}\n", encoding="utf-8")
    print(f"[watchdog] Restarted collector (PID {proc.pid})")
    return True


def maybe_restart_collector(config_path: Path | None = None) -> bool:
    """Restart when missing, or alive-but-silent (e.g. Mac sleep stuck scheduler)."""
    config = load_config(config_path)
    cfg = alerts_config(config)
    if not cfg.get("auto_restart", True):
        return False

    max_silence = float(cfg.get("max_silence_hours", 2))
    cooldown_hours = float(cfg.get("restart_cooldown_hours", 1))
    # First cycle can take ~10–15 min; never kill a freshly started collector.
    grace_minutes = float(cfg.get("restart_grace_minutes", 25))
    db = get_db(config)
    with db.connect() as conn:
        last_success = db.get_meta(conn, META_SUCCESS)
        last_restart = db.get_meta(conn, META_LAST_RESTART)

    silence = _hours_since(last_success)
    running = collector_process_running()
    need = (not running) or (silence is not None and silence >= max_silence)
    if not need:
        return False

    if running:
        age_sec = _collector_oldest_age_seconds()
        if age_sec is not None and age_sec < grace_minutes * 60:
            print(
                f"[watchdog] Restart skipped: collector warming up "
                f"({age_sec / 60:.1f}m < {grace_minutes:g}m grace, silence={silence})"
            )
            return False

    restart_age = _hours_since(last_restart)
    if restart_age is not None and restart_age < cooldown_hours:
        print(
            f"[watchdog] Restart suppressed (cooldown {cooldown_hours:g}h, "
            f"last restart {last_restart})"
        )
        return False

    reason = (
        "process not running"
        if not running
        else f"silence {silence:.1f}h >= {max_silence:g}h (last success {last_success})"
    )
    print(f"[watchdog] Auto-restarting collector: {reason}")
    ok = restart_collector_process()
    if ok:
        with db.connect() as conn:
            db.set_meta(conn, META_LAST_RESTART, now_iso())
    return ok


def send_email_alert(config: dict[str, Any], subject: str, body: str) -> bool:
    msg = build_email_message(config, subject, body)
    if msg is None:
        print("[watchdog] Email not configured (smtp_host/username/password/to_addrs)", file=sys.stderr)
        return False
    return _send_message(config, msg).sent


def send_email_with_attachments(
    config: dict[str, Any],
    subject: str,
    body: str,
    attachments: list[Path],
    *,
    log_prefix: str = "[watchdog]",
) -> EmailSendResult:
    msg = build_email_message(config, subject, body, attachments=attachments)
    if msg is None:
        print(f"{log_prefix} Email not configured (smtp_host/username/password/to_addrs)", file=sys.stderr)
        return EmailSendResult(sent=False, error="email not configured")
    return _send_message(config, msg, log_prefix=log_prefix)


def _hours_since(ts: str | None) -> float | None:
    dt = parse_ts(ts) if ts else None
    if not dt:
        return None
    return (now_datetime() - dt).total_seconds() / 3600.0


def check_collector_health(
    config_path: Path | None = None,
    *,
    serverless: bool | None = None,
) -> list[str]:
    """Return human-readable alert reasons (empty if healthy)."""
    config = load_config(config_path)
    cfg = alerts_config(config)
    max_silence = float(cfg.get("max_silence_hours", 2))
    if serverless is None:
        serverless = is_serverless_mode(config)
    db = get_db(config)
    reasons: list[str] = []

    with db.connect() as conn:
        last_success = db.get_meta(conn, META_SUCCESS)
        last_failure = db.get_meta(conn, META_FAILURE)
        failure_msg = db.get_meta(conn, META_FAILURE_MSG) or ""
        last_abort = db.get_meta(conn, META_ABORT_AT)
        abort_reason = db.get_meta(conn, META_ABORT_REASON) or ""
        abort_count_raw = db.get_meta(conn, META_ABORT_COUNT)
        abort_errors_raw = db.get_meta(conn, META_ABORT_ERRORS)
        last_status = db.get_meta(conn, "last_collector_status") or ""

    if serverless:
        silence = _hours_since(last_success)
        failure_newer = False
        if last_failure:
            fail_dt = parse_ts(last_failure)
            succ_dt = parse_ts(last_success) if last_success else None
            failure_newer = succ_dt is None or (
                fail_dt is not None and fail_dt > succ_dt
            )
        if silence is None:
            reasons.append("从未记录成功的采集周期（可能刚安装或未启动采集器）")
        elif silence >= max_silence:
            reasons.append(
                f"已超过 {max_silence:g} 小时无成功采集（上次成功：{last_success or '无'}）"
            )
        if failure_newer and last_status in ("failed", "aborted"):
            reasons.append(
                f"最近采集周期未产出有效快照（状态={last_status}：{failure_msg[:200] or '无详情'}）"
            )
        if last_status == "aborted" and last_abort:
            try:
                abort_n = int(abort_count_raw) if abort_count_raw else 0
            except (TypeError, ValueError):
                abort_n = 0
            reasons.append(
                f"最近采集周期未完成（{abort_reason or 'aborted'}，已写入 {abort_n} 条快照）"
            )
        return reasons

    if not collector_process_running():
        reasons.append("采集器进程未运行（collector/scheduler.py）")

    silence = _hours_since(last_success)
    if silence is None:
        reasons.append("从未记录成功的采集周期（可能刚安装或未启动采集器）")
    elif silence >= max_silence:
        reasons.append(f"已超过 {max_silence:g} 小时无成功采集（上次成功：{last_success or '无'}）")

    fail_hours = _hours_since(last_failure)
    succ_hours = _hours_since(last_success)
    if last_failure and failure_msg:
        if succ_hours is None or (fail_hours is not None and fail_hours <= (succ_hours or 999)):
            reasons.append(f"最近采集失败：{failure_msg}")

    # Surface zero-success aborts newer than last success (proxy / network early stop).
    # Partial aborts (count > 0) already record success and must not spam alerts.
    abort_hours = _hours_since(last_abort)
    try:
        abort_count = int(abort_count_raw) if abort_count_raw is not None else -1
    except (TypeError, ValueError):
        abort_count = -1
    try:
        abort_errors = int(abort_errors_raw) if abort_errors_raw is not None else 0
    except (TypeError, ValueError):
        abort_errors = 0
    if (
        last_abort
        and abort_reason
        and abort_count == 0
        and (
            succ_hours is None
            or (abort_hours is not None and abort_hours <= (succ_hours or 999))
        )
    ):
        reasons.append(
            f"采集提前中止：{abort_reason}（成功 {abort_count} / 失败 {abort_errors}）"
        )

    return reasons


def maybe_send_alert(config_path: Path | None = None, *, force: bool = False) -> bool:
    config = load_config(config_path)
    cfg = alerts_config(config)
    if not cfg.get("enabled") and not force:
        return False

    reasons = check_collector_health(config_path)
    if not reasons:
        return False

    cooldown_hours = float(cfg.get("alert_cooldown_hours", 2))
    db = get_db(config)
    with db.connect() as conn:
        last_alert = db.get_meta(conn, META_LAST_ALERT)
    alert_age = _hours_since(last_alert)
    if alert_age is not None and alert_age < cooldown_hours and not force:
        print(f"[watchdog] Alert suppressed (cooldown {cooldown_hours}h)")
        return False

    body = "Alpha Analytics 采集器健康检查告警\n\n" + "\n".join(f"- {r}" for r in reasons)
    body += f"\n\n检查时间：{now_iso()}\n项目路径：{ROOT}"
    subject = "[Alpha Analytics] 采集器异常告警"
    sent = send_email_alert(config, subject, body)
    if sent:
        with db.connect() as conn:
            db.set_meta(conn, META_LAST_ALERT, now_iso())
    return sent


def maybe_send_snapshot_alert(config_path: Path | None = None, *, force: bool = False) -> bool:
    from collector.away_snapshot_report import check_away_snapshot_health

    config = load_config(config_path)
    cfg = alerts_config(config)
    if not cfg.get("enabled") and not force:
        return False

    reasons = check_away_snapshot_health(config)
    if not reasons:
        return False

    cooldown_hours = float(cfg.get("alert_cooldown_hours", 2))
    db = get_db(config)
    with db.connect() as conn:
        last_alert = db.get_meta(conn, META_SNAPSHOT_ALERT)
    alert_age = _hours_since(last_alert)
    if alert_age is not None and alert_age < cooldown_hours and not force:
        print(f"[watchdog] Snapshot alert suppressed (cooldown {cooldown_hours}h)")
        return False

    body = "Alpha Analytics 外出守护快照健康检查告警\n\n" + "\n".join(f"- {r}" for r in reasons)
    body += f"\n\n检查时间：{now_iso()}\n项目路径：{ROOT}"
    subject = "[Alpha Analytics] 外出守护快照异常"
    sent = send_email_alert(config, subject, body)
    if sent:
        with db.connect() as conn:
            db.set_meta(conn, META_SNAPSHOT_ALERT, now_iso())
    return sent


def run_watchdog_loop(config_path: Path | None = None) -> None:
    config = load_config(config_path)
    cfg = alerts_config(config)
    interval = int(cfg.get("check_interval_minutes", 15))
    print(
        f"[watchdog] Started, check every {interval} min "
        f"(enabled={cfg.get('enabled')}, auto_restart={cfg.get('auto_restart', True)})"
    )
    while True:
        try:
            maybe_restart_collector(config_path)
            maybe_send_alert(config_path)
            maybe_send_snapshot_alert(config_path)
        except Exception as exc:
            print(f"[watchdog] Check failed: {exc}", file=sys.stderr)
            traceback.print_exc()
        time.sleep(max(60, interval * 60))


def run_check_only(config_path: Path | None = None, *, force: bool = False) -> int:
    """Serverless health check: DB silence only, no local process restart."""
    reasons = check_collector_health(config_path, serverless=True)
    if reasons:
        print("Issues:")
        for r in reasons:
            print(f"  - {r}")
        maybe_send_alert(config_path, force=force)
        return 1
    print("Collector health OK (serverless)")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Collector health watchdog with email alerts")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--once", action="store_true", help="Run one check and exit")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Serverless mode: check DB silence and alert only (no process restart)",
    )
    parser.add_argument("--force", action="store_true", help="Send alert even if cooldown active")
    args = parser.parse_args()
    if args.check_only:
        raise SystemExit(run_check_only(args.config, force=args.force))
    if args.once:
        from collector.away_snapshot_report import check_away_snapshot_health

        reasons = check_collector_health(args.config)
        snapshot_reasons = check_away_snapshot_health(load_config(args.config))
        if reasons:
            print("Issues:")
            for r in reasons:
                print(f"  - {r}")
            maybe_send_alert(args.config, force=args.force)
        else:
            print("Collector health OK")
        if snapshot_reasons:
            print("Snapshot issues:")
            for r in snapshot_reasons:
                print(f"  - {r}")
            maybe_send_snapshot_alert(args.config, force=args.force)
        else:
            print("Away snapshot health OK")
    else:
        run_watchdog_loop(args.config)


if __name__ == "__main__":
    main()
