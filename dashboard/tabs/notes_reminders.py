from __future__ import annotations

from typing import Any

import streamlit as st

from db.backends import transient_turso_error
from db.dashboard_reads import dashboard_read
from db.repositories import notes as notes_repo
from notes.reminder_parser import format_condition_summary, parse_note_to_reminder_drafts


def _default_cooldown_hours(config: dict[str, Any]) -> float:
    cfg = config.get("note_reminders") or {}
    return float(cfg.get("default_cooldown_hours", 12))


def _default_change_window_hours(config: dict[str, Any]) -> float:
    cfg = config.get("note_reminders") or {}
    return float(cfg.get("default_change_window_hours", 2))


def _insert_drafts_for_note(
    db,
    config: dict[str, Any],
    *,
    token_id: int,
    note_id: int,
    body: str,
) -> int:
    drafts = parse_note_to_reminder_drafts(
        body,
        default_change_window_hours=_default_change_window_hours(config),
    )
    with db.connect() as conn:
        for draft in drafts:
            db.insert_reminder(
                conn,
                token_id=token_id,
                note_id=note_id,
                label=draft.label,
                condition=draft.condition,
                status=notes_repo.REMINDER_STATUS_DRAFT,
                trigger_mode=draft.trigger_mode,
                cooldown_hours=draft.cooldown_hours or _default_cooldown_hours(config),
            )
    return len(drafts)


