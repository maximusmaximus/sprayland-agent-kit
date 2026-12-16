"""
sprayland-inline — Native Hermes Telegram Inline Button Plugin for @your_sprayland_bot.

Registers a scoped `CallbackQueryHandler(pattern=r"^spl:")` ahead of Hermes core handlers
via `ctx.register_telegram_handler(...)` so inline Claim, Approve & Keep Going (Auto-Claim),
Next Wide Area, Solidify Land, 3D Preview Approve/Reject, and GLP Pairing buttons execute
instantly right inside Telegram without polling conflicts or LLM chatter.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)
_BOOT_RESUME_STARTED = False

_GLP_RE = re.compile(r"^\s*(GLP-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4})\s*$", re.IGNORECASE)
_TARGET_CMD_RE = re.compile(r"^\s*/target(?:@[A-Za-z0-9_]+)?(?:\s+(.+))?\s*$", re.IGNORECASE)
_ALERTS_CMD_RE = re.compile(
    r"^\s*(?:/(?:alerts|proposals|notifications)(?:@[A-Za-z0-9_]+)?|🔔 Alerts & Proposals|📋 Pending Proposals)\s*$",
    re.IGNORECASE,
)


def _matches_configured_bot(bot_username: str) -> bool:
    want = (os.environ.get("TELEGRAM_BOT_USERNAME") or "").strip().lstrip("@").lower()
    if not want or not bot_username:
        return True
    return bot_username.strip().lstrip("@").lower() == want

_QUICK_TARGET_AREAS = [
    ("SF · Mission District", "Mission District, San Francisco"),
    ("SF · North Beach & Waterfront", "North Beach, San Francisco"),
    ("SF · Financial & Embarcadero", "Embarcadero, San Francisco"),
    ("Oakland · Downtown & Lake", "Downtown Oakland, CA"),
    ("Berkeley · Campus & Downtown", "Downtown Berkeley, CA"),
    ("Austin · Downtown", "Austin, TX"),
]


def _repo_bin_dir() -> Path:
    custom = os.environ.get("SPRAYLAND_REPO_DIR")
    if custom:
        return Path(custom).expanduser() / "bin"
    # Resolve from plugin symlink location: <repo>/hermes_plugin/sprayland-inline/__init__.py
    resolved = Path(__file__).resolve()
    cand = resolved.parents[2] / "bin"
    if (cand / "spray_scout.py").exists():
        return cand
    return Path.home() / "sprayland-agent" / "bin"


def _ensure_bin_on_path() -> None:
    bdir = str(_repo_bin_dir())
    if bdir not in sys.path:
        sys.path.insert(0, bdir)


def _to_ptb_markup(rows: List[List[Dict[str, str]]]):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    kb_rows = []
    for row in rows:
        btns = []
        for b in row:
            txt = str(b.get("text") or "").strip()[:36]
            if not txt:
                continue
            if b.get("url"):
                btns.append(InlineKeyboardButton(text=txt, url=str(b["url"])))
            elif b.get("callback_data"):
                btns.append(InlineKeyboardButton(text=txt, callback_data=str(b["callback_data"])[:64]))
        if btns:
            kb_rows.append(btns)
    return InlineKeyboardMarkup(kb_rows) if kb_rows else None


def _claimed_inline_rows(claim_res: Dict[str, Any]) -> List[List[Dict[str, str]]]:
    pid = str(claim_res.get("parcelId") or "")
    url = str(claim_res.get("spraylandUrl") or "")
    next_idx = int(claim_res.get("nextIndex", 1))
    rows: List[List[Dict[str, str]]] = []
    row1: List[Dict[str, str]] = []
    if url:
        row1.append({"text": "🔗 Visit Live on SPRAY.LAND", "url": url})
    if pid:
        row1.append({"text": "🏗️ Solidify This Land", "callback_data": f"spl:solidify:{pid}"})
    if row1:
        rows.append(row1)
    rows.append([
        {"text": "⏭️ Next Wide Area", "callback_data": f"spl:next:{next_idx}"},
        {"text": "🚀 Auto-Claim More", "callback_data": f"spl:autonext:{next_idx}"},
    ])
    return rows


def _auto_claimed_inline_rows(auto_res: Dict[str, Any]) -> List[List[Dict[str, str]]]:
    rows: List[List[Dict[str, str]]] = []
    for item in (auto_res.get("claimed") or [])[:4]:
        pid = str(item.get("parcelId") or "")
        url = str(item.get("spraylandUrl") or "")
        short = str(item.get("customName") or pid)[:16]
        row: List[Dict[str, str]] = []
        if url:
            row.append({"text": f"🔗 {short}", "url": url})
        if pid:
            row.append({"text": f"🏗️ Solidify {short}", "callback_data": f"spl:solidify:{pid}"})
        if row:
            rows.append(row)
    next_idx = int(auto_res.get("nextIndex", 1))
    rows.append([{"text": "⏭️ Scout Next Wide Area", "callback_data": f"spl:next:{next_idx}"}])
    return rows


def _solidify_inline_rows(bp: Dict[str, Any]) -> List[List[Dict[str, str]]]:
    pid = str(bp.get("parcelId") or "")
    url = str(bp.get("spraylandUrl") or "")
    rows: List[List[Dict[str, str]]] = [
        [
            {"text": "🎯 Launch Free IRL Quest", "callback_data": f"spl:quest:{pid}"},
            {"text": "🎮 Add Signal Hunt Activity", "callback_data": f"spl:act:{pid}"},
        ]
    ]
    models = bp.get("suggestedModels") or []
    if models:
        m_row: List[Dict[str, str]] = []
        for i, m in enumerate(models[:2]):
            lbl = str(m.get("title") or f"Model #{i+1}")[:18]
            m_row.append({"text": f"🖼️ Preview {lbl}", "callback_data": f"spl:prev3d:{pid}:{i}"})
        if m_row:
            rows.append(m_row)
    if url:
        rows.append([{"text": "🔗 Visit Live on SPRAY.LAND", "url": url}])
    return rows


def _wire_sprayland_telegram(app: Any, adapter: Any) -> None:
    """Attach scoped `spl:` CallbackQueryHandler and instant `GLP-...` pairing handler."""
    try:
        from telegram.ext import ApplicationHandlerStop, CallbackQueryHandler, MessageHandler, filters
    except Exception as exc:
        logger.warning("[sprayland-inline] python-telegram-bot unavailable: %s", exc)
        return

    _ensure_bin_on_path()
    _inline_gate_secret = ""
    try:
        from spray_models3d import register_inline_ui_gate

        _inline_gate_secret = register_inline_ui_gate(app)
        logger.info("[sprayland-inline] Bound live Telegram inline UI gate (pid=%d).", os.getpid())
    except Exception as exc:
        logger.warning("[sprayland-inline] inline UI gate not bound: %s", exc)
    _active_batch_tasks: Dict[str, Any] = {}
    _active_batch_meta: Dict[str, Dict[str, Any]] = {}

    def _next_draft_id() -> int:
        return (int(time.time() * 1000) % 1_900_000_000) + 1

    async def _push_status_pill(bot: Any, cid: int, draft_id: int, text: str) -> bool:
        """Push live progress to Telegram's native floating status pill (sendMessageDraft + typing)."""
        pushed = False
        try:
            if int(cid) > 0 and hasattr(bot, "send_message_draft"):
                await bot.send_message_draft(
                    chat_id=int(cid),
                    draft_id=int(draft_id),
                    text=str(text)[:4000],
                )
                pushed = True
        except Exception as exc:
            logger.debug("[sprayland-inline] send_message_draft unavailable/skipped: %s", exc)
        try:
            await bot.send_chat_action(chat_id=int(cid), action="typing")
        except Exception:
            pass
        return pushed

    async def _finalize_pill_card(bot: Any, cid: int, status_msg: Any, text: str, markup: Any = None) -> None:
        """Send final result as a fresh message (dismissing Telegram's draft pill) and clean up temp status_msg."""
        try:
            await bot.send_message(
                chat_id=cid,
                text=text,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            if status_msg is not None:
                try:
                    await status_msg.delete()
                except Exception:
                    pass
            return
        except Exception:
            pass
        if status_msg is not None:
            try:
                await status_msg.edit_text(
                    text=text,
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
            except Exception:
                pass

    async def _run_with_live_pill(bot: Any, cid: int, pill_text: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Run a blocking callable in a thread while keeping Telegram's floating pop-up status pill alive."""
        draft_id = _next_draft_id()
        await _push_status_pill(bot, cid, draft_id, pill_text)

        async def _keepalive() -> None:
            try:
                while True:
                    await asyncio.sleep(4.5)
                    await _push_status_pill(bot, cid, draft_id, pill_text)
            except asyncio.CancelledError:
                return

        ka_task = asyncio.create_task(_keepalive())
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        finally:
            ka_task.cancel()
            try:
                await ka_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    async def _launch_batch_publish(
        bot: Any,
        cid: int,
        bid: str,
        mcode: str,
        approve_all_flag: bool,
        *,
        resumed: bool = False,
    ) -> bool:
        from spray_batch import (
            batch_counts,
            build_batch_error_recovery_card,
            format_live_pill_text,
            format_progress_bar,
            load_batch,
            publish_approved_batch,
            save_batch,
        )
        from spray_models3d import human_inline_button_context

        existing_task = _active_batch_tasks.get(bid)
        if existing_task and not existing_task.done():
            meta = _active_batch_meta.get(bid)
            if meta:
                await _push_status_pill(bot, cid, int(meta["draft_id"]), str(meta.get("pill_text") or "🚀 Publishing..."))
            return False

        batch_obj = await asyncio.to_thread(load_batch, bid)
        if not batch_obj:
            return False

        c = batch_counts(batch_obj)
        already_done = c["placed"] + c["submitted"]
        total_n = max(1, c["total"])
        rem_n = (c["pending"] + c["skipped"] + c["approved"] + c["failed"]) if approve_all_flag else (c["approved"] + c["failed"])
        next_num = already_done + 1
        next_title = "next model"
        for idx_i, it_i in enumerate(batch_obj.get("items") or []):
            dec_i = it_i.get("decision")
            if (approve_all_flag and dec_i in ("pending", "skipped", "approved", "failed")) or (
                not approve_all_flag and dec_i in ("approved", "failed")
            ):
                next_num = idx_i + 1
                next_title = str(it_i.get("title") or f"Model {next_num}")
                break

        initial_pill = format_live_pill_text(
            batch_obj,
            phase="starting",
            item_title=next_title,
            item_num=next_num,
            done_total=already_done,
            remaining=rem_n,
            resumed_from=already_done,
        )
        live_mk = _to_ptb_markup([[
            {"text": "📊 Live Status", "callback_data": f"spl:btinfo:{bid}"},
            {"text": "🛑 Stop Publishing", "callback_data": f"spl:btst:{bid}"},
        ]])
        is_resume_run = resumed or (already_done > 0)
        start_hdr = (
            f"🔄 Resuming {batch_obj.get('title', 'your batch')} ({batch_obj.get('land_name', 'your land')})\n"
            f"• Progress: {format_progress_bar(already_done, total_n)}\n"
            f"• Picking up at #{next_num} of {total_n} ({next_title}) · {already_done} already placed"
            if is_resume_run
            else (
                f"🚀 Publishing {batch_obj.get('title', 'your batch')} to {batch_obj.get('land_name', 'your land')}...\n"
                f"• Progress: {format_progress_bar(already_done, total_n)}\n"
                f"• Starting with #{next_num} of {total_n} ({next_title})"
            )
        )
        status_msg = await bot.send_message(
            chat_id=cid,
            text=start_hdr,
            reply_markup=live_mk,
            disable_web_page_preview=True,
        )

        draft_id = _next_draft_id()
        meta: Dict[str, Any] = {
            "chat_id": cid,
            "draft_id": draft_id,
            "pill_text": initial_pill,
            "last_push": time.monotonic(),
        }
        _active_batch_meta[bid] = meta
        await _push_status_pill(bot, cid, draft_id, initial_pill)
        loop = asyncio.get_running_loop()

        def _progress_cb(ptxt: str, prows: List[List[Dict[str, str]]]) -> None:
            async def _upd() -> None:
                try:
                    await status_msg.edit_text(
                        text=ptxt,
                        reply_markup=_to_ptb_markup(prows),
                        disable_web_page_preview=True,
                    )
                except Exception:
                    pass

            loop.call_soon_threadsafe(lambda: asyncio.create_task(_upd()))

        def _pill_cb(pill_txt: str) -> None:
            meta["pill_text"] = pill_txt
            now_m = time.monotonic()
            if (now_m - float(meta.get("last_push") or 0.0)) < 0.8:
                return
            meta["last_push"] = now_m

            async def _upd_pill() -> None:
                await _push_status_pill(bot, cid, draft_id, pill_txt)

            loop.call_soon_threadsafe(lambda: asyncio.create_task(_upd_pill()))

        def _run_pub() -> Dict[str, Any]:
            with human_inline_button_context(_inline_gate_secret):
                return publish_approved_batch(
                    bid,
                    mode="agent" if mcode == "a" else "hybrid",
                    approve_all_first=approve_all_flag,
                    progress_cb=_progress_cb,
                    pill_cb=_pill_cb,
                    chat_id=str(cid),
                )

        async def _pill_keepalive() -> None:
            try:
                while True:
                    await asyncio.sleep(4.5)
                    cur_txt = str(meta.get("pill_text") or "")
                    if cur_txt:
                        meta["last_push"] = time.monotonic()
                        await _push_status_pill(bot, cid, draft_id, cur_txt)
            except asyncio.CancelledError:
                return

        async def _bg_job() -> None:
            ka_task = asyncio.create_task(_pill_keepalive())
            try:
                res_p = await asyncio.to_thread(_run_pub)
                ka_task.cancel()
                try:
                    await ka_task
                except asyncio.CancelledError:
                    pass
                if res_p.get("card"):
                    ftxt = res_p["card"]
                    frows = res_p.get("inline_rows") or []
                else:
                    latest_b = await asyncio.to_thread(load_batch, bid)
                    ftxt, frows = build_batch_error_recovery_card(
                        latest_b,
                        res_p.get("error") or "Publishing paused",
                        batch_id=bid,
                        mode="agent" if mcode == "a" else "hybrid",
                    )
                await _finalize_pill_card(bot, cid, status_msg, ftxt, _to_ptb_markup(frows))
            except Exception as exc:
                ka_task.cancel()
                try:
                    await ka_task
                except asyncio.CancelledError:
                    pass
                logger.warning("[sprayland-inline] batch publish error (%s): %s", bid, exc, exc_info=True)
                try:
                    latest_b = await asyncio.to_thread(load_batch, bid)
                    if latest_b and latest_b.get("status") == "publishing":
                        latest_b["status"] = "paused"
                        await asyncio.to_thread(save_batch, latest_b)
                    etxt, erows = build_batch_error_recovery_card(
                        latest_b,
                        exc,
                        batch_id=bid,
                        mode="agent" if mcode == "a" else "hybrid",
                    )
                    await _finalize_pill_card(bot, cid, status_msg, etxt, _to_ptb_markup(erows))
                except Exception:
                    pass
            finally:
                if not ka_task.done():
                    ka_task.cancel()
                _active_batch_tasks.pop(bid, None)
                _active_batch_meta.pop(bid, None)

        _active_batch_tasks[bid] = asyncio.create_task(_bg_job())
        return True

    async def _send_batch_item_photo(bot: Any, cid: int, batch_obj: Dict[str, Any], item_idx: int) -> None:
        from spray_batch import format_item_review_card

        prev_path, cap, irows = format_item_review_card(batch_obj, item_idx)
        mk = _to_ptb_markup(irows)
        if prev_path and Path(prev_path).exists():
            with open(prev_path, "rb") as fh:
                await bot.send_photo(chat_id=cid, photo=fh, caption=cap[:1020], reply_markup=mk)
        else:
            await bot.send_message(chat_id=cid, text=cap, reply_markup=mk, disable_web_page_preview=True)

    async def _on_callback(update: Any, context: Any) -> None:
        query = update.callback_query
        if not query or not query.data or not str(query.data).startswith("spl:"):
            return

        # Enforce Hermes's native authorization gate
        try:
            cb = adapter._callback_ctx(query)
            if not await adapter._callback_authorized(query, cb, "Unauthorized."):
                return
        except Exception as exc:
            logger.warning("[sprayland-inline] auth check error: %s", exc)
            await query.answer(text="Authorization error.")
            return

        data = str(query.data)
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        arg1 = parts[2] if len(parts) > 2 else ""
        arg2 = parts[3] if len(parts) > 3 else ""
        arg3 = parts[4] if len(parts) > 4 else ""
        chat_id = query.message.chat_id if query.message else None
        if chat_id is None:
            await query.answer(text="Missing chat context.")
            return

        _ensure_bin_on_path()

        try:
            if action == "pair":
                await query.answer(text="Opening pairing guide...")
                from spray_notify import pairing_instructions_text

                markup = _to_ptb_markup([
                    [{"text": "🔗 Open spray.land to Get Code", "url": "https://spray.land"}],
                ])
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=pairing_instructions_text(),
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
                return

            if action == "next":
                await query.answer(text="🗺️ Scouting next wide-open plaza...")
                idx = int(arg1) if arg1.isdigit() else None
                from spray_scout import build_scout_inline_rows, format_scout_card, suggest_next_open_plaza

                res = await asyncio.to_thread(suggest_next_open_plaza, idx)
                text = format_scout_card(res)
                markup = _to_ptb_markup(build_scout_inline_rows(res)) if res.get("ok") else None
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
                return

            if action == "claim":
                await query.answer(text="⏳ Claiming spot on SPRAY.LAND...")
                from spray_scout import claim_candidate_by_id

                res = await asyncio.to_thread(claim_candidate_by_id, arg1)
                if res.get("ok"):
                    markup = _to_ptb_markup(_claimed_inline_rows(res))
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res["card"],
                        reply_markup=markup,
                        disable_web_page_preview=True,
                    )
                else:
                    from spray_validate import format_user_error

                    info = format_user_error(res.get("error") or "Claim failed", context="that land")
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=f"⚠️ Couldn't Claim That Spot\n• What happened: {info['summary']}\n\n💡 Options: {info['hint']}",
                        reply_markup=_to_ptb_markup([
                            [
                                {"text": "🔁 Try Again", "callback_data": f"spl:claim:{arg1}"},
                                {"text": "⏭️ Next Open Spot", "callback_data": "spl:next:0"},
                            ]
                        ]),
                        disable_web_page_preview=True,
                    )
                return

            if action in ("auto", "autonext"):
                await query.answer(text="🚀 Approve & Keep Going — auto-claiming outward...")
                from spray_scout import auto_claim_outward, suggest_next_open_plaza

                cid = arg1
                if action == "autonext":
                    idx = int(arg1) if arg1.isdigit() else None
                    nxt = await asyncio.to_thread(suggest_next_open_plaza, idx)
                    if not nxt.get("ok") or not nxt.get("topCandidate"):
                        await context.bot.send_message(chat_id=chat_id, text="❌ No open plazas left to claim.")
                        return
                    cid = nxt["topCandidate"]["candidate_id"]

                res = await asyncio.to_thread(auto_claim_outward, cid, max_claims=3)
                if res.get("ok"):
                    markup = _to_ptb_markup(_auto_claimed_inline_rows(res))
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res["card"],
                        reply_markup=markup,
                        disable_web_page_preview=True,
                    )
                else:
                    from spray_validate import format_user_error

                    info = format_user_error(res.get("error") or "Auto-claim stopped", context="auto-claiming")
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=f"⚠️ Auto-Claim Paused\n• What happened: {info['summary']}\n\n💡 Options: {info['hint']}",
                        reply_markup=_to_ptb_markup([
                            [
                                {"text": "🔁 Retry Auto-Claim", "callback_data": f"spl:auto:{cid}"},
                                {"text": "⏭️ Next Wide Area", "callback_data": "spl:next:0"},
                            ]
                        ]),
                        disable_web_page_preview=True,
                    )
                return

            if action == "solidify":
                await query.answer(text="🎨 Asking what you'd like to build on this land...")
                from spray_director import build_land_design_prompt_card

                txt, rows = await asyncio.to_thread(build_land_design_prompt_card, arg1, mode="hybrid")
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=txt,
                    reply_markup=_to_ptb_markup(rows),
                    disable_web_page_preview=True,
                )
                return

            if action == "idea":
                vibe = arg2 or "surprise"
                await query.answer(text="🎨 Sketching your rough concept preview...")
                status_msg = await context.bot.send_message(
                    chat_id=chat_id,
                    text="🎨 Designing and sketching a rough concept preview for your land...",
                    disable_web_page_preview=True,
                )
                from spray_director import create_concept_preview

                res = await _run_with_live_pill(
                    context.bot,
                    chat_id,
                    "🎨 Sketching your rough concept preview...",
                    create_concept_preview,
                    parcel_id=arg1,
                    vibe_key=vibe,
                    send_tg=True,
                    mode="hybrid",
                )
                if res.get("ok"):
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        "✅ Your rough concept preview is ready above — tap Build Full 3D Model, Edit Title / Desc, or Improve Idea More!",
                    )
                else:
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        f"❌ Couldn't sketch that concept right now: {res.get('error', 'Please try again in a moment.')}",
                    )
                return

            if action == "imprc":
                await query.answer(text="✨ Elevating your 3D design...")
                from spray_director import clear_pending_edit, iterate_concept

                await asyncio.to_thread(clear_pending_edit, str(chat_id))
                status_msg = await context.bot.send_message(
                    chat_id=chat_id,
                    text="✨ Upgrading the sculptural details and sketching a fresh rough preview...",
                    disable_web_page_preview=True,
                )

                res = await _run_with_live_pill(
                    context.bot,
                    chat_id,
                    "✨ Upgrading sculptural details & sketching fresh preview...",
                    iterate_concept,
                    arg1,
                    send_tg=True,
                )
                if res.get("ok"):
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        "✅ Upgraded rough concept preview sent above!",
                    )
                else:
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        f"❌ Couldn't improve that concept right now: {res.get('error', 'Please try again.')}",
                    )
                return

            if action == "editc":
                await query.answer(text="✏️ Opening Title / Description editor...")
                from spray_director import build_edit_menu_card

                txt, rows = await asyncio.to_thread(build_edit_menu_card, arg1)
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=txt,
                    reply_markup=_to_ptb_markup(rows) if rows else None,
                    disable_web_page_preview=True,
                )
                return

            if action in ("editt", "editd", "editb"):
                field_map = {"editt": "title", "editd": "description", "editb": "both"}
                fld = field_map[action]
                from spray_director import load_concept, set_pending_edit

                rec = await asyncio.to_thread(load_concept, arg1)
                if not rec or rec.get("status") == "cancelled":
                    await query.answer(text="Concept no longer active.")
                    await context.bot.send_message(chat_id=chat_id, text="❌ That concept preview is no longer active.")
                    return
                await asyncio.to_thread(set_pending_edit, str(chat_id), arg1, fld)
                await query.answer(text="✏️ Ready for your reply!")
                if fld == "title":
                    prompt_txt = (
                        "🏷️ Send your new title (up to 48 characters, no links) — or tap Cancel Edit below."
                    )
                elif fld == "description":
                    prompt_txt = (
                        "📝 Send your new description (up to 240 characters, 45 words max, no links) — or tap Cancel Edit below."
                    )
                else:
                    prompt_txt = (
                        "✏️ Send your new Title | Description (separated by | or on two lines).\n"
                        "Example:\nLantern Walk Beacon | Weathered stone coastal lighthouse glowing amber at dusk."
                    )
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=prompt_txt,
                    reply_markup=_to_ptb_markup([[{"text": "↩️ Cancel Edit", "callback_data": f"spl:editx:{arg1}"}]]),
                    disable_web_page_preview=True,
                )
                return

            if action == "editx":
                from spray_director import clear_pending_edit

                await asyncio.to_thread(clear_pending_edit, str(chat_id))
                await query.answer(text="↩️ Edit cancelled.")
                await context.bot.send_message(
                    chat_id=chat_id,
                    text="↩️ Edit cancelled — your rough concept preview is unchanged.",
                    disable_web_page_preview=True,
                )
                return

            if action == "buildc":
                await query.answer(text="🚀 Building your 3D model...")
                from spray_director import build_3d_from_concept, clear_pending_edit

                await asyncio.to_thread(clear_pending_edit, str(chat_id))
                status_msg = await context.bot.send_message(
                    chat_id=chat_id,
                    text="🛠️ Sculpting and polishing your 3D model — your 3-angle preview will be ready in about a minute...",
                    disable_web_page_preview=True,
                )

                res = await _run_with_live_pill(
                    context.bot,
                    chat_id,
                    "🛠️ Sculpting and rendering your 3-angle 3D preview...",
                    build_3d_from_concept,
                    arg1,
                    send_tg=True,
                )
                if res.get("ok"):
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        "✅ Your 3-angle 3D preview is ready above — tap Approve & Place 3D if you love it!",
                    )
                else:
                    from spray_validate import format_user_error

                    info = format_user_error(res.get("error") or "3D build failed", context="this 3D build")
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        f"⚠️ Couldn't Build 3D Model Right Now\n• What happened: {info['summary']}\n\n💡 Options: {info['hint']}",
                        _to_ptb_markup([
                            [
                                {"text": "🔁 Retry 3D Build", "callback_data": f"spl:buildc:{arg1}"},
                                {"text": "✨ Refine Concept", "callback_data": f"spl:imprc:{arg1}"},
                            ],
                            [{"text": "❌ Discard Concept", "callback_data": f"spl:cancelc:{arg1}"}],
                        ]),
                    )
                return

            if action == "cancelc":
                await query.answer(text="🗑️ Discarded rough concept.")
                from spray_director import cancel_concept, clear_pending_edit

                await asyncio.to_thread(clear_pending_edit, str(chat_id))
                res = await asyncio.to_thread(cancel_concept, arg1)
                await context.bot.send_message(chat_id=chat_id, text=res.get("card") or "🗑️ Concept discarded.")
                return

            if action == "quest":
                await query.answer(text="🎯 Launching free IRL Art Quest...")
                from spray_http import parcel_web_url
                from spray_solidify import launch_art_quest

                res = await asyncio.to_thread(
                    launch_art_quest,
                    parcel_id=arg1,
                    title=f"Awaken {arg1}",
                    prompt="Visit in AR, add 3+ voxel blocks, and help awaken this Land permanently!",
                    bounty_eth=0.0,
                    mode="hybrid",
                )
                markup = _to_ptb_markup([[{"text": "🔗 Visit Live on SPRAY.LAND", "url": parcel_web_url(arg1)}]])
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=res.get("card") or f"❌ Quest failed: {res.get('error')}",
                    reply_markup=markup if res.get("ok") else None,
                    disable_web_page_preview=True,
                )
                return

            if action == "act":
                await query.answer(text="🎮 Publishing Hidden Signal Hunt Activity...")
                from spray_http import parcel_web_url
                from spray_solidify import publish_activity_from_template

                res = await asyncio.to_thread(
                    publish_activity_from_template,
                    parcel_id=arg1,
                    template_id="hidden-signal-hunt",
                    mode="hybrid",
                )
                markup = _to_ptb_markup([[{"text": "🔗 Visit Live on SPRAY.LAND", "url": parcel_web_url(arg1)}]])
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=res.get("card") or f"❌ Activity failed: {res.get('error')}",
                    reply_markup=markup if res.get("ok") else None,
                    disable_web_page_preview=True,
                )
                return

            if action == "prev3d":
                await query.answer(text="🖼️ Rendering 3D visual preview...")
                from spray_confirm import get_state_dir
                from spray_models3d import stage_catalog_preview

                cache_p = get_state_dir() / f"bp_{arg1}.json"
                models = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else []
                m_idx = int(arg2) if arg2.isdigit() else 0
                if not models or m_idx >= len(models):
                    await context.bot.send_message(chat_id=chat_id, text="❌ Preview list expired — tap 🏗️ Solidify again.")
                    return
                item_id = models[m_idx]["catalogItemId"]
                res = await asyncio.to_thread(
                    stage_catalog_preview,
                    catalog_item_id=item_id,
                    parcel_id=arg1,
                    send_tg=True,
                    mode="hybrid",
                )
                if not res.get("ok"):
                    await context.bot.send_message(chat_id=chat_id, text=f"❌ Preview failed: {res.get('error')}")
                return

            if action in ("approve3d", "reapprove3d", "approveag"):
                is_instant = (action == "approveag")
                is_resub = (action == "reapprove3d")
                toast = (
                    "⚡ Placing 3D model live right now..."
                    if is_instant
                    else ("🔁 Resubmitting fresh approval request..." if is_resub else "⏳ Checking & submitting 3D model...")
                )
                await query.answer(text=toast)
                from spray_models3d import (
                    approve_and_place_draft,
                    build_submitted_inline_rows,
                    human_inline_button_context,
                    load_draft,
                )

                draft = load_draft(arg1)
                if not draft:
                    await context.bot.send_message(chat_id=chat_id, text="❌ That preview expired. Generate a fresh preview.")
                    return
                title_lbl = str((draft.get("place_params") or {}).get("title") or "your 3D model")[:48]
                prog_txt = (
                    f"⚡ Placing '{title_lbl}' live via agent wallet (no signature needed)..."
                    if is_instant
                    else (f"🔁 Resubmitting '{title_lbl}' to SPRAY.LAND..." if is_resub else f"⏳ Submitting '{title_lbl}' to SPRAY.LAND...")
                )
                status_msg = await context.bot.send_message(
                    chat_id=chat_id,
                    text=prog_txt,
                    disable_web_page_preview=True,
                )

                def _do_approve_single() -> Dict[str, Any]:
                    with human_inline_button_context(_inline_gate_secret):
                        return approve_and_place_draft(
                            draft_id=arg1,
                            confirm_token=str(draft.get("confirm_token") or ""),
                            mode="agent" if is_instant else "hybrid",
                            allow_inline_refresh=True,
                            force_resubmit=is_resub,
                        )

                res = await _run_with_live_pill(context.bot, chat_id, prog_txt, _do_approve_single)
                if res.get("ok"):
                    pid = res["parcelId"]
                    req_conf = bool(res.get("requiresConfirmation"))
                    sub_markup = _to_ptb_markup(
                        build_submitted_inline_rows(arg1, pid, requires_confirmation=req_conf)
                    )
                    # Swap the stale Approve button on the preview photo itself so accidental double-taps can't happen!
                    if query.message:
                        try:
                            await query.message.edit_reply_markup(reply_markup=sub_markup)
                        except Exception:
                            pass
                    await _finalize_pill_card(context.bot, chat_id, status_msg, res["card"], sub_markup)
                else:
                    from spray_http import parcel_web_url
                    from spray_validate import format_user_error

                    info = format_user_error(res.get("error") or "Placement failed", item_name=title_lbl)
                    err_pid = str(draft.get("parcel_id") or "")
                    alt_row: List[Dict[str, str]] = [
                        {"text": "🔁 Retry", "callback_data": f"spl:{action}:{arg1}"},
                        {
                            "text": "✅ Try Sign as Me" if is_instant else "⚡ Try Instant",
                            "callback_data": f"spl:{'approve3d' if is_instant else 'approveag'}:{arg1}",
                        },
                    ]
                    row2: List[Dict[str, str]] = [{"text": "❌ Discard Preview", "callback_data": f"spl:reject3d:{arg1}"}]
                    if err_pid.startswith("GLAND-"):
                        row2.append({"text": "🔗 Open Land", "url": parcel_web_url(err_pid)})
                    await _finalize_pill_card(
                        context.bot,
                        chat_id,
                        status_msg,
                        (
                            f"⚠️ Could Not Place '{title_lbl}'\n"
                            f"• What happened: {info['summary']}\n"
                            f"\n💡 Options: {info['hint']}"
                        ),
                        _to_ptb_markup([alt_row, row2]),
                    )
                return

            if action == "chk3d":
                await query.answer(text="🔄 Checking SPRAY.LAND live...")
                from spray_models3d import build_submitted_inline_rows, check_draft_live_status

                st = await asyncio.to_thread(check_draft_live_status, arg1)
                if not st.get("ok"):
                    await context.bot.send_message(chat_id=chat_id, text=f"❌ {st.get('error', 'Preview not found.')}")
                    return
                pid = st["parcelId"]
                if st.get("state") == "live":
                    mk = _to_ptb_markup(build_submitted_inline_rows(arg1, pid, requires_confirmation=False))
                else:
                    mk = _to_ptb_markup(build_submitted_inline_rows(arg1, pid, requires_confirmation=True))
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=st["card"],
                    reply_markup=mk,
                    disable_web_page_preview=True,
                )
                return

            if action == "reject3d":
                await query.answer(text="🗑️ Discarded 3D preview.")
                from spray_models3d import reject_draft

                res = await asyncio.to_thread(reject_draft, arg1)
                await context.bot.send_message(chat_id=chat_id, text=res.get("card") or "🗑️ Draft discarded.")
                return

            # ---- Multi-Model Batch Visual Review Gate (Review Each / Approve All) ----
            if action == "btrv":
                from spray_batch import load_batch

                batch_obj = await asyncio.to_thread(load_batch, arg1)
                if not batch_obj:
                    await query.answer(text="Review batch expired.")
                    await context.bot.send_message(chat_id=chat_id, text="❌ That review batch expired.")
                    return
                idx_i = int(arg2) if arg2.isdigit() else 0
                await query.answer(text=f"🔍 Loading model #{idx_i + 1}...")
                await _send_batch_item_photo(context.bot, chat_id, batch_obj, idx_i)
                return

            if action in ("btok", "btno", "btsk"):
                from spray_batch import format_batch_hub_card, record_item_decision

                dec_map = {"btok": "approved", "btno": "rejected", "btsk": "skipped"}
                lbl_map = {"btok": "✅ Approved", "btno": "❌ Rejected", "btsk": "⏭️ Skipped"}
                idx_i = int(arg2) if arg2.isdigit() else 0
                dec = dec_map[action]
                await query.answer(text=f"{lbl_map[action]} #{idx_i + 1}")
                res = await asyncio.to_thread(record_item_decision, arg1, idx_i, dec)
                if not res.get("ok"):
                    await context.bot.send_message(chat_id=chat_id, text=f"❌ {res.get('error', 'Review batch expired.')}")
                    return
                if query.message:
                    try:
                        pill = _to_ptb_markup([[
                            {"text": f"{lbl_map[action]} · Change", "callback_data": f"spl:btrv:{arg1}:{idx_i}"},
                            {"text": "📋 Summary", "callback_data": f"spl:btsm:{arg1}"},
                        ]])
                        await query.message.edit_reply_markup(reply_markup=pill)
                    except Exception:
                        pass
                batch_obj = res["batch"]
                nxt = res.get("next_index")
                if nxt is not None:
                    await _send_batch_item_photo(context.bot, chat_id, batch_obj, int(nxt))
                else:
                    htxt, hrows = format_batch_hub_card(batch_obj)
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text="🎉 You've reviewed every model!\n\n" + htxt,
                        reply_markup=_to_ptb_markup(hrows),
                        disable_web_page_preview=True,
                    )
                return

            if action == "btal":
                from spray_batch import approve_remaining_items, format_batch_hub_card

                from_i = int(arg2) if arg2.isdigit() else 0
                res = await asyncio.to_thread(approve_remaining_items, arg1, from_i)
                if not res.get("ok"):
                    await query.answer(text="Batch expired.")
                    await context.bot.send_message(chat_id=chat_id, text=f"❌ {res.get('error', 'Review batch expired.')}")
                    return
                await query.answer(text=f"✅ Marked {res.get('marked', 0)} remaining approved!")
                htxt, hrows = format_batch_hub_card(res["batch"])
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=htxt,
                    reply_markup=_to_ptb_markup(hrows),
                    disable_web_page_preview=True,
                )
                return

            if action == "btsm":
                from spray_batch import format_batch_hub_card, load_batch

                batch_obj = await asyncio.to_thread(load_batch, arg1)
                if not batch_obj:
                    await query.answer(text="Batch expired.")
                    await context.bot.send_message(chat_id=chat_id, text="❌ That review batch expired.")
                    return
                await query.answer(text="📋 Opening review summary...")
                htxt, hrows = format_batch_hub_card(batch_obj)
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=htxt,
                    reply_markup=_to_ptb_markup(hrows),
                    disable_web_page_preview=True,
                )
                return

            if action == "btaa":
                from spray_batch import (
                    count_live_pending_signatures,
                    format_approve_all_confirm_card,
                    load_batch,
                )

                mcode = "a" if arg2 == "a" else "h"
                batch_obj = await asyncio.to_thread(load_batch, arg1)
                if not batch_obj:
                    await query.answer(text="Batch expired.")
                    await context.bot.send_message(chat_id=chat_id, text="❌ That review batch expired.")
                    return
                await query.answer(text="Checking approval queue...")
                live_p = await asyncio.to_thread(count_live_pending_signatures) if mcode != "a" else 0
                ctxt, crows = format_approve_all_confirm_card(batch_obj, mcode, live_pending_count=live_p)
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=ctxt,
                    reply_markup=_to_ptb_markup(crows),
                    disable_web_page_preview=True,
                )
                return

            if action == "btfl":
                from spray_batch import first_failed_index, format_batch_hub_card, load_batch

                batch_obj = await asyncio.to_thread(load_batch, arg1)
                if not batch_obj:
                    await query.answer(text="Batch expired.")
                    await context.bot.send_message(chat_id=chat_id, text="⚠️ That review batch expired. Ask me to re-stage a fresh preview.")
                    return
                fidx = first_failed_index(batch_obj)
                if fidx is None:
                    await query.answer(text="No failed models left!")
                    htxt, hrows = format_batch_hub_card(batch_obj)
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=htxt,
                        reply_markup=_to_ptb_markup(hrows),
                        disable_web_page_preview=True,
                    )
                    return
                await query.answer(text=f"Opening failed model #{fidx + 1}...")
                await _send_batch_item_photo(context.bot, chat_id, batch_obj, fidx)
                return

            if action == "btinfo":
                from spray_batch import format_live_toast_text, load_batch

                batch_obj = await asyncio.to_thread(load_batch, arg1)
                if not batch_obj:
                    await query.answer(text="Batch expired.")
                    return
                await query.answer(text=format_live_toast_text(batch_obj), show_alert=False)
                meta = _active_batch_meta.get(arg1)
                if meta:
                    pill_txt = str((batch_obj.get("live_state") or {}).get("pill_text") or meta.get("pill_text") or "")
                    if pill_txt:
                        await _push_status_pill(context.bot, chat_id, int(meta["draft_id"]), pill_txt)
                return

            if action in ("btgo", "btsf"):
                from spray_batch import batch_counts, format_live_toast_text, load_batch, skip_failed_items

                mcode = "a" if arg2 == "a" else "h"
                approve_all_flag = (action == "btgo" and arg3 == "all")
                existing_task = _active_batch_tasks.get(arg1)
                if existing_task and not existing_task.done():
                    cur_b = await asyncio.to_thread(load_batch, arg1)
                    toast_live = format_live_toast_text(cur_b) if cur_b else "⏳ Already publishing this batch!"
                    await query.answer(text=toast_live, show_alert=False)
                    meta = _active_batch_meta.get(arg1)
                    if meta:
                        await _push_status_pill(
                            context.bot,
                            chat_id,
                            int(meta["draft_id"]),
                            str(meta.get("pill_text") or toast_live),
                        )
                    return
                if action == "btsf":
                    sk = await asyncio.to_thread(skip_failed_items, arg1)
                    if not sk.get("ok"):
                        await query.answer(text="Batch expired.")
                        await context.bot.send_message(chat_id=chat_id, text="⚠️ That review batch expired. Ask me to stage a fresh preview.")
                        return
                    batch_obj = sk["batch"]
                    toast_msg = f"⏭️ Skipped {sk.get('skipped', 0)} failed — resuming {sk.get('remaining', 0)} remaining..."
                else:
                    batch_obj = await asyncio.to_thread(load_batch, arg1)
                    if batch_obj:
                        bc = batch_counts(batch_obj)
                        done_prev = bc["placed"] + bc["submitted"]
                        toast_msg = (
                            f"🔄 Resuming after {done_prev} placed..."
                            if done_prev > 0
                            else "🚀 Starting paced publish to SPRAY.LAND..."
                        )
                    else:
                        toast_msg = "🚀 Starting paced publish to SPRAY.LAND..."
                if not batch_obj:
                    await query.answer(text="Batch expired.")
                    await context.bot.send_message(chat_id=chat_id, text="⚠️ That review batch expired. Ask me to stage a fresh preview.")
                    return
                await query.answer(text=toast_msg)
                bc_now = batch_counts(batch_obj)
                await _launch_batch_publish(
                    context.bot,
                    chat_id,
                    arg1,
                    mcode,
                    approve_all_flag,
                    resumed=(bc_now["placed"] + bc_now["submitted"] > 0),
                )
                return

            if action == "btst":
                from spray_batch import request_stop_batch

                await asyncio.to_thread(request_stop_batch, arg1)
                await query.answer(text="🛑 Stopping cleanly after current model (progress saved)...")
                meta = _active_batch_meta.get(arg1)
                if meta:
                    meta["pill_text"] = "🛑 Stopping after current model — progress saved for instant resume..."
                    await _push_status_pill(context.bot, chat_id, int(meta["draft_id"]), meta["pill_text"])
                return

            if action == "btrj":
                from spray_batch import format_batch_hub_card, reject_all_batch

                res = await asyncio.to_thread(reject_all_batch, arg1)
                if not res.get("ok"):
                    await query.answer(text="Batch expired.")
                    return
                await query.answer(text="🗑️ Batch discarded.")
                htxt, hrows = format_batch_hub_card(res["batch"])
                if query.message:
                    try:
                        await query.message.edit_text(
                            text=htxt,
                            reply_markup=_to_ptb_markup(hrows),
                            disable_web_page_preview=True,
                        )
                        return
                    except Exception:
                        pass
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=htxt,
                    reply_markup=_to_ptb_markup(hrows),
                    disable_web_page_preview=True,
                )
                return

            if action == "tprompt":
                await query.answer(text="🎯 Pick or type a city / neighborhood...")
                qrows: List[List[Dict[str, str]]] = []
                for i in range(0, len(_QUICK_TARGET_AREAS), 2):
                    chunk = _QUICK_TARGET_AREAS[i : i + 2]
                    qrows.append([
                        {"text": f"🎯 {lbl}", "callback_data": f"spl:tquick:{i + j}"}
                        for j, (lbl, _area) in enumerate(chunk)
                    ])
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=(
                        "🎯 Target Any City or Neighborhood (Max High-Traffic Land)\n"
                        "Tap a popular area below, or tell me any city or neighborhood to target "
                        "(for example: Mission District, San Francisco or Downtown Austin)."
                    ),
                    reply_markup=_to_ptb_markup(qrows),
                    disable_web_page_preview=True,
                )
                return

            if action == "tquick":
                idx = int(arg1) if arg1.isdigit() else 0
                if idx < 0 or idx >= len(_QUICK_TARGET_AREAS):
                    idx = 0
                _lbl, area = _QUICK_TARGET_AREAS[idx]
                await query.answer(text=f"🎯 Scanning high-traffic spots in {area[:24]}...")
                from spray_target import build_campaign_inline_rows, format_campaign_card, plan_target_campaign

                res = await asyncio.to_thread(plan_target_campaign, area)
                if res.get("ok"):
                    camp = res["campaign"]
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=format_campaign_card(camp),
                        reply_markup=_to_ptb_markup(build_campaign_inline_rows(camp)),
                        disable_web_page_preview=True,
                    )
                else:
                    await context.bot.send_message(chat_id=chat_id, text=f"❌ Target scout failed: {res.get('error')}")
                return

            if action in ("tauto", "tone", "tagent"):
                max_c = 1 if action == "tone" else 20
                use_mode = "agent" if action == "tagent" else None
                toast = (
                    "✅ Claiming #1 top-traffic spot..."
                    if action == "tone"
                    else ("🤖 Claiming via agent slots..." if action == "tagent" else "🚀 Claiming max high-traffic land here...")
                )
                await query.answer(text=toast)
                from spray_target import build_claim_result_inline_rows, run_campaign_claims

                res = await asyncio.to_thread(
                    run_campaign_claims,
                    arg1,
                    max_claims=max_c,
                    mode=use_mode,
                    auto_resume=(action != "tone"),
                )
                if res.get("ok"):
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res["card"],
                        reply_markup=_to_ptb_markup(build_claim_result_inline_rows(res)),
                        disable_web_page_preview=True,
                    )
                else:
                    await context.bot.send_message(chat_id=chat_id, text=f"❌ Target claim failed: {res.get('error')}")
                return

            if action == "tpage":
                await query.answer(text="⏭️ Loading next ranked hotspots...")
                off = int(arg2) if arg2.isdigit() else 0
                from spray_target import build_campaign_inline_rows, format_campaign_card, load_campaign

                camp = load_campaign(arg1)
                if not camp:
                    await context.bot.send_message(chat_id=chat_id, text="❌ That search expired — tap Target City / Area to start a fresh scan.")
                    return
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=format_campaign_card(camp, offset=off),
                    reply_markup=_to_ptb_markup(build_campaign_inline_rows(camp, offset=off)),
                    disable_web_page_preview=True,
                )
                return

            if action == "tstop":
                await query.answer(text="🛑 Stopping target campaign...")
                from spray_target import stop_campaign

                res = await asyncio.to_thread(stop_campaign, arg1)
                await context.bot.send_message(chat_id=chat_id, text=res.get("card") or "🛑 Target stopped.")
                return

            if action == "alerts":
                if arg1 == "timers":
                    await query.answer(text="⏳ Checking 72h awakening timers...")
                    from spray_alerts import format_timers_card_and_rows

                    res = await asyncio.to_thread(format_timers_card_and_rows)
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res["card"],
                        reply_markup=_to_ptb_markup(res["inline_rows"]),
                        disable_web_page_preview=True,
                    )
                    return

                await query.answer(text="🔔 Checking SPRAY.LAND proposals & alerts...")
                from spray_alerts import build_alerts_inline_rows, fetch_action_needed, format_alerts_card

                data_a = await asyncio.to_thread(fetch_action_needed)
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=format_alerts_card(data_a),
                    reply_markup=_to_ptb_markup(build_alerts_inline_rows(data_a)),
                    disable_web_page_preview=True,
                )
                return

            if action == "pinsp":
                await query.answer(text="🔍 Loading proposal details...")
                from spray_alerts import inspect_proposal_detail

                res = await asyncio.to_thread(inspect_proposal_detail, arg1)
                if res.get("ok"):
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res["card"],
                        reply_markup=_to_ptb_markup(res["inline_rows"]),
                        disable_web_page_preview=True,
                    )
                else:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=f"❌ Couldn't load that proposal right now: {res.get('error', 'Please try again.')}",
                        disable_web_page_preview=True,
                    )
                return

            # ------------------------------------------------------------------
            # Guided Multi-Land / Multi-Model Project Planner (spl:pj*)
            # ------------------------------------------------------------------
            if action.startswith("pj"):
                import spray_project as sp

                async def _show_card(txt: str, rows: List[List[Dict[str, str]]], *, prefer_edit: bool = True) -> None:
                    mk = _to_ptb_markup(rows) if rows else None
                    if prefer_edit and query.message:
                        try:
                            await query.message.edit_text(text=txt, reply_markup=mk, disable_web_page_preview=True)
                            return
                        except Exception:
                            pass
                    await context.bot.send_message(chat_id=chat_id, text=txt, reply_markup=mk, disable_web_page_preview=True)

                if action == "pjhub":
                    await query.answer(text="💎 Opening project hub...")
                    txt, rows = await asyncio.to_thread(sp.build_project_hub_card, arg1)
                    await _show_card(txt, rows)
                    return

                if action == "pjsync":
                    await query.answer(text="🔄 Syncing live land status...")
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj:
                        await asyncio.to_thread(sp.sync_project_with_live_lands, proj)
                    txt, rows = await asyncio.to_thread(sp.build_project_hub_card, arg1)
                    await _show_card(txt, rows)
                    return

                if action == "pjg":
                    gi = int(arg2) if arg2.isdigit() else 0
                    await query.answer(text="📦 Opening item group...")
                    txt, rows = await asyncio.to_thread(sp.build_group_card, arg1, gi)
                    await _show_card(txt, rows)
                    return

                if action == "pja":
                    src = arg2 if arg2 in ("gen", "lib", "own") else "gen"
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj:
                        for gg in proj.get("groups") or []:
                            gg["source_mode"] = src
                        await asyncio.to_thread(sp.save_project, proj)
                    lbl_map = {"gen": "Custom 3D", "lib": "Model Libraries", "own": "My Placed Models"}
                    await query.answer(text=f"Set all groups to {lbl_map.get(src, src)}!")
                    txt, rows = await asyncio.to_thread(sp.build_project_hub_card, arg1)
                    await _show_card(txt, rows)
                    return

                if action == "pjsrc":
                    gi = int(arg2) if arg2.isdigit() else 0
                    src = arg3 if arg3 in ("gen", "lib", "own") else "gen"
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj and 0 <= gi < len(proj.get("groups") or []):
                        proj["groups"][gi]["source_mode"] = src
                        await asyncio.to_thread(sp.save_project, proj)
                    await query.answer(text="Updated model source!")
                    if src == "lib":
                        txt, rows = await asyncio.to_thread(sp.build_library_picker_card, arg1, gi, page=0)
                    elif src == "own":
                        txt, rows = await asyncio.to_thread(sp.build_placed_picker_card, arg1, gi, page=0)
                    else:
                        txt, rows = await asyncio.to_thread(sp.build_group_card, arg1, gi)
                    await _show_card(txt, rows)
                    return

                if action == "pjvar":
                    gi = int(arg2) if arg2.isdigit() else 0
                    var = arg3 if arg3 in ("one", "two", "unique") else "unique"
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj and 0 <= gi < len(proj.get("groups") or []):
                        g_obj = proj["groups"][gi]
                        g_obj["variety_mode"] = var
                        picks = list(g_obj.get("selected_models") or [])
                        if var == "one" and len(picks) > 1:
                            g_obj["selected_models"] = picks[:1]
                        elif var == "two" and len(picks) > 2:
                            g_obj["selected_models"] = picks[:2]
                        await asyncio.to_thread(sp.save_project, proj)
                    await query.answer(text="Updated model variety!")
                    txt, rows = await asyncio.to_thread(sp.build_group_card, arg1, gi)
                    await _show_card(txt, rows)
                    return

                if action == "pjclr":
                    gi = int(arg2) if arg2.isdigit() else 0
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj and 0 <= gi < len(proj.get("groups") or []):
                        proj["groups"][gi]["selected_models"] = []
                        await asyncio.to_thread(sp.save_project, proj)
                    await query.answer(text="Cleared selected models.")
                    txt, rows = await asyncio.to_thread(sp.build_group_card, arg1, gi)
                    await _show_card(txt, rows)
                    return

                if action == "pjlib":
                    gi = int(arg2) if arg2.isdigit() else 0
                    pg = int(arg3) if arg3.isdigit() else 0
                    await query.answer(text="📚 Searching model libraries...")
                    txt, rows = await asyncio.to_thread(sp.build_library_picker_card, arg1, gi, page=pg)
                    await _show_card(txt, rows)
                    return

                if action == "pjlpk":
                    gi = int(arg2) if arg2.isdigit() else 0
                    ii = int(arg3) if arg3.isdigit() else 0
                    _ok, msg_t = await asyncio.to_thread(sp.toggle_library_pick, arg1, gi, ii)
                    await query.answer(text=msg_t[:60])
                    txt, rows = await asyncio.to_thread(sp.build_library_picker_card, arg1, gi, page=ii // 5)
                    await _show_card(txt, rows)
                    return

                if action == "pjlpv":
                    gi = int(arg2) if arg2.isdigit() else 0
                    ii = int(arg3) if arg3.isdigit() else 0
                    await query.answer(text="🖼️ Rendering 3-angle 3D preview...")
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj and 0 <= gi < len(proj.get("groups") or []):
                        g_obj = proj["groups"][gi]
                        res_list = g_obj.get("cached_lib_results") or []
                        if 0 <= ii < len(res_list):
                            item = res_list[ii]
                            first_claimed = next((s for s in g_obj["lands"] if s.get("claimed") and s.get("parcelId")), None)
                            target_pid = first_claimed["parcelId"] if first_claimed else "GLAND-DEMO0001"
                            from spray_models3d import stage_catalog_preview

                            pr = await asyncio.to_thread(
                                stage_catalog_preview,
                                catalog_item_id=item["catalogItemId"],
                                parcel_id=target_pid,
                                title=item["title"],
                                send_tg=True,
                                mode="hybrid",
                            )
                            if not pr.get("ok"):
                                await context.bot.send_message(
                                    chat_id=chat_id,
                                    text=f"❌ Couldn't preview that model right now: {pr.get('error', 'Try another model.')}",
                                )
                    return

                if action == "pjsq":
                    gi = int(arg2) if arg2.isdigit() else 0
                    await asyncio.to_thread(sp.set_pending_search, str(chat_id), arg1, gi)
                    await query.answer(text="🔍 Send your search keyword!")
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text="🔍 Type any word to search SPRAY.LAND's 3D libraries (for example: redwood, pine tree, oak, glowing crystal) — or type cancel.",
                        reply_markup=_to_ptb_markup([[{"text": "↩️ Cancel Search", "callback_data": f"spl:pjg:{arg1}:{gi}"}]]),
                    )
                    return

                if action in ("pjown", "pjownr"):
                    gi = int(arg2) if arg2.isdigit() else 0
                    pg = int(arg3) if (action == "pjown" and arg3.isdigit()) else 0
                    await query.answer(text="♻️ Loading your placed 3D models...")
                    txt, rows = await asyncio.to_thread(
                        sp.build_placed_picker_card,
                        arg1,
                        gi,
                        page=pg,
                        force_refresh=(action == "pjownr"),
                    )
                    await _show_card(txt, rows)
                    return

                if action == "pjopk":
                    gi = int(arg2) if arg2.isdigit() else 0
                    ii = int(arg3) if arg3.isdigit() else 0
                    _ok, msg_t = await asyncio.to_thread(sp.toggle_placed_pick, arg1, gi, ii)
                    await query.answer(text=msg_t[:60])
                    txt, rows = await asyncio.to_thread(sp.build_placed_picker_card, arg1, gi, page=ii // 5)
                    await _show_card(txt, rows)
                    return

                if action == "pjobl":
                    gi = int(arg2) if arg2.isdigit() else 0
                    await query.answer(text="🏛️ Crafting Golden Obelisk preview...")
                    st_msg = await context.bot.send_message(
                        chat_id=chat_id,
                        text="🏛️ Crafting your Golden Obelisk with stacked mirror-reflective SPRAY LAND AR letters on all 4 sides...",
                    )
                    res = await asyncio.to_thread(sp.preview_project_obelisk, arg1, gi, send_tg=True)
                    if res.get("ok"):
                        await st_msg.edit_text(
                            text="✅ Your Golden Obelisk 3-angle preview is ready above — tap Approve & Place 3D to submit it (then confirm on your other device)!",
                        )
                    else:
                        await st_msg.edit_text(
                            text=f"❌ Couldn't craft the Golden Obelisk right now: {res.get('error', 'Please try again.')}",
                        )
                    return

                if action == "pjgen":
                    gi = int(arg2) if arg2.isdigit() else 0
                    await query.answer(text="🎨 Sketching rough custom 3D concept...")
                    proj = await asyncio.to_thread(sp.load_project, arg1)
                    if proj and 0 <= gi < len(proj.get("groups") or []):
                        g_obj = proj["groups"][gi]
                        slot = next(
                            (s for s in g_obj["lands"] if s.get("claimed") and int(s.get("sculptureCount") or 0) == 0),
                            next((s for s in g_obj["lands"] if s.get("claimed")), None),
                        )
                        if not slot:
                            await context.bot.send_message(chat_id=chat_id, text="❌ Claim a land in this group first before generating its model.")
                            return
                        st_msg = await context.bot.send_message(
                            chat_id=chat_id,
                            text=f"🎨 Sketching a rough custom concept preview for {slot['name']} ({int(round(slot.get('targetHeightFt') or 0))}ft)...",
                        )
                        from spray_director import create_concept_preview

                        cr = await asyncio.to_thread(
                            create_concept_preview,
                            parcel_id=slot["parcelId"],
                            idea=f"{slot['name']} — {g_obj.get('custom_prompt') or g_obj['label']}",
                            theme=str(g_obj.get("custom_theme") or ""),
                            user_title=slot["name"],
                            user_description=slot["description"],
                            send_tg=True,
                            mode="hybrid",
                        )
                        if cr.get("ok"):
                            await st_msg.edit_text(
                                text=f"✅ Rough concept preview ready above for {slot['name']}! Once placed, you can also reuse it on the other lands via My Placed Models.",
                            )
                        else:
                            await st_msg.edit_text(
                                text=f"❌ Couldn't sketch that concept right now: {cr.get('error', 'Please try again.')}",
                            )
                    return

                if action == "pjgo":
                    gi = int(arg2) if arg2.isdigit() else 0
                    only_empty = (arg3 != "all")
                    await query.answer(text="🚀 Submitting picked models with safe pacing...")
                    st_msg = await context.bot.send_message(
                        chat_id=chat_id,
                        text="🚀 Submitting your picked models one by one (spaced safely so nothing gets rate-limited)...",
                    )
                    res = await asyncio.to_thread(sp.submit_group_models, arg1, gi, only_empty=only_empty)
                    await st_msg.edit_text(
                        text=res.get("card") or "❌ Could not submit models right now.",
                        reply_markup=_to_ptb_markup([
                            [
                                {"text": "✍️ Open SPRAY.LAND", "url": "https://spray.land"},
                                {"text": "⬅️ Project Hub", "callback_data": f"spl:pjhub:{arg1}"},
                            ]
                        ]),
                        disable_web_page_preview=True,
                    )
                    return

                if action == "pjrpk":
                    gi = int(arg2) if arg2.isdigit() else 0
                    await query.answer(text="🔄 Review replacement before confirming...")
                    txt, rows = await asyncio.to_thread(sp.build_replace_confirm_card, arg1, gi)
                    await _show_card(txt, rows)
                    return

                if action == "pjrep":
                    gi = int(arg2) if arg2.isdigit() else 0
                    await query.answer(text="🔄 Swapping out existing models...")
                    st_msg = await context.bot.send_message(
                        chat_id=chat_id,
                        text="🔄 Replacing existing 3D models one by one with safe spacing (~12s per land)...",
                    )
                    res = await asyncio.to_thread(sp.replace_group_models, arg1, gi)
                    await st_msg.edit_text(
                        text=res.get("card") or "❌ Could not replace models right now.",
                        reply_markup=_to_ptb_markup([
                            [
                                {"text": "✍️ Confirm on SPRAY.LAND", "url": "https://spray.land"},
                                {"text": "⬅️ Project Hub", "callback_data": f"spl:pjhub:{arg1}"},
                            ]
                        ]),
                        disable_web_page_preview=True,
                    )
                    return

                if action == "pjls":
                    gi = int(arg2) if arg2.isdigit() else 0
                    pg = int(arg3) if arg3.isdigit() else 0
                    await query.answer(text="📍 Opening land list...")
                    txt, rows = await asyncio.to_thread(sp.build_group_lands_card, arg1, gi, page=pg)
                    await _show_card(txt, rows)
                    return

                if action == "pjmap":
                    await query.answer(text="🗺️ Opening live land links...")
                    txt, rows = await asyncio.to_thread(sp.build_project_links_card, arg1)
                    await _show_card(txt, rows)
                    return

                if action == "pjmeta":
                    await query.answer(text="🏷️ Updating land names & descriptions...")
                    res = await asyncio.to_thread(sp.fix_project_land_metadata, arg1)
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res.get("card") or "✅ Done.",
                        reply_markup=_to_ptb_markup([
                            [
                                {"text": "✍️ Open SPRAY.LAND", "url": "https://spray.land"},
                                {"text": "⬅️ Project Hub", "callback_data": f"spl:pjhub:{arg1}"},
                            ]
                        ]),
                        disable_web_page_preview=True,
                    )
                    return

                if action == "pjvol":
                    await query.answer(text="📏 Maximizing land sizes...")
                    res = await asyncio.to_thread(sp.maximize_project_land_volumes, arg1)
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=res.get("card") or "✅ Done.",
                        reply_markup=_to_ptb_markup([
                            [
                                {"text": "✍️ Open SPRAY.LAND", "url": "https://spray.land"},
                                {"text": "⬅️ Project Hub", "callback_data": f"spl:pjhub:{arg1}"},
                            ]
                        ]),
                        disable_web_page_preview=True,
                    )
                    return

                if action == "pjclm":
                    await query.answer(text="➕ Claiming remaining open lands...")
                    st_msg = await context.bot.send_message(
                        chat_id=chat_id,
                        text="➕ Claiming remaining open diamond lands with single-word names, descriptions, and max size...",
                    )
                    res = await asyncio.to_thread(sp.claim_remaining_project_lands, arg1)
                    await st_msg.edit_text(
                        text=res.get("card") or "✅ Done.",
                        reply_markup=_to_ptb_markup([
                            [{"text": "⬅️ Back to Project Hub", "callback_data": f"spl:pjhub:{arg1}"}]
                        ]),
                        disable_web_page_preview=True,
                    )
                    return

            await query.answer(text="Unknown button action.")
        except Exception as exc:
            logger.error("[sprayland-inline] callback '%s' error: %s", data, exc, exc_info=True)
            try:
                from spray_validate import format_user_error

                info = format_user_error(exc, context="that button action")
                err_txt = (
                    "⚠️ Could Not Finish That Action\n"
                    f"• What happened: {info['summary']}\n"
                    f"\n💡 Options: {info['hint']}"
                )
            except Exception:
                err_txt = "⚠️ Could not finish that action right now.\n\n💡 Options: Try tapping the button again or refresh your alerts below."
            rec_rows = [
                [
                    {"text": "🔄 Refresh Alerts", "callback_data": "spl:alerts:all"},
                    {"text": "🔗 Open SPRAY.LAND", "url": "https://spray.land"},
                ]
            ]
            await context.bot.send_message(
                chat_id=chat_id,
                text=err_txt,
                reply_markup=_to_ptb_markup(rec_rows),
                disable_web_page_preview=True,
            )

    async def _on_glp_code(update: Any, context: Any) -> None:
        """Instantly activate pasted GLP-XXXX-XXXX-XXXX-XXXX pairing codes on @your_sprayland_bot."""
        msg = update.effective_message
        if not msg or not msg.text:
            return
        bot_username = str(getattr(context.bot, "username", "") or "").lower()
        if not _matches_configured_bot(bot_username):
            return
        m = _GLP_RE.match(msg.text)
        if not m:
            return
        _ensure_bin_on_path()
        from spray_notify import load_profile_env

        allowed = {x.strip() for x in (load_profile_env().get("TELEGRAM_ALLOWED_USERS") or "").split(",") if x.strip()}
        uid = str(getattr(update.effective_user, "id", ""))
        cid = str(getattr(msg, "chat_id", ""))
        if allowed and uid not in allowed and cid not in allowed:
            return

        code = m.group(1).upper()
        from spray_http import connect_owner_pairing

        res = await asyncio.to_thread(connect_owner_pairing, code)
        if res.get("ok"):
            uname = f" (@{res['username']})" if res.get("username") else ""
            markup = _to_ptb_markup([[{"text": "🗺️ Scout Wide-Open SF Plazas Now", "callback_data": "spl:next:0"}]])
            await msg.reply_text(
                f"✅ Connected to your SPRAY.LAND account{uname} ({res['maskedCode']})!\n"
                "All land claims, 3D placements, and Activities will now post under your user account.",
                reply_markup=markup,
                disable_web_page_preview=True,
            )
        else:
            await msg.reply_text(
                f"❌ Couldn't connect pairing code: {res.get('error', 'Code may be expired or already used.')}\n"
                "Generate a fresh code on https://spray.land -> 🔗 Pairing -> AI Agent (MCP).",
                disable_web_page_preview=True,
            )

    async def _on_target_cmd(update: Any, context: Any) -> None:
        """Handle `/target <city or part of city>` or `🎯 Target City / Area` instantly on @your_sprayland_bot."""
        msg = update.effective_message
        if not msg or not msg.text:
            return
        bot_username = str(getattr(context.bot, "username", "") or "").lower()
        if not _matches_configured_bot(bot_username):
            return
        _ensure_bin_on_path()
        from spray_notify import load_profile_env

        allowed = {x.strip() for x in (load_profile_env().get("TELEGRAM_ALLOWED_USERS") or "").split(",") if x.strip()}
        uid = str(getattr(update.effective_user, "id", ""))
        cid = str(getattr(msg, "chat_id", ""))
        if allowed and uid not in allowed and cid not in allowed:
            return

        txt = msg.text.strip()
        if txt == "🎯 Target City / Area":
            area = ""
        else:
            m = _TARGET_CMD_RE.match(txt)
            if not m:
                return
            area = (m.group(1) or "").strip()

        if not area:
            qrows: List[List[Dict[str, str]]] = []
            for i in range(0, len(_QUICK_TARGET_AREAS), 2):
                chunk = _QUICK_TARGET_AREAS[i : i + 2]
                qrows.append([
                    {"text": f"🎯 {lbl}", "callback_data": f"spl:tquick:{i + j}"}
                    for j, (lbl, _a) in enumerate(chunk)
                ])
            await msg.reply_text(
                "🎯 Target Any City or Neighborhood (Max High-Traffic Land)\n"
                "Tap a popular area below, or tell me any city or neighborhood to target "
                "(for example: Mission District, San Francisco or Downtown Oakland).",
                reply_markup=_to_ptb_markup(qrows),
                disable_web_page_preview=True,
            )
            return

        status_msg = await msg.reply_text(f"🎯 Scanning highest-traffic, easy-access open spots in {area}...")
        from spray_target import build_campaign_inline_rows, format_campaign_card, plan_target_campaign

        res = await asyncio.to_thread(plan_target_campaign, area)
        if res.get("ok"):
            camp = res["campaign"]
            await context.bot.send_message(
                chat_id=msg.chat_id,
                text=format_campaign_card(camp),
                reply_markup=_to_ptb_markup(build_campaign_inline_rows(camp)),
                disable_web_page_preview=True,
            )
        else:
            await status_msg.edit_text(f"❌ Couldn't target '{area}': {res.get('error', 'Unknown error')}")

    async def _on_alerts_trigger(update: Any, context: Any) -> None:
        """Handle `🔔 Alerts & Proposals`, `📋 Pending Proposals`, `/alerts`, `/proposals` instantly."""
        msg = update.effective_message
        if not msg or not msg.text:
            return
        bot_username = str(getattr(context.bot, "username", "") or "").lower()
        if not _matches_configured_bot(bot_username):
            return
        _ensure_bin_on_path()
        from spray_notify import load_profile_env

        allowed = {x.strip() for x in (load_profile_env().get("TELEGRAM_ALLOWED_USERS") or "").split(",") if x.strip()}
        uid = str(getattr(update.effective_user, "id", ""))
        cid = str(getattr(msg, "chat_id", ""))
        if allowed and uid not in allowed and cid not in allowed:
            return

        from spray_alerts import build_alerts_inline_rows, fetch_action_needed, format_alerts_card

        data_a = await asyncio.to_thread(fetch_action_needed)
        await msg.reply_text(
            format_alerts_card(data_a),
            reply_markup=_to_ptb_markup(build_alerts_inline_rows(data_a)),
            disable_web_page_preview=True,
        )

    async def _on_pending_concept_edit(update: Any, context: Any) -> None:
        """Intercept plain-text reply ONLY when a Title/Description edit was armed via button."""
        msg = update.effective_message
        if not msg or not msg.text:
            return
        bot_username = str(getattr(context.bot, "username", "") or "").lower()
        if not _matches_configured_bot(bot_username):
            return
        _ensure_bin_on_path()
        cid = str(getattr(msg, "chat_id", ""))
        from spray_director import (
            clear_pending_edit,
            get_pending_edit,
            parse_both_edit_text,
            update_concept_metadata,
        )

        pending = await asyncio.to_thread(get_pending_edit, cid)
        if not pending:
            # Also check if a custom 3D library search keyword reply was armed from Project Planner
            from spray_project import build_library_picker_card, clear_pending_search, get_pending_search

            psearch = await asyncio.to_thread(get_pending_search, cid)
            if not psearch:
                return
            from spray_notify import load_profile_env

            allowed_s = {x.strip() for x in (load_profile_env().get("TELEGRAM_ALLOWED_USERS") or "").split(",") if x.strip()}
            uid_s = str(getattr(update.effective_user, "id", ""))
            if allowed_s and uid_s not in allowed_s and cid not in allowed_s:
                return
            kw = msg.text.strip()
            await asyncio.to_thread(clear_pending_search, cid)
            if kw.lower() in ("cancel", "stop", "nevermind"):
                await msg.reply_text("↩️ Search cancelled.")
                raise ApplicationHandlerStop
            txt, rows = await asyncio.to_thread(
                build_library_picker_card,
                str(psearch["project_id"]),
                int(psearch["group_idx"]),
                page=0,
                query=kw,
                force_search=True,
            )
            await msg.reply_text(txt, reply_markup=_to_ptb_markup(rows), disable_web_page_preview=True)
            raise ApplicationHandlerStop

        from spray_notify import load_profile_env

        allowed = {x.strip() for x in (load_profile_env().get("TELEGRAM_ALLOWED_USERS") or "").split(",") if x.strip()}
        uid = str(getattr(update.effective_user, "id", ""))
        if allowed and uid not in allowed and cid not in allowed:
            return

        raw_text = msg.text.strip()
        if raw_text.lower() in ("cancel", "cancel edit", "stop", "nevermind"):
            await asyncio.to_thread(clear_pending_edit, cid)
            await msg.reply_text("↩️ Edit cancelled — your rough studio concept is unchanged.")
            raise ApplicationHandlerStop

        concept_id = str(pending.get("concept_id") or "")
        field = str(pending.get("field") or "both")
        new_title: Optional[str] = None
        new_desc: Optional[str] = None
        if field == "title":
            new_title = raw_text
        elif field == "description":
            new_desc = raw_text
        else:
            new_title, new_desc = parse_both_edit_text(raw_text)

        await asyncio.to_thread(clear_pending_edit, cid)
        res = await asyncio.to_thread(
            update_concept_metadata,
            concept_id,
            new_title=new_title,
            new_description=new_desc,
            send_tg=True,
        )
        if res.get("ok"):
            notes = res.get("notes") or []
            note_suffix = ("\nℹ️ " + "; ".join(notes)) if notes else ""
            await msg.reply_text(
                f"✅ Updated and refreshed your Rough Concept Preview above!{note_suffix}",
                disable_web_page_preview=True,
            )
        else:
            await msg.reply_text(
                f"❌ Couldn't update your preview right now: {res.get('error', 'Please try again.')}",
                disable_web_page_preview=True,
            )
        raise ApplicationHandlerStop

    async def _boot_resume_batches() -> None:
        """On bot startup, seamlessly auto-resume interrupted batches or offer 1-tap Resume cards."""
        global _BOOT_RESUME_STARTED
        try:
            bot_username = ""
            for _wait_i in range(16):
                await asyncio.sleep(3.0 if _wait_i == 0 else 2.5)
                # Ignore abandoned apps rebuilt during transient connect retries
                if getattr(adapter, "_app", app) is not app:
                    return
                bot_username = str(getattr(app.bot, "username", "") or "").lower()
                if bot_username:
                    break
                try:
                    me = await app.bot.get_me()
                    bot_username = str(getattr(me, "username", "") or "").lower()
                    if bot_username:
                        break
                except Exception:
                    continue
            if not bot_username or not _matches_configured_bot(bot_username):
                return
            if _BOOT_RESUME_STARTED:
                return
            _BOOT_RESUME_STARTED = True

            _ensure_bin_on_path()
            from spray_batch import format_batch_resume_card, list_resumable_batches, save_batch
            from spray_notify import load_profile_env

            resumable = await asyncio.to_thread(list_resumable_batches)
            if not resumable:
                return
            env = await asyncio.to_thread(load_profile_env)
            fallback_cid = str(env.get("TELEGRAM_HOME_CHANNEL") or "").strip()
            if not fallback_cid:
                allowed_list = [x.strip() for x in (env.get("TELEGRAM_ALLOWED_USERS") or "").split(",") if x.strip()]
                fallback_cid = allowed_list[0] if allowed_list else ""

            for entry in resumable:
                cid_raw = str(entry.get("chat_id") or fallback_cid).strip()
                if not cid_raw:
                    continue
                try:
                    cid_int = int(cid_raw)
                except ValueError:
                    continue
                bid = str(entry["batch_id"])
                if entry.get("was_interrupted"):
                    mcode = "a" if entry.get("publish_mode") == "agent" else "h"
                    logger.info(
                        "[sprayland-inline] Auto-resuming batch %s at #%d of %d (%s) in mode=%s.",
                        bid,
                        int(entry.get("next_num") or 1),
                        int(entry.get("total") or 1),
                        entry.get("next_title") or "",
                        mcode,
                    )
                    await _launch_batch_publish(
                        app.bot,
                        cid_int,
                        bid,
                        mcode,
                        approve_all_flag=False,
                        resumed=True,
                    )
                elif not entry.get("resume_notified_at"):
                    b_obj = entry["batch"]
                    rtxt, rrows = format_batch_resume_card(b_obj)
                    await app.bot.send_message(
                        chat_id=cid_int,
                        text=rtxt,
                        reply_markup=_to_ptb_markup(rrows),
                        disable_web_page_preview=True,
                    )
                    b_obj["resume_notified_at"] = int(time.time())
                    await asyncio.to_thread(save_batch, b_obj)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("[sprayland-inline] boot auto-resume check failed: %s", exc, exc_info=True)

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _on_pending_concept_edit), group=-1)
    app.add_handler(CallbackQueryHandler(_on_callback, pattern=r"^spl:"))
    app.add_handler(MessageHandler(filters.TEXT & filters.Regex(_GLP_RE), _on_glp_code))
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.COMMAND) & (filters.Regex(_TARGET_CMD_RE) | filters.Regex(r"^🎯 Target City / Area$")),
            _on_target_cmd,
        )
    )
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.COMMAND) & filters.Regex(_ALERTS_CMD_RE),
            _on_alerts_trigger,
        )
    )
    try:
        asyncio.get_running_loop().create_task(_boot_resume_batches())
    except RuntimeError:
        pass
    logger.info("[sprayland-inline] Registered Telegram spl:* inline buttons, live status pill, boot batch auto-resume, /target, /alerts & instant GLP pairing handler.")


def register(ctx: Any) -> None:
    ctx.register_telegram_handler(_wire_sprayland_telegram)
