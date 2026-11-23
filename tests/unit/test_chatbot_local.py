"""Unit Tests for Tier 1 Local-First Deterministic Chatbot Router (Phase 1).

Tests:
1. Quick-Action Intents: Exact chip triggers ('check_status', 'assignee_summary', 'wifi_guide').
2. Ticket Lookup Regex & Security:
   - Regex extraction for '#901', 'ticket 901', 'status of #901'.
   - Multi-tenant org_id isolation: org_1 user cannot access org_2 ticket.
   - RBAC isolation: Faculty cannot access another user's ticket; Assignee can access assigned tickets.
   - Non-existent ticket handling.
3. Assignee Copilot Summary:
   - Active ticket aggregation.
   - Identification of tickets within 4 hours of 24h SLA breach (20h <= age < 24h).
   - Identification of already breached tickets (age >= 24h).
   - Non-assignee role fallback message.
4. FAQ Fuzzy Matching:
   - Queries with confidence >= 0.80 return FAQ answer.
   - Messy issue descriptions (e.g., "AC in Block 3 seminar hall is leaking") return None.
5. Zero writes to read-only institutional tables (teacher_info, branch_detail).
"""
from datetime import datetime, timedelta
import pytest

from app.demo_engine import GLOBAL_DB_STATE
from app.services.chatbot_local import (
    handle_local_intent,
    load_campus_faqs,
    reload_campus_faqs,
    _extract_ticket_id,
    _normalize_text,
)