def render_notes_and_reminders(
    db,
    config: dict[str, Any],
    token: dict[str, Any],
) -> None:
    token_id = int(token["id"])
    symbol = str(token["symbol"])
    st.subheader("笔记与提醒")

    with st.form(f"note_form_{token_id}", clear_on_submit=True):
        note_text = st.text_area(
            "写笔记",
            placeholder=(
                "例如：价格跌到 0.145 提醒我考虑买回；"
                "如果上合约了立刻提醒我；"
                "前十占比 2 小时内下降 0.5% 再看看；"
                "或：KOL占比单日下降 1%。"
            ),
            height=120,
        )
        submitted = st.form_submit_button("保存笔记", type="primary")
        if submitted:
            body = (note_text or "").strip()
            if not body:
                st.error("笔记内容不能为空")
            else:
                drafts = parse_note_to_reminder_drafts(
                    body,
                    default_change_window_hours=_default_change_window_hours(config),
                )
                with db.connect() as conn:
                    note_id = db.insert_note(conn, token_id, body)
                    for draft in drafts:
                        db.insert_reminder(
                            conn,
                            token_id=token_id,
                            note_id=note_id,
                            label=draft.label,
                            condition=draft.condition,
                            status=notes_repo.REMINDER_STATUS_DRAFT,
                            trigger_mode=draft.trigger_mode,
                            cooldown_hours=draft.cooldown_hours
                            or _default_cooldown_hours(config),
                        )
                if drafts:
                    st.success(f"已保存笔记，并生成 {len(drafts)} 条提醒草稿，请确认后启用。")
                else:
                    st.success("已保存笔记。未识别出提醒条件，可手动补充或改写笔记。")
                st.rerun()

    try:
        with dashboard_read(db) as conn:
            all_notes = db.get_notes_for_token(conn, token_id, include_archived=True)
            reminders = db.get_reminders_for_token(conn, token_id, include_completed=True)
    except ValueError as exc:
        if not db.uses_turso or not transient_turso_error(exc):
            raise
        st.warning("笔记和提醒暂时无法读取，请稍后刷新。")
        return

    if reminders:
        st.markdown("#### 提醒事项")
        for reminder in reminders:
            rid = int(reminder["id"])
            status = reminder.get("status", "")
            condition = reminder.get("condition") or {}
            summary = format_condition_summary(condition)
            status_label = {
                notes_repo.REMINDER_STATUS_DRAFT: "草稿",
                notes_repo.REMINDER_STATUS_ACTIVE: "启用",
                notes_repo.REMINDER_STATUS_PAUSED: "暂停",
                notes_repo.REMINDER_STATUS_COMPLETED: "已完成",
            }.get(status, status)
            with st.container(border=True):
                st.markdown(f"**{reminder.get('label') or summary}**")
                st.caption(
                    f"状态：{status_label} · 模式：{reminder.get('trigger_mode')} · "
                    f"冷却：{reminder.get('cooldown_hours')}h"
                )
                if reminder.get("note_body"):
                    st.caption(f"来源笔记：{reminder['note_body'][:120]}")
                st.text(summary)

                c1, c2, c3, c4 = st.columns(4)
                if status == notes_repo.REMINDER_STATUS_DRAFT:
                    if c1.button("启用", key=f"activate_reminder_{rid}"):
                        with db.connect() as conn:
                            db.update_reminder(
                                conn,
                                rid,
                                status=notes_repo.REMINDER_STATUS_ACTIVE,
                            )
                        st.rerun()
                if status == notes_repo.REMINDER_STATUS_ACTIVE:
                    if c2.button("暂停", key=f"pause_reminder_{rid}"):
                        with db.connect() as conn:
                            db.update_reminder(
                                conn,
                                rid,
                                status=notes_repo.REMINDER_STATUS_PAUSED,
                            )
                        st.rerun()
                if status == notes_repo.REMINDER_STATUS_PAUSED:
                    if c2.button("恢复", key=f"resume_reminder_{rid}"):
                        with db.connect() as conn:
                            db.update_reminder(
                                conn,
                                rid,
                                status=notes_repo.REMINDER_STATUS_ACTIVE,
                            )
                        st.rerun()
                if status in {
                    notes_repo.REMINDER_STATUS_DRAFT,
                    notes_repo.REMINDER_STATUS_ACTIVE,
                    notes_repo.REMINDER_STATUS_PAUSED,
                }:
                    if c3.button("删除", key=f"delete_reminder_{rid}"):
                        with db.connect() as conn:
                            db.delete_reminder(conn, rid)
                        st.rerun()
                if reminder.get("last_triggered_at"):
                    st.caption(f"上次触发：{reminder['last_triggered_at']}")

    note_ids_with_reminders = {
        int(r["note_id"]) for r in reminders if r.get("note_id") is not None
    }
    active_notes = [n for n in all_notes if n.get("status") == notes_repo.NOTE_STATUS_ACTIVE]
    archived_notes = [n for n in all_notes if n.get("status") == notes_repo.NOTE_STATUS_ARCHIVED]

    if active_notes:
        st.markdown("#### 历史笔记")
        for note in active_notes:
            _render_note_card(
                db,
                config,
                token_id=token_id,
                note=note,
                has_reminder=int(note["id"]) in note_ids_with_reminders,
                archived=False,
            )

    if archived_notes:
        st.markdown("#### 已归档")
        st.caption("误点归档的笔记仍保留，可恢复或从中重新识别提醒。")
        for note in archived_notes:
            _render_note_card(
                db,
                config,
                token_id=token_id,
                note=note,
                has_reminder=int(note["id"]) in note_ids_with_reminders,
                archived=True,
            )

    if not active_notes and not archived_notes and not reminders:
        st.info(f"暂无 {symbol} 的笔记或提醒。可在上方写第一条笔记。")


def _render_note_card(
    db,
    config: dict[str, Any],
    *,
    token_id: int,
    note: dict[str, Any],
    has_reminder: bool,
    archived: bool,
) -> None:
    nid = int(note["id"])
    body = str(note.get("body") or "")
    with st.container(border=True):
        st.markdown(body)
        st.caption(f"{note['created_at']}" + (" · 已归档" if archived else ""))
        cols = st.columns(3)
        if archived:
            if cols[0].button("恢复", key=f"unarchive_note_{nid}"):
                with db.connect() as conn:
                    db.unarchive_note(conn, nid)
                st.rerun()
        else:
            if cols[0].button("归档", key=f"archive_note_{nid}"):
                with db.connect() as conn:
                    db.archive_note(conn, nid)
                st.rerun()
        if not has_reminder:
            drafts = parse_note_to_reminder_drafts(
                body,
                default_change_window_hours=_default_change_window_hours(config),
            )
            if drafts and cols[1].button("识别提醒", key=f"parse_note_{nid}"):
                created = _insert_drafts_for_note(
                    db,
                    config,
                    token_id=token_id,
                    note_id=nid,
                    body=body,
                )
                if created:
                    st.success(f"已生成 {created} 条提醒草稿，请确认后启用。")
                st.rerun()
