"""Local-First Deterministic Router & Intent Handler for SNIST Helpdesk Chatbot (Tier 1).

Executes deterministic local logic with zero cloud/LLM dependency:
1. Quick-Action Intents: Exact chip triggers ('check_status', 'assignee_summary', 'wifi_guide').
2. Ticket Lookup Regex: Ticket ID detection ('#901', 'ticket 901') or status phrases ('my tickets', 'status').
   Enforces strict RBAC (FACULTY, ASSIGNEE/CA, HOD, ADMIN) and multi-tenant org_id isolation.
3. Assignee Copilot Summary: Workload aggregation for ASSIGNEE/CA role, highlighting active load and
   tickets within 4 hours of the 24-hour SLA breach threshold.
4. Local FAQ Fuzzy Matching: Matches against app/data/campus_faqs.json using difflib.SequenceMatcher.
   Returns the matched answer if confidence >= 0.80.
5. Returns None if no deterministic local intent matches, cleanly signaling Phase 2 AI fallback is required.
"""
from __future__ import annotations

import re
import json
import logging
import difflib
from pathlib import Path
from datetime import datetime
from typing import Any

log = logging.getLogger(__name__)

FAQ_FILE_PATH = Path(__file__).resolve().parent.parent / "data" / "campus_faqs.json"
_CACHED_FAQS: list[dict[str, Any]] | None = None


def load_campus_faqs() -> list[dict[str, Any]]:
    """Load and cache campus FAQs from JSON storage."""
    global _CACHED_FAQS
    if _CACHED_FAQS is not None:
        return _CACHED_FAQS

    if not FAQ_FILE_PATH.exists():
        log.warning("Campus FAQ file not found at %s", FAQ_FILE_PATH)
        return []

    try:
        with open(FAQ_FILE_PATH, "r", encoding="utf-8") as f:
            _CACHED_FAQS = json.load(f)
            return _CACHED_FAQS
    except Exception as exc:
        log.error("Failed to load campus FAQs: %s", exc)
        return []


def reload_campus_faqs() -> list[dict[str, Any]]:
    """Force-reload campus FAQs (useful for test isolation)."""
    global _CACHED_FAQS
    _CACHED_FAQS = None
    return load_campus_faqs()


def _normalize_text(text: str) -> str:
    """Normalize text for consistent comparison (lowercase, strip extra punctuation)."""
    if not text:
        return ""
    clean = text.lower().strip()
    clean = re.sub(r"[^\w\s-]", " ", clean)
    clean = " ".join(clean.split())
    return clean


def _extract_ticket_id(message: str) -> int | None:
    """Extract a numeric ticket ID from query strings like '#901', 'ticket 901', 'ticket #901'."""
    raw = message.strip()
    # 1. Direct '#901' or '# 901'
    m_hash = re.search(r"#\s*(\d{1,8})\b", raw)
    if m_hash:
        return int(m_hash.group(1))

    # 2. 'ticket 901', 'complaint 901', 'issue 901', 'status of 901'
    m_word = re.search(r"\b(?:ticket|complaint|issue|status\s+of|check)\s+#?\s*(\d{1,8})\b", raw, re.IGNORECASE)
    if m_word:
        return int(m_word.group(1))

    # 3. Bare numeric digits only
    if raw.isdigit():
        return int(raw)

    return None


