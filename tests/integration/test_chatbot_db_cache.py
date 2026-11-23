"""Integration Tests for Chatbot Database-Backed Local Issue Templates & Cache Layer.

Verifies:
1. Common campus issues ('light is not working', 'projector in Block 4 Room 204 is flickering')
   resolve locally via chatbot_issue_templates with 0 Gemini calls, returning source='local_db'.
2. Location extraction regex accurately parses block ('Block 4') and room ('204').
3. Generic queries hitting Gemini AI auto-save to chatbot_query_cache and serve request 2
   directly from the database with 0 additional Gemini calls (source='db_cache').
4. Form fallback errors and ticket status lookups are never saved to the DB query cache.
5. Strict safety rule: zero mutations to institutional tables (teacher_info, branch_detail).
"""
import copy
from unittest.mock import MagicMock, patch
import pytest

from app.api.chatbot import CHATBOT_CACHE
from app.demo_engine import GLOBAL_DB_STATE


@pytest.fixture(autouse=True)
def clean_chatbot_cache_and_state():
    """Ensure clean in-memory cache and reset DB state for each test."""
    CHATBOT_CACHE.clear()
    GLOBAL_DB_STATE.reset()


class TestChatbotDbCacheAndTemplates:
    """Integration test suite for Database-Backed Local Templates and Query Cache."""

    def test_light_not_working_returns_ticket_draft_local_db(self, faculty_client):
        """
        Verify 'light is not working' matches the Facilities electrical template,
        extracts blank/editable location, and returns type='ticket_draft' with source='local_db'
        and exactly 0 Gemini AI calls.
        """
        with patch("app.api.chatbot.generate_ai_response") as mock_ai:
            res = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "light is not working"},
            )
            assert res.status_code == 200
            data = res.get_json()

            # Must resolve with 0 Gemini AI calls
            assert mock_ai.call_count == 0

            # Must return ticket draft with local_db source and needs_location=True
            assert data["type"] == "ticket_draft"
            assert data["source"] == "local_db"
            assert data["action_url"] == "/tickets/create"
            assert data.get("needs_location") is True
            assert "Location Required" in data.get("message", "")
            assert len(data.get("valid_blocks", [])) > 0

            ticket = data.get("ticket") or {}
            assert ticket.get("department") in ("Facilities", "Maintenance")
            assert "light" in ticket.get("title", "").lower() or "electrical" in ticket.get("title", "").lower()
            assert ticket.get("category_id") is not None
            assert ticket.get("location_block") == ""
            assert ticket.get("room_no") == ""

    def test_projector_in_block_room_extracts_location(self, faculty_client):
        """
        Verify 'projector in Block 4 Room 204 is flickering' matches the ICT projector template,
        extracts location_block='Block 4' and room_no='204', and returns type='ticket_draft'
        with source='local_db', needs_location=False, and 0 Gemini AI calls.
        """
        with patch("app.api.chatbot.generate_ai_response") as mock_ai:
            res = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "projector in Block 4 Room 204 is flickering"},
            )
            assert res.status_code == 200
            data = res.get_json()

            assert mock_ai.call_count == 0
            assert data["type"] == "ticket_draft"
            assert data["source"] == "local_db"
            assert data.get("needs_location") is False

            ticket = data.get("ticket") or {}
            assert ticket.get("location_block") == "Block 4"
            assert ticket.get("room_no") == "204"
            assert "projector" in ticket.get("title", "").lower()
            assert ticket.get("category_id") is not None

    def test_fan_and_ac_issue_templates(self, faculty_client):
        """Verify additional common campus issues resolve locally with 0 AI calls."""
        with patch("app.api.chatbot.generate_ai_response") as mock_ai:
            # 1. Fan issue
            res_fan = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "ceiling fan not working in Room 105"},
            )
            assert res_fan.status_code == 200
            data_fan = res_fan.get_json()
            assert mock_ai.call_count == 0
            assert data_fan["type"] == "ticket_draft"
            assert data_fan["source"] == "local_db"
            assert data_fan["ticket"]["room_no"] == "105"

            # 2. AC issue
            res_ac = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "AC not cooling and water leaking in Admin Block"},
            )
            assert res_ac.status_code == 200
            data_ac = res_ac.get_json()
            assert mock_ai.call_count == 0
            assert data_ac["type"] == "ticket_draft"
            assert data_ac["source"] == "local_db"
            assert "Admin Block" in data_ac["ticket"]["location_block"]

    def test_mocked_gemini_response_saved_and_served_from_db_cache(self, faculty_client):
        """
        Verify:
        Request 1: Generic query misses local templates, invokes Gemini, and auto-saves to DB cache.
        Request 2: Identical normalized query serves from DB cache with source='db_cache' (or 'cache')
                   and exactly 0 additional Gemini calls.
        """
        query = "What is the procedure for obtaining a campus vehicle parking permit?"

        mock_gemini_resp = {
            "type": "text",
            "message": "To obtain a campus parking permit, please visit the Administration Office.",
            "model_used": "gemini-3.1-flash-lite",
            "ticket": None,
        }

        with patch("app.api.chatbot.generate_ai_response", return_value=mock_gemini_resp) as mock_ai:
            # ── Request 1: Must hit Gemini and succeed
            res1 = faculty_client.post("/api/chatbot/message", json={"message": query})
            assert res1.status_code == 200
            data1 = res1.get_json()
            assert data1["type"] == "text"
            assert data1["source"] == "ai"
            assert mock_ai.call_count == 1

            # Verify saved into chatbot_query_cache table
            cache_rows = GLOBAL_DB_STATE.tables.get("chatbot_query_cache", [])
            assert len(cache_rows) >= 1
            cached_entry = next(
                (r for r in cache_rows if "parking permit" in r.get("normalized_query", "")),
                None,
            )
            assert cached_entry is not None
            assert cached_entry["hit_count"] >= 1

            # Clear memory cache to force testing DB cache layer directly
            CHATBOT_CACHE.clear()

            # ── Request 2: Must be served from DB cache with 0 extra AI calls
            res2 = faculty_client.post("/api/chatbot/message", json={"message": query.upper()})
            assert res2.status_code == 200
            data2 = res2.get_json()
            assert data2["type"] == "text"
            assert data2["source"] in ("db_cache", "cache")
            assert mock_ai.call_count == 1  # 0 additional AI calls!

    def test_form_fallback_never_cached(self, faculty_client):
        """Verify that Gemini form_fallback errors are NEVER saved to chatbot_query_cache."""
        fallback_resp = {
            "type": "form_fallback",
            "message": "AI assistant is currently busy. You can submit your ticket directly below.",
            "action_url": "/tickets/create",
        }

        with patch("app.api.chatbot.generate_ai_response", return_value=fallback_resp):
            res = faculty_client.post(
                "/api/chatbot/message",
                json={"message": "Unresolvable random issue query xyz123"},
            )
            assert res.status_code == 200
            data = res.get_json()
            assert data["type"] == "form_fallback"

            # Verify NOT in chatbot_query_cache
            cache_rows = GLOBAL_DB_STATE.tables.get("chatbot_query_cache", [])
            matching = [r for r in cache_rows if "xyz123" in r.get("normalized_query", "")]
            assert len(matching) == 0

    def test_zero_writes_to_institutional_tables(self, faculty_client):
        """Strict safety invariant: institutional tables must never be mutated."""
        orig_teachers = copy.deepcopy(GLOBAL_DB_STATE.tables.get("teacher_info", []))
        orig_branches = copy.deepcopy(GLOBAL_DB_STATE.tables.get("branch_detail", []))

        faculty_client.post("/api/chatbot/message", json={"message": "light is not working"})
        faculty_client.post("/api/chatbot/message", json={"message": "projector in Block 4 Room 204 is flickering"})

        assert len(GLOBAL_DB_STATE.tables.get("teacher_info", [])) == len(orig_teachers)
        assert len(GLOBAL_DB_STATE.tables.get("branch_detail", [])) == len(orig_branches)

    def test_location_required_conversational_followup(self, faculty_client):
        """
        Verify conversational flow:
        Step 1: User says 'light is not working' -> bot requires location (needs_location=True).
        Step 2: User responds 'Block 4 Room 204' -> bot merges location into pending draft (needs_location=False).
        """
        with patch("app.api.chatbot.generate_ai_response") as mock_ai:
            # Turn 1: Issue report without location
            res1 = faculty_client.post("/api/chatbot/message", json={"message": "light is not working"})
            assert res1.status_code == 200
            data1 = res1.get_json()
            assert data1["type"] == "ticket_draft"
            assert data1["needs_location"] is True
            assert mock_ai.call_count == 0

            # Turn 2: User specifies location in chat
            res2 = faculty_client.post("/api/chatbot/message", json={"message": "Block 4 Room 204"})
            assert res2.status_code == 200
            data2 = res2.get_json()
            assert data2["type"] == "ticket_draft"
            assert data2["needs_location"] is False
            ticket = data2["ticket"]
            assert ticket["location_block"] == "Block 4"
            assert ticket["room_no"] == "204"
            assert mock_ai.call_count == 0
