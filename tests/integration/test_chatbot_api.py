"""Integration Tests for Unified Chatbot API Endpoint (Phase 3).

Verifies:
1. Unauthenticated requests return 401 Unauthorized.
2. Local intents never invoke generate_ai_response (mock call count == 0).
3. AI ticket drafts reject hallucinated or inactive category_id values safely,
   degrading to form_fallback without auto-inserting any records into the database.
4. Valid ticket drafts return type='ticket_draft' without auto-inserting tickets.
5. Repeated generic queries hit the normalized TTL cache on the second request (0 extra AI calls).
6. Zero writes to read-only institutional tables (teacher_info, branch_detail).
"""
import copy
from unittest.mock import MagicMock, patch
import pytest

from app.api.chatbot import CHATBOT_CACHE
from app.demo_engine import GLOBAL_DB_STATE


@pytest.fixture(autouse=True)
def clean_chatbot_cache_and_state():
    """Ensure clean cache and isolated AI-testing state for each test in test_chatbot_api."""
    CHATBOT_CACHE.clear()
    GLOBAL_DB_STATE.tables["chatbot_issue_templates"] = []
    GLOBAL_DB_STATE.tables["chatbot_query_cache"] = []


class TestChatbotApi:
    """Integration test suite for POST /api/chatbot/message."""

    def test_unauthenticated_request_rejected(self, client):
        """Verify unauthenticated requests return 401 (or 302 redirect)."""
        res = client.post(
            "/api/chatbot/message",
            json={"message": "How do I connect to wifi?"},
            headers={"Accept": "application/json"},
        )
        assert res.status_code in (401, 302)
        if res.status_code == 401:
            data = res.get_json()
            assert "unauthorized" in data.get("error", "").lower() or "log in" in data.get("error", "").lower()

    def test_empty_message_returns_400(self, faculty_client):
        """Verify missing or whitespace message returns HTTP 400 Bad Request."""
        res_empty = faculty_client.post("/api/chatbot/message", json={"message": "   "})
        assert res_empty.status_code == 400
        assert "required" in res_empty.get_json().get("error", "").lower()

        res_none = faculty_client.post("/api/chatbot/message", json={})
        assert res_none.status_code == 400

    def test_local_intents_bypass_ai_completely(self, faculty_client):
        """
        Verify Step 1: Local router intercepts known intents (chips, ticket lookups, FAQs)
        and returns source='local' with exactly 0 calls to generate_ai_response.
        """
        with patch("app.api.chatbot.generate_ai_response") as mock_ai:
            # 1. Quick-action chip
            res_chip = faculty_client.post("/api/chatbot/message", json={"message": "check_status"})
            assert res_chip.status_code == 200
            json_chip = res_chip.get_json()
            assert json_chip["source"] == "local"
            assert "summary" in json_chip["title"].lower() or "tickets" in json_chip["title"].lower()
            mock_ai.assert_not_called()

            # 2. Local FAQ fuzzy match (>= 0.80)
            res_faq = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "How do I connect to the campus Wi-Fi network?"},
            )
            assert res_faq.status_code == 200
            json_faq = res_faq.get_json()
            assert json_faq["source"] == "local"
            assert json_faq["intent"] == "faq"
            assert "SNIST_Campus" in json_faq["message"]
            mock_ai.assert_not_called()

    def test_ai_draft_rejects_hallucinated_category_id(self, faculty_client):
        """
        Verify Step 4: If AI suggests a hallucinated/non-existent category_id (e.g., 99999),
        the API safely degrades to Tier 3 form fallback without crashing.
        """
        hallucinated_draft = {
            "type": "draft_ticket",
            "model_used": "gemini-2.5-flash-lite",
            "ticket": {
                "department": "CSE",
                "category_id": 99999,  # Non-existent category
                "location_block": "Block-I",
                "room_no": "102",
                "title": "Wi-Fi AP Offline",
                "description": "AP-102 is unresponsive",
            },
            "message": "Draft created.",
        }

        GLOBAL_DB_STATE.tables["chatbot_issue_templates"] = []
        with patch("app.api.chatbot.generate_ai_response", return_value=hallucinated_draft) as mock_ai:
            res = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "The access point in Block 1 Room 102 is dead and flashing red lights"},
            )
            assert res.status_code == 200
            data = res.get_json()
            assert data["type"] == "form_fallback"
            assert data["source"] == "ai"
            assert data["action_url"] == "/tickets/create"
            assert "invalid category" in data["message"].lower() or "busy" in data["message"].lower()
            mock_ai.assert_called_once()

    def test_ai_draft_rejects_inactive_category_id(self, faculty_client):
        """
        Verify Step 4: If AI suggests an inactive category (is_active=0),
        the API rejects the draft and degrades safely to form fallback.
        """
        # Explicitly deactivate Category 2 for this test
        for c in GLOBAL_DB_STATE.tables["helpdesk_categories"]:
            if c["id"] == 2:
                c["is_active"] = 0

        inactive_draft = {
            "type": "draft_ticket",
            "model_used": "gemini-2.5-flash-lite",
            "ticket": {
                "department": "CSE",
                "category_id": 2,  # Inactive category
                "location_block": "Block-I",
                "room_no": "204",
                "title": "Projector Lamp Burnout",
                "description": "Projector bulb burnt out during lecture",
            },
            "message": "Draft created.",
        }

        GLOBAL_DB_STATE.tables["chatbot_issue_templates"] = []
        with patch("app.api.chatbot.generate_ai_response", return_value=inactive_draft) as mock_ai:
            res = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "Classroom projector bulb blown in room 204"},
            )
            assert res.status_code == 200
            data = res.get_json()
            assert data["type"] == "form_fallback"
            assert data["action_url"] == "/tickets/create"
            mock_ai.assert_called_once()

    def test_valid_ai_draft_returns_ticket_draft_without_db_insertion(self, faculty_client):
        """
        Verify Step 4: A valid ticket draft returns type='ticket_draft' with normalized
        category and location block, and NEVER auto-inserts into helpdesk_tickets.
        """
        valid_ai_response = {
            "type": "draft_ticket",
            "model_used": "gemini-2.5-flash-lite",
            "ticket": {
                "department": "CSE",
                "category_id": 1,  # Valid active category (Internet)
                "location_block": "block-i",  # Un-normalized block name
                "room_no": "102",
                "title": "Wi-Fi Access Point Offline",
                "description": "AP-102 not broadcasting SSID in Block 1 Room 102",
            },
            "message": "I've drafted a ticket for your issue. Please review and confirm below.",
        }

        initial_ticket_count = len(GLOBAL_DB_STATE.tables["helpdesk_tickets"])

        GLOBAL_DB_STATE.tables["chatbot_issue_templates"] = []
        with patch("app.api.chatbot.generate_ai_response", return_value=valid_ai_response):
            res = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "Wi-Fi access point AP-102 is completely dead in Block 1 Room 102"},
            )
            assert res.status_code == 200
            data = res.get_json()

            assert data["type"] == "ticket_draft"
            assert data["source"] == "ai"
            assert data["model_used"] == "gemini-2.5-flash-lite"
            assert data["action_url"] == "/tickets/create"

            ticket = data["ticket"]
            assert ticket["category_id"] == 1
            assert ticket["category_name"] == "Internet"
            assert ticket["department"] == "CSE"
            assert ticket["location_block"] == "Block-I"
            assert ticket["room_no"] == "102"
            assert ticket["title"] == "Wi-Fi Access Point Offline"

            # CRITICAL INVARIANT: Ticket must NOT be auto-inserted into DB
            assert len(GLOBAL_DB_STATE.tables["helpdesk_tickets"]) == initial_ticket_count

    def test_repeated_generic_queries_hit_ttl_cache(self, faculty_client):
        """
        Verify Step 2: Second execution of an identical or normalized generic question
        hits the 1-hour TTL cache and issues 0 extra Gemini calls.
        """
        generic_ai_response = {
            "type": "text",
            "model_used": "gemini-2.5-flash-lite",
            "message": "The central server room maintenance window is every Saturday from 6 PM to 10 PM.",
            "ticket": None,
        }

        query_1 = "When is the scheduled server maintenance window?"
        query_2 = "when is the scheduled server maintenance window?  "

        with patch("app.api.chatbot.generate_ai_response", return_value=generic_ai_response) as mock_ai:
            # First request -> Cache Miss -> Calls Gemini
            res1 = faculty_client.post("/api/chatbot/message", json={"message": query_1})
            assert res1.status_code == 200
            data1 = res1.get_json()
            assert data1["source"] == "ai"
            assert "maintenance window" in data1["message"]
            assert mock_ai.call_count == 1

            # Second request -> Cache Hit -> Returns cached response with source='cache'
            res2 = faculty_client.post("/api/chatbot/message", json={"message": query_2})
            assert res2.status_code == 200
            data2 = res2.get_json()
            assert data2["source"] == "cache"
            assert data2["message"] == data1["message"]

            # Assert mock AI was NOT called a second time
            assert mock_ai.call_count == 1

    def test_zero_writes_to_institutional_tables(self, faculty_client):
        """
        Verify that POST /api/chatbot/message never issues mutations to
        teacher_info or branch_detail.
        """
        initial_teacher_count = len(GLOBAL_DB_STATE.tables.get("teacher_info", []))
        initial_branch_count = len(GLOBAL_DB_STATE.tables.get("branch_detail", []))

        with patch("app.api.chatbot.generate_ai_response", return_value={"type": "text", "message": "General campus assistance", "ticket": None}):
            faculty_client.post("/api/chatbot/message", json={"message": "How do I check equipment status?"})

        assert len(GLOBAL_DB_STATE.tables.get("teacher_info", [])) == initial_teacher_count
        assert len(GLOBAL_DB_STATE.tables.get("branch_detail", [])) == initial_branch_count

    def test_check_status_as_super_admin_returns_200_and_summary(self, super_admin_client):
        """
        Verify check_status returns HTTP 200 with valid JSON for SUPER_ADMIN,
        including live campus summary metrics and recent open tickets.
        """
        res = super_admin_client.post(
            "/api/chatbot/message",
            json={"message": "check_status"},
            headers={"Accept": "application/json"},
        )
        assert res.status_code == 200
        data = res.get_json()
        assert data["source"] == "local"
        assert data["intent"] == "ticket_list"
        assert "Admin" in data["title"] or "Campus" in data["title"]
        assert "summary" in data["data"]

        summary = data["data"]["summary"]
        for key in ("total", "pending", "in_progress", "on_hold", "resolved", "reopened"):
            assert key in summary
            assert isinstance(summary[key], int)

        recent = data["data"]["recent_tickets"]
        assert isinstance(recent, list)
        assert len(recent) <= 3
        for t in recent:
            assert "id" in t
            assert "title" in t
            assert "status" in t

    def test_check_status_across_all_roles(self, admin_client, hod_client, assignee_client, faculty_client):
        """Verify check_status returns HTTP 200 with valid JSON for ADMIN, HOD, ASSIGNEE, and FACULTY."""
        for client, expected_role in [
            (admin_client, "ADMIN"),
            (hod_client, "HOD"),
            (assignee_client, "ASSIGNEE"),
            (faculty_client, "FACULTY"),
        ]:
            res = client.post(
                "/api/chatbot/message",
                json={"message": "check_status"},
                headers={"Accept": "application/json"},
            )
            assert res.status_code == 200, f"check_status failed for role {expected_role}"
            data = res.get_json()
            assert data["source"] == "local"
            assert data["intent"] == "ticket_list"
            assert isinstance(data["data"]["summary"], dict)
            assert isinstance(data["data"]["recent_tickets"], list)

    def test_recent_tickets_unauthenticated(self, client):
        """Verify unauthenticated GET /api/chatbot/recent-tickets returns 401."""
        res = client.get("/api/chatbot/recent-tickets", headers={"Accept": "application/json"})
        assert res.status_code == 401
        data = res.get_json()
        assert "unauthorized" in data.get("error", "").lower()

    def test_recent_tickets_authenticated(self, super_admin_client, faculty_client):
        """Verify authenticated GET /api/chatbot/recent-tickets returns HTTP 200 with ticket history."""
        # Test Super Admin
        res_sa = super_admin_client.get("/api/chatbot/recent-tickets", headers={"Accept": "application/json"})
        assert res_sa.status_code == 200
        data_sa = res_sa.get_json()
        assert "has_tickets" in data_sa
        assert "tickets" in data_sa
        assert isinstance(data_sa["tickets"], list)

        # Test Faculty
        res_fac = faculty_client.get("/api/chatbot/recent-tickets", headers={"Accept": "application/json"})
        assert res_fac.status_code == 200
        data_fac = res_fac.get_json()
        assert "has_tickets" in data_fac
        assert "tickets" in data_fac
        assert isinstance(data_fac["tickets"], list)

        # If tickets exist, verify required fields
        if data_sa["has_tickets"]:
            t = data_sa["tickets"][0]
            assert "id" in t
            assert "title" in t
            assert "status" in t
            assert "category_name" in t
            assert "view_url" in t