def _handle_ticket_id_lookup(user: dict[str, Any], ticket_id: int) -> dict[str, Any]:
    """
    Look up a specific ticket by ID with strict RBAC and tenant (org_id) isolation.
    """
    from app import get_demo_db
    demo_db = get_demo_db()
    ticket = demo_db.get_ticket(ticket_id)

    if not ticket:
        return {
            "intent": "ticket_lookup",
            "matched": True,
            "title": "Ticket Not Found",
            "message": f"Ticket #{ticket_id} could not be found. Please verify the ticket ID and try again.",
            "data": None,
            "suggested_actions": ["Check Status", "Create Ticket"],
        }

    # 1. Multi-Tenant org_id Isolation
    user_org = str(user.get("org_id", "2000")).strip()
    ticket_org = str(ticket.get("org_id", "2000")).strip()
    if user_org != ticket_org:
        return {
            "intent": "ticket_lookup",
            "matched": True,
            "title": "Access Denied",
            "message": f"Access denied: Ticket #{ticket_id} belongs to a different organization.",
            "data": None,
            "suggested_actions": ["Check Status"],
        }

    # 2. RBAC Access Control
    user_role = (user.get("role") or "").upper().strip()
    user_id = user.get("id")
    user_email = (user.get("email") or "").strip().lower()

    created_by = ticket.get("created_by")
    created_email = (ticket.get("created_by_email") or "").strip().lower()
    assigned_to = ticket.get("assigned_to")
    assigned_email = (ticket.get("assigned_to_email") or "").strip().lower()
    ticket_dept = (ticket.get("department") or "").strip()
    user_dept = (user.get("department") or "").strip()

    can_view = False
    if user_role in ("SUPER_ADMIN", "ADMIN"):
        can_view = True
    elif user_role == "HOD":
        # HOD can view all tickets in their department or any ticket they created
        can_view = (
            demo_db.departments_match(user_dept, ticket_dept)
            or (user_dept.lower() == ticket_dept.lower())
            or (created_by == user_id)
            or (created_email == user_email)
        )
    elif user_role in ("CA", "ASSIGNEE"):
        # Assignee can view tickets assigned to them or tickets they created themselves
        can_view = (
            (assigned_to == user_id) or (assigned_email == user_email)
            or (created_by == user_id) or (created_email == user_email)
        )
    elif user_role == "FACULTY":
        # Faculty can ONLY view tickets they created themselves
        can_view = (created_by == user_id) or (created_email == user_email)

    if not can_view:
        return {
            "intent": "ticket_lookup",
            "matched": True,
            "title": "Access Denied",
            "message": f"You do not have permission to view Ticket #{ticket_id}.",
            "data": None,
            "suggested_actions": ["Check Status"],
        }

    status = (ticket.get("status") or "PENDING").upper()
    title = ticket.get("title") or "Untitled Ticket"
    category = ticket.get("category_name") or "General"
    block = ticket.get("location_block") or ticket.get("block_name") or "Campus"
    room = ticket.get("location_room_no") or ticket.get("room_no") or ""
    loc_str = f"{block} (Room {room})" if room else block
    assignee = ticket.get("assigned_to_name") or "Unassigned"
    raw_created = ticket.get("created_at")
    if hasattr(raw_created, "strftime"):
        created_at = raw_created.strftime("%Y-%m-%d %H:%M:%S")
    elif raw_created is not None:
        created_at = str(raw_created)
    else:
        created_at = "Unknown"

    summary_text = (
        f"**Ticket #{ticket_id}: {title}**\n\n"
        f"• **Status:** `{status}`\n"
        f"• **Category:** {category}\n"
        f"• **Location:** {loc_str}\n"
        f"• **Assigned To:** {assignee}\n"
        f"• **Logged On:** {created_at}"
    )

    return {
        "intent": "ticket_lookup",
        "matched": True,
        "title": f"Ticket #{ticket_id} Status",
        "message": summary_text,
        "data": {
            "id": ticket["id"],
            "title": title,
            "status": status,
            "category": category,
            "location": loc_str,
            "assigned_to": assignee,
            "created_at": created_at,
        },
        "suggested_actions": ["Check Status", "Wi-Fi Guide"],
    }


