"""Unified Chatbot API Endpoint (Tier 1 Local Router -> Tier 2 Gemini AI -> Tier 3 Form Fallback)."""
from __future__ import annotations

import copy
import logging
import re
import threading
import time
from typing import Any

from flask import Blueprint, jsonify, request, session

from app.helpers import current_user
from app.services.chatbot_local import handle_local_intent, extract_location, match_issue_template
from app.services.chatbot_ai import generate_ai_response

log = logging.getLogger(__name__)

chatbot_bp = Blueprint("chatbot_api", __name__, url_prefix="/api/chatbot")


class ChatbotCache:
    """Thread-safe in-memory TTL cache for generic campus question responses."""

    def __init__(self, ttl: float = 3600.0):
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._ttl = ttl
        self._lock = threading.Lock()

    def _normalize_key(self, query: str, org_id: str) -> str:
        clean_q = re.sub(r"[^\w\s]", "", query.lower()).strip()
        clean_q = re.sub(r"\s+", " ", clean_q)
        return f"{org_id}:{clean_q}"

    def get(self, query: str, org_id: str) -> dict[str, Any] | None:
        key = self._normalize_key(query, org_id)
        now = time.time()
        with self._lock:
            entry = self._cache.get(key)
            if not entry:
                return None
            ts, data = entry
            if now - ts > self._ttl:
                del self._cache[key]
                return None
            return copy.deepcopy(data)

    def set(self, query: str, org_id: str, data: dict[str, Any]) -> None:
        key = self._normalize_key(query, org_id)
        now = time.time()
        with self._lock:
            self._cache[key] = (now, copy.deepcopy(data))

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()


CHATBOT_CACHE = ChatbotCache(ttl=3600.0)