@pytest.fixture(autouse=True)
def setup_chatbot_test_data():
    """Seed clean test tickets and verify FAQs are loaded."""
    reload_campus_faqs()
    now = datetime.now()

    # Seed test users
    users = {
        2: {"id": 2, "name": "Faculty One", "email": "faculty@sreenidhi.edu.in", "role": "FACULTY", "department": "CSE", "org_id": "2000"},
        7: {"id": 7, "name": "Faculty Two", "email": "faculty2@sreenidhi.edu.in", "role": "FACULTY", "department": "ECE", "org_id": "2000"},
        4: {"id": 4, "name": "Assignee One", "email": "ca@sreenidhi.edu.in", "role": "CA", "department": "ICT", "org_id": "2000"},
        807: {"id": 807, "name": "SNU Faculty", "email": "snu.faculty@snu.edu.in", "role": "FACULTY", "department": "CSE_SNU", "org_id": "3000"},
    }
    for uid, udata in users.items():
        existing = next((u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == uid), None)
        if existing:
            existing.update(udata)
        else:
            GLOBAL_DB_STATE.tables["helpdesk_users"].append(udata)

    # Seed ICT Category 6
    ict_cat = {
        "id": 6,
        "category_name": "Wi-Fi & Network",
        "department": "ICT",
        "assigned_ca_id": 4,
        "is_active": 1,
        "org_id": "2000",
    }
    existing_cat = next((c for c in GLOBAL_DB_STATE.tables["helpdesk_categories"] if c["id"] == 6), None)
    if existing_cat:
        existing_cat.update(ict_cat)
    else:
        GLOBAL_DB_STATE.tables["helpdesk_categories"].append(ict_cat)

    # Seed test tickets
    test_tickets = [
        # Ticket 901: Org 2000, Created by Faculty 2, Assigned to Assignee 4, Dept ICT
        {
            "id": 901,
            "title": "Wi-Fi Access Point Offline in Block 1",
            "description": "AP-102 not broadcasting SSID",
            "category_id": 6,
            "department": "ICT",
            "created_by": 2,
            "created_by_email": "faculty@sreenidhi.edu.in",
            "assigned_to": 4,
            "assigned_to_email": "ca@sreenidhi.edu.in",
            "assigned_to_name": "Assignee One",
            "status": "IN_PROGRESS",
            "org_id": "2000",
            "block_name": "Block-1",
            "created_at": (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
        },
        # Ticket 902: Org 2000, Created by Faculty 7 (Faculty 2 should NOT see this)
        {
            "id": 902,
            "title": "Oscilloscope Calibration in ECE Lab",
            "description": "Lab equipment calibration required",
            "category_id": 2,
            "department": "ECE",
            "created_by": 7,
            "created_by_email": "faculty2@sreenidhi.edu.in",
            "assigned_to": 6,
            "status": "PENDING",
            "org_id": "2000",
            "block_name": "Block-2",
            "created_at": (now - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S"),
        },
        # Ticket 903: Org 3000 (Tenant isolation control)
        {
            "id": 903,
            "title": "SNU Library Switch Fault",
            "description": "Switch offline in SNU main campus",
            "category_id": 100,
            "department": "CSE_SNU",
            "created_by": 807,
            "created_by_email": "snu.faculty@snu.edu.in",
            "assigned_to": 804,
            "status": "PENDING",
            "org_id": "3000",
            "block_name": "SNU-Block-A",
            "created_at": (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),
        },
        # Ticket 910: Org 2000, Assigned to Assignee 4, Age = 22 hours (Within 4h SLA breach)
        {
            "id": 910,
            "title": "Server Switch Uplink Degraded",
            "description": "Packet drops on rack 3",
            "category_id": 6,
            "department": "ICT",
            "created_by": 2,
            "assigned_to": 4,
            "assigned_to_email": "ca@sreenidhi.edu.in",
            "status": "IN_PROGRESS",
            "org_id": "2000",
            "created_at": (now - timedelta(hours=22)).strftime("%Y-%m-%d %H:%M:%S"),
        },
        # Ticket 911: Org 2000, Assigned to Assignee 4, Age = 28 hours (SLA Breached)
        {
            "id": 911,
            "title": "Central Router Fan Failure",
            "description": "Critical overheating warning",
            "category_id": 6,
            "department": "ICT",
            "created_by": 2,
            "assigned_to": 4,
            "assigned_to_email": "ca@sreenidhi.edu.in",
            "status": "PENDING",
            "org_id": "2000",
            "created_at": (now - timedelta(hours=28)).strftime("%Y-%m-%d %H:%M:%S"),
        },
    ]

    for t in test_tickets:
        idx = next((i for i, x in enumerate(GLOBAL_DB_STATE.tables["helpdesk_tickets"]) if x["id"] == t["id"]), None)
        if idx is not None:
            GLOBAL_DB_STATE.tables["helpdesk_tickets"][idx] = t
        else:
            GLOBAL_DB_STATE.tables["helpdesk_tickets"].append(t)


def test_quick_action_intents():
    """Verify exact chip triggers ('check_status', 'assignee_summary', 'wifi_guide')."""
    user_fac = {"id": 2, "role": "FACULTY", "org_id": "2000", "email": "faculty@sreenidhi.edu.in"}
    user_ca = {"id": 4, "role": "CA", "org_id": "2000", "email": "ca@sreenidhi.edu.in"}

    # 1. check_status
    res_status = handle_local_intent(user_fac, "check_status")
    assert res_status is not None
    assert res_status["matched"] is True
    assert res_status["intent"] == "ticket_list"
    assert "Summary" in res_status["title"]

    # 2. wifi_guide
    res_wifi = handle_local_intent(user_fac, "wifi_guide")
    assert res_wifi is not None
    assert res_wifi["matched"] is True
    assert res_wifi["intent"] == "quick_action"
    assert "Wi-Fi" in res_wifi["title"] or "Wi-Fi" in res_wifi["message"]
    assert "SNIST_Campus" in res_wifi["message"]

    # 3. assignee_summary (CA user)
    res_copilot = handle_local_intent(user_ca, "assignee_summary")
    assert res_copilot is not None
    assert res_copilot["matched"] is True
    assert res_copilot["intent"] == "assignee_copilot"
    assert "Assignee Copilot" in res_copilot["title"]
    assert res_copilot["data"]["active_count"] >= 3


def test_ticket_id_regex_extraction():
    """Verify regex extraction from various query patterns."""
    assert _extract_ticket_id("#901") == 901
    assert _extract_ticket_id("ticket 901") == 901
    assert _extract_ticket_id("ticket #901") == 901
    assert _extract_ticket_id("What is the status of ticket 901?") == 901
    assert _extract_ticket_id("check issue #901") == 901
    assert _extract_ticket_id("901") == 901
    assert _extract_ticket_id("How do I connect to wifi?") is None


def test_ticket_lookup_rbac_and_tenant_isolation():
    """Verify ticket lookup strictly enforces RBAC and tenant (org_id) isolation."""
    faculty_user = {"id": 2, "role": "FACULTY", "org_id": "2000", "email": "faculty@sreenidhi.edu.in"}
    other_faculty = {"id": 7, "role": "FACULTY", "org_id": "2000", "email": "faculty2@sreenidhi.edu.in"}
    assignee_user = {"id": 4, "role": "CA", "org_id": "2000", "email": "ca@sreenidhi.edu.in"}
    org2_user = {"id": 807, "role": "FACULTY", "org_id": "3000", "email": "snu.faculty@snu.edu.in"}

    # 1. Faculty looking up own ticket (901) -> SUCCEEDS
    res_own = handle_local_intent(faculty_user, "#901")
    assert res_own is not None
    assert res_own["matched"] is True
    assert res_own["intent"] == "ticket_lookup"
    assert "Ticket #901" in res_own["message"]
    assert res_own["data"]["id"] == 901

    # 2. Faculty looking up another user's ticket (902) -> ACCESS DENIED
    res_other = handle_local_intent(faculty_user, "#902")
    assert res_other is not None
    assert res_other["matched"] is True
    assert res_other["title"] == "Access Denied"
    assert "permission" in res_other["message"].lower()

    # 3. Assignee looking up assigned ticket (901) -> SUCCEEDS
    res_assigned = handle_local_intent(assignee_user, "ticket #901")
    assert res_assigned is not None
    assert res_assigned["matched"] is True
    assert res_assigned["data"]["id"] == 901

    # 4. Multi-Tenant: Org 2000 user looking up Org 3000 ticket (903) -> ACCESS DENIED
    res_cross_org = handle_local_intent(faculty_user, "#903")
    assert res_cross_org is not None
    assert res_cross_org["matched"] is True
    assert res_cross_org["title"] == "Access Denied"
    assert "different organization" in res_cross_org["message"].lower()

    # 5. Non-existent ticket -> NOT FOUND
    res_missing = handle_local_intent(faculty_user, "#999999")
    assert res_missing is not None
    assert res_missing["matched"] is True
    assert res_missing["title"] == "Ticket Not Found"


def test_assignee_copilot_sla_risk_aggregation():
    """
    Verify Assignee Copilot correctly calculates active load and categorizes
    tickets within 4 hours of the 24h SLA breach.
    """
    assignee_user = {"id": 4, "role": "CA", "org_id": "2000", "email": "ca@sreenidhi.edu.in"}
    res = handle_local_intent(assignee_user, "copilot summary")

    assert res is not None
    assert res["matched"] is True
    assert res["intent"] == "assignee_copilot"

    data = res["data"]
    assert data["active_count"] >= 3

    # Ticket 910 was created 22h ago: 20h <= age < 24h -> Must be in at_risk_tickets
    at_risk_ids = [t["id"] for t in data["at_risk_tickets"]]
    assert 910 in at_risk_ids, f"Ticket 910 (age 22h) not flagged in at_risk: {at_risk_ids}"

    # Ticket 911 was created 28h ago: age >= 24h -> Must be in breached_tickets
    breached_ids = [t["id"] for t in data["breached_tickets"]]
    assert 911 in breached_ids, f"Ticket 911 (age 28h) not flagged in breached: {breached_ids}"

    # Check response text contains alert callouts
    assert "Approaching SLA Breach" in res["message"] or "4 Hours" in res["message"]
    assert "Overdue" in res["message"] or "Breached" in res["message"]


def test_assignee_copilot_non_assignee_guard():
    """Verify non-assignee invoking copilot summary gets a controlled notice."""
    faculty_user = {"id": 2, "role": "FACULTY", "org_id": "2000", "email": "faculty@sreenidhi.edu.in"}
    res = handle_local_intent(faculty_user, "assignee summary")

    assert res is not None
    assert res["matched"] is True
    assert "Assignees/CAs" in res["message"] or "Assignee Copilot" in res["title"]


def test_campus_faqs_fuzzy_matching_and_fallback():
    """
    Verify FAQ fuzzy matching:
    - High-similarity questions (>= 0.80) return FAQ answer.
    - Messy/unstructured issue descriptions return None (triggering Phase 2 AI fallback).
    """
    user = {"id": 2, "role": "FACULTY", "org_id": "2000", "email": "faculty@sreenidhi.edu.in"}

    # 1. Exact or near-exact matches (Confidence >= 0.80)
    res_wifi = handle_local_intent(user, "How do I connect to the campus Wi-Fi network?")
    assert res_wifi is not None
    assert res_wifi["intent"] == "faq"
    assert res_wifi["confidence"] >= 0.80
    assert "SNIST_Campus" in res_wifi["message"]

    res_office = handle_local_intent(user, "Where is the ICT department office located?")
    assert res_office is not None
    assert res_office["intent"] == "faq"
    assert res_office["confidence"] >= 0.80
    assert "Block 1" in res_office["message"] or "Room 102" in res_office["message"]

    res_pwd = handle_local_intent(user, "How do I reset my portal or institutional email password?")
    assert res_pwd is not None
    assert res_pwd["intent"] == "faq"
    assert res_pwd["confidence"] >= 0.80

    # 2. General conversational questions and non-issue messages -> MUST return None (signaling Phase 2 AI fallback)
    messy_inputs = [
        "Someone left an umbrella in the cafeteria yesterday afternoon",
        "Where can I find the academic calendar for next semester?",
        "Can you recommend a good research paper on quantum computing?",
        "What are the library timings on public holidays?",
        "Who is the principal of the institution currently?",
    ]
    for messy in messy_inputs:
        result = handle_local_intent(user, messy)
        assert result is None, f"Messy input '{messy}' incorrectly matched by local router: {result}"


def test_empty_and_invalid_messages_return_none():
    """Verify empty strings, None, or whitespace queries safely return None."""
    user = {"id": 2, "role": "FACULTY", "org_id": "2000"}
    assert handle_local_intent(user, "") is None
    assert handle_local_intent(user, "   ") is None
    assert handle_local_intent(user, None) is None  # type: ignore
    assert handle_local_intent(user, 12345) is None  # type: ignore


def test_general_ticket_phrases_trigger_status_summary():
    """Verify natural language phrases like 'my tickets' and 'ticket status' trigger ticket_list."""
    user = {"id": 2, "role": "FACULTY", "org_id": "2000", "email": "faculty@sreenidhi.edu.in"}
    phrases = ["my tickets", "show my tickets", "what is my ticket status", "check tickets"]
    for phrase in phrases:
        res = handle_local_intent(user, phrase)
        assert res is not None, f"Phrase '{phrase}' failed to match"
        assert res["intent"] == "ticket_list"


def test_hod_and_admin_rbac_rules():
    """Verify HOD and ADMIN tier access rights in chatbot ticket lookups."""
    # Seed HOD for ICT
    hod_ict = {"id": 3, "role": "HOD", "department": "ICT", "org_id": "2000", "email": "hod.ict@sreenidhi.edu.in"}
    # Seed Admin
    admin_user = {"id": 1, "role": "ADMIN", "department": "Administration", "org_id": "2000", "email": "admin@gmail.com"}

    # HOD viewing ICT ticket (901 is ICT) -> SUCCEEDS
    res_hod = handle_local_intent(hod_ict, "#901")
    assert res_hod is not None
    assert res_hod["data"]["id"] == 901

    # Admin viewing any ticket in org_id 2000 -> SUCCEEDS
    res_admin = handle_local_intent(admin_user, "#902")
    assert res_admin is not None
    assert res_admin["data"]["id"] == 902


def test_zero_writes_to_institutional_tables():
    """
    CRITICAL: Verify chatbot router operates entirely in read-only mode and
    never issues mutations to teacher_info or branch_detail.
    """
    faculty_user = {"id": 2, "role": "FACULTY", "org_id": "2000", "email": "faculty@sreenidhi.edu.in"}
    assignee_user = {"id": 4, "role": "CA", "org_id": "2000", "email": "ca@sreenidhi.edu.in"}

    initial_teacher_count = len(GLOBAL_DB_STATE.tables.get("teacher_info", []))
    initial_branch_count = len(GLOBAL_DB_STATE.tables.get("branch_detail", []))

    # Run diverse chatbot intents
    handle_local_intent(faculty_user, "check_status")
    handle_local_intent(faculty_user, "#901")
    handle_local_intent(assignee_user, "assignee_summary")
    handle_local_intent(faculty_user, "wifi_guide")
    handle_local_intent(faculty_user, "Where is the ICT office?")

    # Verify zero mutations occurred
    assert len(GLOBAL_DB_STATE.tables.get("teacher_info", [])) == initial_teacher_count
    assert len(GLOBAL_DB_STATE.tables.get("branch_detail", [])) == initial_branch_count