def _handle_status_summary(user: dict[str, Any]) -> dict[str, Any]:
    """Return an instant summary of tickets for the current authenticated user across all 5 roles."""
    from app import get_demo_db
    demo_db = get_demo_db()

    user_role = (user.get("role") or "FACULTY").upper().strip()
    safe_user = dict(user)
    if not safe_user.get("org_id"):
        safe_user["org_id"] = "2000"
    else:
        safe_user["org_id"] = str(safe_user["org_id"]).strip()

    # Determine scope and recent tickets according to role
    if user_role in ("SUPER_ADMIN", "ADMIN"):
        role_label = "Campus Ticket Summary (Admin)"
        # Query all tickets and filter for open tickets: PENDING, IN_PROGRESS, ON_HOLD, REOPENED
        try:
            all_tickets = demo_db.list_tickets(safe_user, scope="all")
            open_tickets = [
                t for t in all_tickets
                if (t.get("status") or "").upper() in ("PENDING", "IN_PROGRESS", "ON_HOLD", "REOPENED")
            ]
            recent_tickets_list = open_tickets[:3]
        except Exception as exc:
            log.warning("list_tickets error for admin: %s", exc)
            recent_tickets_list = []
    elif user_role == "HOD":
        dept_name = safe_user.get("department") or "Department"
        role_label = f"{dept_name} Department Summary (HOD)"
        try:
            recent_tickets_list = demo_db.list_tickets(safe_user, scope="department", limit=3)
        except Exception as exc:
            log.warning("list_tickets error for HOD: %s", exc)
            recent_tickets_list = []
    elif user_role in ("CA", "ASSIGNEE"):
        role_label = "Assigned Tickets Summary"
        try:
            recent_tickets_list = demo_db.list_tickets(safe_user, scope="assigned", limit=3)
        except Exception as exc:
            log.warning("list_tickets error for Assignee: %s", exc)
            recent_tickets_list = []
    else:  # FACULTY
        role_label = "My Tickets Summary"
        try:
            recent_tickets_list = demo_db.list_tickets(safe_user, scope="own", limit=3)
        except Exception as exc:
            log.warning("list_tickets error for Faculty: %s", exc)
            recent_tickets_list = []

    # Get live dashboard summary
    raw_summary = {}
    try:
        raw_summary = demo_db.dashboard_summary(safe_user) or {}
    except Exception as exc:
        log.warning("dashboard_summary error: %s", exc)

    total = int(raw_summary.get("total") or 0)
    pending = int(raw_summary.get("pending") or 0)
    in_progress = int(raw_summary.get("in_progress") or 0)
    on_hold = int(raw_summary.get("on_hold") or 0)
    resolved = int(raw_summary.get("resolved") or 0)
    reopened = int(raw_summary.get("reopened") or 0)

    clean_summary = {
        "total": total,
        "pending": pending,
        "in_progress": in_progress,
        "on_hold": on_hold,
        "resolved": resolved,
        "reopened": reopened,
    }

    # Format user-facing message
    if user_role in ("SUPER_ADMIN", "ADMIN"):
        msg_lines = [
            f"**{role_label}**\n",
            f"• **Total Tickets:** {total}",
            f"• **Pending:** {pending} | **In Progress:** {in_progress} | **On Hold:** {on_hold} | **Resolved:** {resolved}",
        ]
        if reopened > 0:
            msg_lines.append(f"• **Reopened:** {reopened}")
        msg_lines.append("")
        if recent_tickets_list:
            msg_lines.append("**Most Recent Open Tickets:**")
            for t in recent_tickets_list:
                t_id = t.get("id")
                t_title = t.get("title") or "Issue"
                t_status = t.get("status") or "PENDING"
                msg_lines.append(f"• `#{t_id}` {t_title[:35]} — `{t_status}`")
        else:
            msg_lines.append("There are currently no open tickets across campus.")
    else:
        msg_lines = [
            f"**{role_label}**\n",
            f"• **Total:** {total} | **Pending:** {pending} | **In Progress:** {in_progress} | **On Hold:** {on_hold} | **Resolved:** {resolved}\n",
        ]
        if recent_tickets_list:
            msg_lines.append("**Recent Tickets:**")
            for t in recent_tickets_list:
                t_id = t.get("id")
                t_title = t.get("title") or "Issue"
                t_status = t.get("status") or "PENDING"
                msg_lines.append(f"• `#{t_id}` {t_title[:35]} — `{t_status}`")
        else:
            msg_lines.append("You currently have no active tickets.")

    # Clean serializable ticket list (ensure datetimes & Decimals are JSON safe)
    clean_recent = []
    for t in recent_tickets_list:
        c_at = t.get("created_at")
        if hasattr(c_at, "strftime"):
            c_at_str = c_at.strftime("%Y-%m-%d %H:%M:%S")
        elif c_at is not None:
            c_at_str = str(c_at)
        else:
            c_at_str = None

        clean_recent.append({
            "id": int(t["id"]) if t.get("id") is not None else None,
            "title": str(t.get("title") or ""),
            "status": str(t.get("status") or "PENDING"),
            "category": str(t.get("category_name") or ""),
            "created_at": c_at_str,
        })

    return {
        "intent": "ticket_list",
        "matched": True,
        "title": role_label,
        "message": "\n".join(msg_lines),
        "data": {
            "summary": clean_summary,
            "recent_tickets": clean_recent,
        },
        "suggested_actions": ["Wi-Fi Guide", "Assignee Summary" if user_role in ("CA", "ASSIGNEE") else "Create Ticket"],
    }