@chatbot_bp.route("/message", methods=["POST"])
def chatbot_message():
    """
    Unified Chatbot message dispatch endpoint.
    Authenticated users only.
    """
    try:
        user = current_user()
        if not user:
            return jsonify({"error": "Unauthorized: Please log in."}), 401

        data = request.get_json(silent=True) or {}
        message = (data.get("message") or "").strip()
        if not message:
            return jsonify({"error": "Message is required."}), 400

        user_org = str(user.get("org_id") or "2000").strip()

        from app import get_demo_db
        demo_db = get_demo_db()

        valid_blocks = []
        active_categories = []
        if demo_db:
            if hasattr(demo_db, "list_blocks"):
                valid_blocks = demo_db.list_blocks(org_id=user_org)
            if hasattr(demo_db, "list_categories"):
                active_categories = demo_db.list_categories(org_id=user_org, active_only=True)

        # ── Step 0: Conversational Follow-up for Pending Location ─────────────
        pending_draft = session.get("pending_ticket_draft")
        if pending_draft:
            templates = []
            if demo_db and hasattr(demo_db, "list_chatbot_templates"):
                templates = demo_db.list_chatbot_templates(org_id=user_org, active_only=True)
            if not templates:
                try:
                    from app.data.chatbot_templates import DEFAULT_ISSUE_TEMPLATES
                    templates = DEFAULT_ISSUE_TEMPLATES
                except Exception:
                    templates = []
            tpl, score = match_issue_template(message, templates) if templates else (None, 0)
            if not tpl or score < 20 or tpl.get("default_title") == pending_draft.get("title"):
                from app.services.chatbot_local import extract_location_details
                loc_details = extract_location_details(message, valid_blocks)
                cand_block = loc_details["block"]
                cand_floor = loc_details["floor"]
                cand_room = loc_details["room_no"]
                if cand_block or cand_floor or cand_room:
                    if cand_block:
                        pending_draft["location_block"] = cand_block
                    if cand_floor:
                        pending_draft["floor"] = cand_floor
                    if cand_room:
                        pending_draft["room_no"] = cand_room
                    if cand_block:
                        session.pop("pending_ticket_draft", None)
                    floor_disp = f" ({pending_draft.get('floor')})" if pending_draft.get("floor") else ""
                    room_disp = f" — Room {pending_draft.get('room_no')}" if pending_draft.get("room_no") else ""
                    loc_disp = f" in **{pending_draft.get('location_block', 'Selected Block')}{floor_disp}**{room_disp}"
                    return jsonify({
                        "type": "ticket_draft",
                        "source": "local_db",
                        "needs_location": not bool(pending_draft.get("location_block")),
                        "valid_blocks": valid_blocks,
                        "ticket": pending_draft,
                        "message": f"Updated location to{loc_disp}. Please review and confirm your ticket below.",
                        "action_url": "/tickets/create",
                    }), 200

        # ── Step 1: Deterministic Local Router (Tier 1) ───────────────────────
        local_res = handle_local_intent(user, message)
        if local_res is not None:
            response_payload = dict(local_res)
            if "source" not in response_payload:
                response_payload["source"] = "local"
            if response_payload.get("type") == "ticket_draft":
                if not response_payload.get("valid_blocks"):
                    response_payload["valid_blocks"] = valid_blocks
                if response_payload.get("needs_location"):
                    session["pending_ticket_draft"] = response_payload.get("ticket")
                else:
                    session.pop("pending_ticket_draft", None)
            return jsonify(response_payload), 200

        # ── Step 2: Normalized TTL Cache Check ──────────────────────────────
        cached_res = CHATBOT_CACHE.get(message, user_org)
        if cached_res is not None:
            response_payload = dict(cached_res)
            response_payload["source"] = "cache"
            return jsonify(response_payload), 200

        # ── Step 3: Invoke Gemini / OpenRouter AI Fallback (Tier 2) ───────────
        ai_res = generate_ai_response(
            message=message,
            active_categories=active_categories,
            valid_blocks=valid_blocks,
        )

        # ── Step 4: Validate AI Response & Drafts ────────────────────────────
        res_type = ai_res.get("type")

        if res_type == "draft_ticket":
            draft = ai_res.get("ticket") or {}
            cat_id = str(draft.get("category_id") or "").strip()

            # Validate that category_id exists and is active
            matched_cat = next(
                (
                    c for c in active_categories
                    if (str(c.get("id") or "") == cat_id or str(c.get("category_id") or "") == cat_id)
                    and int(c.get("is_active", 1)) == 1
                ),
                None,
            )

            if not matched_cat:
                log.warning("AI suggested hallucinated or inactive category_id '%s'. Degrading to form fallback.", cat_id)
                return jsonify({
                    "type": "form_fallback",
                    "source": "ai",
                    "message": "AI assistant suggested an invalid category. You can submit your ticket directly below.",
                    "action_url": "/tickets/create",
                }), 200

            # Validate location block
            raw_block = (draft.get("location_block") or "").strip()
            if raw_block.lower() in ("campus", "general", "all blocks", "all", "snist", "main campus", "n/a", "none"):
                raw_block = ""
            matched_block = next((b for b in valid_blocks if b.lower() == raw_block.lower()), raw_block if raw_block else "")

            validated_ticket = {
                "department": matched_cat.get("department") or draft.get("department", ""),
                "category_id": matched_cat.get("id") or matched_cat.get("category_id"),
                "category_name": matched_cat.get("category_name", ""),
                "location_block": matched_block,
                "room_no": str(draft.get("room_no") or "").strip(),
                "title": str(draft.get("title") or "").strip(),
                "description": str(draft.get("description") or "").strip(),
            }

            needs_location = not bool(matched_block)
            if needs_location:
                prompt_msg = (
                    f"I've identified your issue: **{validated_ticket['title']}**.\n\n"
                    "⚠️ **Location Required:** Which campus block and room are you in? "
                    "Please specify your location below before confirming your ticket."
                )
                session["pending_ticket_draft"] = validated_ticket
            else:
                loc_disp = f" in **{matched_block}**" + (f" — Room {validated_ticket['room_no']}" if validated_ticket['room_no'] else "")
                prompt_msg = f"I've drafted a ticket for **{validated_ticket['title']}**{loc_disp}. Please review and confirm below."
                session.pop("pending_ticket_draft", None)

            # NEVER auto-insert into DB; return type: ticket_draft for 1-click confirmation
            payload = {
                "type": "ticket_draft",
                "source": "ai",
                "model_used": ai_res.get("model_used"),
                "needs_location": needs_location,
                "valid_blocks": valid_blocks,
                "ticket": validated_ticket,
                "message": prompt_msg,
                "action_url": "/tickets/create",
            }
            if demo_db and hasattr(demo_db, "save_chatbot_cached_query"):
                demo_db.save_chatbot_cached_query(message, payload, org_id=user_org)
            return jsonify(payload), 200

        elif res_type == "text":
            # Cache normalized generic text queries
            payload = {
                "type": "text",
                "source": "ai",
                "model_used": ai_res.get("model_used"),
                "message": ai_res.get("message", ""),
                "ticket": None,
            }
            CHATBOT_CACHE.set(message, user_org, payload)
            if demo_db and hasattr(demo_db, "save_chatbot_cached_query"):
                demo_db.save_chatbot_cached_query(message, payload, org_id=user_org)
            return jsonify(payload), 200

        else:
            # Tier 3 Graceful Degradation / Form Fallback
            return jsonify({
                "type": "form_fallback",
                "source": "ai",
                "message": ai_res.get("message", "AI assistant is currently busy. You can submit your ticket directly below."),
                "action_url": ai_res.get("action_url", "/tickets/create"),
            }), 200

    except Exception as exc:
        import traceback
        tb_str = traceback.format_exc()
        log.error("Unhandled exception in chatbot_message endpoint: %s\n%s", exc, tb_str)
        print(f"[CHATBOT_API_ERROR] Unhandled exception in /api/chatbot/message: {exc}\n{tb_str}")
        return jsonify({
            "error": "Internal Server Error in Chatbot service.",
            "details": str(exc),
            "type": "form_fallback",
            "message": "AI assistant encountered an unexpected error. You can submit your ticket directly below.",
            "action_url": "/tickets/create"
        }), 500