def _handle_assignee_copilot(user: dict[str, Any]) -> dict[str, Any]:
    """
    Assignee Copilot summary for ASSIGNEE/CA role:
    Aggregates active tickets and identifies tickets within 4 hours of the 24h SLA breach.
    """
    user_role = (user.get("role") or "").upper().strip()
    if user_role not in ("CA", "ASSIGNEE"):
        return {
            "intent": "assignee_summary",
            "matched": True,
            "title": "Assignee Copilot",
            "message": "The Assignee Copilot summary is designed for Assignees/CAs managing active department queues. Here is your ticket status instead:",
            "data": None,
            "suggested_actions": ["Check Status", "Wi-Fi Guide"],
        }

    from app import get_demo_db
    demo_db = get_demo_db()

    assigned_tickets = demo_db.list_tickets(user, scope="assigned")
    active_tickets = [
        t for t in assigned_tickets
        if (t.get("status") or "").upper() in ("PENDING", "IN_PROGRESS", "REOPENED")
    ]

    now = datetime.now()
    at_risk_4h = []   # 20 hours <= age < 24 hours (within 4 hours of 24h SLA breach)
    breached = []     # age >= 24 hours
    healthy = []      # age < 20 hours

    for t in active_tickets:
        c_at = t.get("created_at")
        if isinstance(c_at, str):
            try:
                c_at = datetime.strptime(c_at, "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
        if not isinstance(c_at, datetime):
            continue

        hours_open = (now - c_at).total_seconds() / 3600.0
        ticket_record = {
            "id": t["id"],
            "title": t.get("title") or "Issue",
            "status": t.get("status"),
            "hours_open": round(hours_open, 1),
        }

        if hours_open >= 24.0:
            breached.append(ticket_record)
        elif hours_open >= 20.0:
            ticket_record["hours_remaining"] = round(24.0 - hours_open, 1)
            at_risk_4h.append(ticket_record)
        else:
            healthy.append(ticket_record)

    # Formulate Copilot report
    lines = [
        "**Assignee Copilot Workload Summary**\n",
        f"• **Active Tickets:** {len(active_tickets)}",
        f"• **SLA Breached (>= 24h):** {len(breached)}",
        f"• **At Risk (Breaching within 4h):** {len(at_risk_4h)}",
        f"• **Healthy (< 20h):** {len(healthy)}\n",
    ]

    if at_risk_4h:
        lines.append("**⚠️ Approaching SLA Breach (Action Required within 4 Hours):**")
        for item in at_risk_4h:
            lines.append(f"• `#{item['id']}` {item['title'][:32]} — {item['hours_open']}h open ({item['hours_remaining']}h left)")
        lines.append("")

    if breached:
        lines.append("**🚨 Overdue / Breached Tickets:**")
        for item in breached:
            lines.append(f"• `#{item['id']}` {item['title'][:32]} — {item['hours_open']}h open")
        lines.append("")

    if not at_risk_4h and not breached:
        lines.append("✅ All active tickets are currently well within their 24h SLA target.")

    return {
        "intent": "assignee_copilot",
        "matched": True,
        "title": "Assignee Copilot Summary",
        "message": "\n".join(lines).strip(),
        "data": {
            "active_count": len(active_tickets),
            "breached_count": len(breached),
            "at_risk_count": len(at_risk_4h),
            "healthy_count": len(healthy),
            "at_risk_tickets": at_risk_4h,
            "breached_tickets": breached,
        },
        "suggested_actions": ["Check Status", "Wi-Fi Guide"],
    }


def _match_campus_faq(clean_msg: str, threshold: float = 0.80) -> dict[str, Any] | None:
    """
    Fuzzy match input message against campus FAQs using difflib.SequenceMatcher.
    Returns FAQ result if highest match confidence >= threshold; otherwise None.
    """
    faqs = load_campus_faqs()
    if not faqs:
        return None

    best_faq: dict[str, Any] | None = None
    best_score: float = 0.0

    clean_query = _normalize_text(clean_msg)
    if not clean_query:
        return None

    for faq in faqs:
        faq_q = _normalize_text(faq.get("question", ""))
        # 1. Direct SequenceMatcher ratio on question
        ratio = difflib.SequenceMatcher(None, clean_query, faq_q).ratio()

        # 2. Check keyword containment boost
        keywords = [_normalize_text(k) for k in faq.get("keywords", []) if k]
        matched_kw_count = sum(1 for kw in keywords if kw and kw in clean_query)
        if matched_kw_count >= 2 and ratio >= 0.70:
            ratio = max(ratio, 0.82)

        if ratio > best_score:
            best_score = ratio
            best_faq = faq

    if best_faq and best_score >= threshold:
        return {
            "intent": "faq",
            "matched": True,
            "title": best_faq.get("question", "Campus FAQ"),
            "message": best_faq.get("answer", ""),
            "confidence": round(best_score, 3),
            "data": {
                "faq_id": best_faq.get("id"),
                "question": best_faq.get("question"),
            },
            "suggested_actions": ["Check Status", "Wi-Fi Guide"],
        }

    return None


def extract_location_details(message: str, valid_blocks: list[str] | None = None) -> dict[str, str]:
    """
    Extract location_block, floor, and room_no from message using regex,
    block aliases, and common campus floor patterns.
    """
    block = ""
    floor = ""
    room_no = ""
    msg_clean = message.strip()
    raw_lower = msg_clean.lower()

    # 1. Block alias checks (e.g. 1st year block -> Academic Block 1)
    if "1st year" in raw_lower or "first year" in raw_lower:
        block = "Academic Block 1"
    elif "biotech" in raw_lower:
        block = "Biotech Block"
    elif "admin" in raw_lower:
        block = "Admin Block"
    elif "library" in raw_lower:
        block = "Central Library"
    elif "city office" in raw_lower:
        block = "City Office"
    elif "university" in raw_lower:
        block = "University Block"

    # Match against valid blocks if provided and not matched
    if not block and valid_blocks:
        for vb in valid_blocks:
            if re.search(r"\b" + re.escape(vb) + r"\b", msg_clean, re.IGNORECASE):
                block = vb
                break

    # Standard campus block pattern (e.g. Block 4, Block-I, Academic Block 1)
    if not block:
        m_block = re.search(r"\b(Block\s*[-#]?\s*[0-9a-zA-Z]+|Academic\s+Block\s*[0-9]+)\b", msg_clean, re.IGNORECASE)
        if m_block:
            block = m_block.group(1).strip()
            block = re.sub(r"\s+", " ", block)

    if block and block.strip().lower() in ("campus", "general", "all blocks", "all", "snist", "main campus", "n/a", "none"):
        block = ""

    # 2. Floor extraction: ground, first/1st, second/2nd, third/3rd, fourth/4th
    if re.search(r"\b(?:ground|groud)\s*(?:floor|flor|flr)?\b|\bgf\b", raw_lower):
        floor = "Ground Floor"
    elif re.search(r"\b(?:1st|first|1)\s*(?:floor|flor|flr)\b", raw_lower):
        floor = "1st floor"
    elif re.search(r"\b(?:2nd|second|2)\s*(?:floor|flor|flr)\b", raw_lower):
        floor = "2nd Floor"
    elif re.search(r"\b(?:3rd|third|3)\s*(?:floor|flor|flr)\b", raw_lower):
        floor = "3rd floor"
    elif re.search(r"\b(?:4th|fourth|4)\s*(?:floor|flor|flr)\b", raw_lower):
        floor = "4th Floor"
    elif re.search(r"\b(?:5th|fifth|5)\s*(?:floor|flor|flr)\b", raw_lower):
        floor = "5th Floor"

    # 3. Room extraction: 'Room 204', 'Lab 204', 'Room: 1202', '1202'
    m_room = re.search(r"\b(?:room|lab|hall|lh|class|classroom)\s*[-#:]?\s*([a-zA-Z]?-?[0-9]{1,4}[a-zA-Z]?)\b", msg_clean, re.IGNORECASE)
    if m_room:
        cand_room = m_room.group(1).strip()
        if cand_room.lower() not in ("my", "the", "a", "this", "our", "their"):
            room_no = cand_room
    else:
        # Check standalone 3-4 digit classroom number (e.g. 1202, 4204)
        m_digits = re.search(r"\b([1-9][0-9]{2,3}[a-zA-Z]?)\b", msg_clean)
        if m_digits:
            cand = m_digits.group(1).strip()
            if cand not in (block or ""):
                room_no = cand

    return {"block": block, "floor": floor, "room_no": room_no}


def extract_location(message: str, valid_blocks: list[str] | None = None) -> tuple[str, str]:
    """
    Extract location_block and room_no from message using regex and known campus blocks.
    Returns (block, room_no).
    """
    details = extract_location_details(message, valid_blocks)
    return details["block"], details["room_no"]


def match_issue_template(message: str, templates: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, int]:
    """
    Match user message against pre-configured issue templates using keyword/phrase scoring.
    Returns (best_template, best_score).
    """
    norm_msg = _normalize_text(message)
    best_tpl = None
    best_score = 0

    for tpl in templates:
        keywords = [kw.strip().lower() for kw in (tpl.get("keywords") or "").split(",") if kw.strip()]
        tpl_score = 0
        for kw in keywords:
            if not kw:
                continue
            if " " in kw:
                # Multi-word phrase - exact phrase match or all tokens present
                if kw in norm_msg:
                    score = 100 + len(kw)
                    if score > tpl_score:
                        tpl_score = score
                elif all(re.search(r"\b" + re.escape(part) + r"\b", norm_msg) for part in kw.split()):
                    score = 70 + len(kw)
                    if score > tpl_score:
                        tpl_score = score
            else:
                # Single word - whole word boundary match
                if re.search(r"\b" + re.escape(kw) + r"\b", norm_msg):
                    score = 20 + len(kw)
                    if score > tpl_score:
                        tpl_score = score

        if tpl_score > best_score:
            best_score = tpl_score
            best_tpl = tpl

    return best_tpl, best_score


def _resolve_category_for_template(
    tpl: dict[str, Any],
    active_categories: list[dict[str, Any]],
) -> tuple[int | str, str, str]:
    """Resolve (category_id, category_name, department) dynamically for a matched template."""
    target_cat_id = str(tpl.get("category_id") or "").strip()
    target_dept = (tpl.get("department") or "").strip()
    target_title = (tpl.get("default_title") or "").strip().lower()

    # 1. Exact match by category_id if present in active_categories
    if target_cat_id and active_categories:
        for c in active_categories:
            c_id = str(c.get("id") or c.get("category_id") or "").strip()
            if c_id == target_cat_id:
                return (
                    c.get("id") or c.get("category_id"),
                    c.get("category_name", ""),
                    c.get("department") or target_dept,
                )

    # 2. Match by category name keywords in the same department (or globally)
    title_words = [w for w in re.findall(r"\b[a-zA-Z]{3,}\b", target_title)]
    tpl_keywords = [kw.strip().lower() for kw in (tpl.get("keywords") or "").split(",") if kw.strip()]
    best_cat = None
    best_score = 0
    for c in active_categories:
        c_name = (c.get("category_name") or "").lower()
        c_dept = (c.get("department") or "").lower()
        score = 0
        if target_dept and c_dept == target_dept.lower():
            score += 20
        for w in title_words:
            if w in c_name:
                score += 30
        for kw in tpl_keywords:
            if kw in c_name:
                score += 25
        if score > best_score:
            best_score = score
            best_cat = c

    if best_cat and best_score >= 25:
        return (
            best_cat.get("id") or best_cat.get("category_id"),
            best_cat.get("category_name", ""),
            best_cat.get("department") or target_dept,
        )

    # 3. Match by department
    if target_dept and active_categories:
        for c in active_categories:
            if (c.get("department") or "").lower() == target_dept.lower():
                return (
                    c.get("id") or c.get("category_id"),
                    c.get("category_name", ""),
                    c.get("department") or target_dept,
                )

    # 4. Fallback to template defaults
    return (
        tpl.get("category_id") or 1,
        tpl.get("default_title", "Campus Issue"),
        target_dept or "Facilities",
    )


def handle_local_intent(user: dict[str, Any], message: str) -> dict[str, Any] | None:
    """
    Tier 1 Deterministic Local Intent Router for SNIST Helpdesk Chatbot.

    Args:
        user: Authenticated user dictionary containing 'id', 'name', 'role', 'department', 'org_id'.
        message: Incoming raw user message string.

    Returns:
        Structured intent dictionary if a local deterministic rule matches,
        or None if no match is found (signaling Phase 2 AI fallback is required).
    """
    if not message or not isinstance(message, str):
        return None

    raw_msg = message.strip()
    norm_msg = _normalize_text(raw_msg)
    if not norm_msg:
        return None

    user_org = str(user.get("org_id") or "2000").strip()

    # ── 1. Quick-Action Exact Chip Triggers ─────────────────────────────
    chip_trigger = raw_msg.lower().replace("-", "_").replace(" ", "_")
    if chip_trigger in ("check_status", "status_check", "ticket_status", "check_ticket_status", "status"):
        return _handle_status_summary(user)
    elif chip_trigger in ("assignee_summary", "copilot_summary", "assignee_copilot"):
        return _handle_assignee_copilot(user)
    elif chip_trigger in ("wifi_guide", "wifi_setup", "connect_wifi"):
        faqs = load_campus_faqs()
        wifi_faq = next((f for f in faqs if f.get("id") == "faq_wifi"), None)
        if wifi_faq:
            return {
                "intent": "quick_action",
                "matched": True,
                "title": wifi_faq["question"],
                "message": wifi_faq["answer"],
                "data": {"faq_id": "faq_wifi"},
                "suggested_actions": ["Check Status", "Assignee Summary" if user.get("role") in ("CA", "ASSIGNEE") else "Create Ticket"],
            }

    # ── 2. Ticket ID Lookup Regex ───────────────────────────────────────
    ticket_id = _extract_ticket_id(raw_msg)
    if ticket_id is not None:
        return _handle_ticket_id_lookup(user, ticket_id)

    # ── 3. General Ticket Status / List Phrases ─────────────────────────
    ticket_list_phrases = (
        "my tickets", "my open tickets", "my complaints", "ticket status",
        "status of my tickets", "show my tickets", "view my tickets",
        "check tickets", "my issues", "active tickets"
    )
    if any(phrase in norm_msg for phrase in ticket_list_phrases):
        return _handle_status_summary(user)

    # ── 4. Assignee Copilot Phrases ─────────────────────────────────────
    copilot_phrases = (
        "assignee summary", "copilot summary", "my workload", "sla risk",
        "at risk tickets", "workload summary", "tickets at risk"
    )
    if any(phrase in norm_msg for phrase in copilot_phrases):
        return _handle_assignee_copilot(user)

    # ── 5. Local FAQ Fuzzy Matching (difflib) ───────────────────────────
    faq_match = _match_campus_faq(raw_msg, threshold=0.80)
    if faq_match:
        return faq_match

    # ── 6. In-Memory TTL Cache Check ────────────────────────────────────
    try:
        from app.api.chatbot import CHATBOT_CACHE
        mem_cached = CHATBOT_CACHE.get(raw_msg, user_org)
        if mem_cached:
            mem_res = dict(mem_cached)
            mem_res["source"] = "cache"
            mem_res["matched"] = True
            return mem_res
    except Exception:
        pass

    # ── 7. Database Query Cache Check (0 Gemini Calls) ──────────────────
    from app import get_demo_db
    demo_db = get_demo_db()
    if demo_db and hasattr(demo_db, "get_chatbot_cached_query"):
        cached = demo_db.get_chatbot_cached_query(raw_msg, org_id=user_org)
        if cached:
            cached_res = dict(cached)
            cached_res["source"] = "db_cache"
            cached_res["matched"] = True
            log.info("Chatbot query '%s' served from DB cache (0 Gemini calls)", raw_msg[:40])
            return cached_res

    # ── 8. Database Issue Templates / Ticket Drafting (0 Gemini Calls) ──
    templates = None
    if demo_db and hasattr(demo_db, "list_chatbot_templates"):
        templates = demo_db.list_chatbot_templates(org_id=user_org, active_only=True)
    if templates is None:
        try:
            from app.data.chatbot_templates import DEFAULT_ISSUE_TEMPLATES
            templates = DEFAULT_ISSUE_TEMPLATES
        except Exception:
            templates = []

    matched_tpl, score = match_issue_template(raw_msg, templates)
    if matched_tpl and score >= 20:
        if matched_tpl.get("id") and demo_db and hasattr(demo_db, "increment_template_hit_count"):
            demo_db.increment_template_hit_count(matched_tpl["id"])

        intent_type = matched_tpl.get("intent_type", "ticket_draft")
        if intent_type == "ticket_draft":
            active_categories = []
            valid_blocks = []
            if demo_db:
                if hasattr(demo_db, "list_categories"):
                    active_categories = demo_db.list_categories(org_id=user_org, active_only=True)
                if hasattr(demo_db, "list_blocks"):
                    valid_blocks = demo_db.list_blocks(org_id=user_org)

            loc_details = extract_location_details(raw_msg, valid_blocks)
            block = loc_details["block"]
            floor = loc_details["floor"]
            room_no = loc_details["room_no"]
            cat_id, cat_name, dept = _resolve_category_for_template(matched_tpl, active_categories)

            draft_ticket = {
                "department": dept,
                "category_id": cat_id,
                "category_name": cat_name,
                "location_block": block,
                "floor": floor,
                "room_no": room_no,
                "title": matched_tpl.get("default_title") or raw_msg[:60],
                "description": raw_msg,
            }

            needs_location = not bool(block)
            is_fan = "fan" in matched_tpl.get("keywords", "").lower()

            if is_fan:
                troubleshooting_header = "**Did you check if the fan switch and regulator are turned on?**\n\n"
            else:
                troubleshooting_header = ""

            floor_disp = f" ({floor})" if floor else ""
            room_disp = f" — Room {room_no}" if room_no else ""
            loc_disp = f" in **{block}{floor_disp}**{room_disp}" if block else ""

            if needs_location:
                prompt_msg = (
                    f"{troubleshooting_header}"
                    f"I've identified your issue: **{matched_tpl.get('default_title')}**.\n\n"
                    "⚠️ **Location Required:** Which campus **Block**, **Floor**, and **Room** are you in? "
                    "(e.g. *Academic Block 1, 1st Floor, Room 1202*). Please specify your location below before confirming your ticket."
                )
            else:
                if is_fan:
                    prompt_msg = (
                        f"**Troubleshooting Check:** Did you turn the fan switch and regulator on?\n\n"
                        f"If it's still not working, I've prepared a ticket draft for **{matched_tpl.get('default_title')}**{loc_disp}. "
                        "Please select your room below and confirm to submit."
                    )
                else:
                    prompt_msg = f"I've drafted a ticket for **{matched_tpl.get('default_title')}**{loc_disp}. Please review and confirm below."

            log.info(
                "Chatbot issue template matched '%s' -> %s [Block: %s, Floor: %s, Room: %s] (needs_location: %s, 0 Gemini calls)",
                raw_msg[:40], matched_tpl.get("default_title"), block, floor, room_no, needs_location
            )

            return {
                "type": "ticket_draft",
                "source": "local_db",
                "matched": True,
                "needs_location": needs_location,
                "valid_blocks": valid_blocks,
                "ticket": draft_ticket,
                "message": prompt_msg,
                "action_url": "/tickets/create",
            }
        elif intent_type == "faq":
            return {
                "type": "text",
                "source": "local_db",
                "matched": True,
                "title": matched_tpl.get("default_title", "Campus FAQ"),
                "message": matched_tpl.get("response_text", ""),
                "ticket": None,
            }

    # ── 9. Fallback: No Deterministic Match Found ───────────────────────
    # Signals Phase 2 AI fallback is needed (e.g. for messy descriptive complaints)
    return None