@chatbot_bp.route("/recent-tickets", methods=["GET"])
def chatbot_recent_tickets():
    """
    Return recent tickets created by the authenticated user (Tier 1 Local DB History).
    Enforces RBAC and multi-tenant org_id isolation.
    """
    try:
        user = current_user()
        if not user:
            return jsonify({"error": "Unauthorized: Please log in."}), 401

        from app import get_demo_db
        demo_db = get_demo_db()
        if not demo_db or not hasattr(demo_db, "list_tickets"):
            return jsonify({"has_tickets": False, "tickets": [], "count": 0}), 200

        # Retrieve up to 3 tickets created by this user
        raw_tickets = demo_db.list_tickets(user, scope="own", limit=3) or []

        clean_tickets = []
        for t in raw_tickets:
            # Safe created_at formatting
            created_at_str = ""
            ca = t.get("created_at")
            if ca:
                if hasattr(ca, "strftime"):
                    created_at_str = ca.strftime("%b %d, %Y %I:%M %p")
                else:
                    created_at_str = str(ca)

            # Location formatting
            loc_parts = []
            if t.get("location_block"):
                loc_parts.append(str(t["location_block"]).strip())
            if t.get("location_room_no"):
                loc_parts.append(f"Room {str(t['location_room_no']).strip()}")
            loc_display = " · ".join(loc_parts)

            clean_tickets.append({
                "id": t.get("id"),
                "title": t.get("title") or "Untitled Ticket",
                "status": (t.get("status") or "PENDING").upper(),
                "category_name": t.get("category_name") or "General",
                "department": t.get("department") or "",
                "location": loc_display,
                "location_block": t.get("location_block") or "",
                "location_room_no": t.get("location_room_no") or "",
                "created_at": created_at_str,
                "assigned_to_name": t.get("assigned_to_name") or "Pending Assignment",
                "view_url": f"/tickets/{t.get('id')}",
            })

        return jsonify({
            "has_tickets": len(clean_tickets) > 0,
            "tickets": clean_tickets,
            "count": len(clean_tickets)
        }), 200

    except Exception as exc:
        log.warning("Exception in /api/chatbot/recent-tickets: %s", exc)
        return jsonify({"has_tickets": False, "tickets": [], "count": 0, "error": str(exc)}), 200

