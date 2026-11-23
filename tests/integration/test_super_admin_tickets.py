"""Integration Tests for Super Admin Tickets and Dashboard Routes."""
import pytest
from app.demo_engine import GLOBAL_DB_STATE


class TestSuperAdminRoutes:
    """Verifies that Super Admin routes render correctly without 500 crashes."""

    def test_super_admin_my_tickets_returns_200(self, super_admin_client, app):
        """Verify GET /super-admin/my-tickets returns HTTP 200 with rendered table."""
        app.config["PROPAGATE_EXCEPTIONS"] = True
        resp = super_admin_client.get("/super-admin/my-tickets")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "My Tickets" in html or "Submitted Tickets" in html
        assert "table" in html

    def test_super_admin_dashboard_returns_200(self, super_admin_client, app):
        """Verify GET /super-admin/dashboard returns HTTP 200."""
        app.config["PROPAGATE_EXCEPTIONS"] = True
        resp = super_admin_client.get("/super-admin/dashboard")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Dashboard" in html or "Overview" in html or "Tickets" in html

    def test_super_admin_chatbot_message_returns_200(self, super_admin_client):
        """Verify POST /api/chatbot/message with check_status returns HTTP 200 for SUPER_ADMIN."""
        resp = super_admin_client.post(
            "/api/chatbot/message",
            json={"message": "check_status"},
            headers={"Accept": "application/json"},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["source"] == "local"
        assert data["intent"] == "ticket_list"
        assert "summary" in data["data"]

    def test_super_admin_my_tickets_handles_none_org_id(self, app):
        """Verify /super-admin/my-tickets succeeds even if org_id is None in session."""
        app.config["PROPAGATE_EXCEPTIONS"] = True
        client = app.test_client()
        admin_user = next(
            (u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u.get("role") == "SUPER_ADMIN"),
            None,
        )
        assert admin_user is not None

        with client.session_transaction() as sess:
            sess["user_id"] = admin_user["id"]
            sess["user_name"] = admin_user["name"]
            sess["email"] = admin_user["email"]
            sess["role"] = admin_user["role"]
            sess["department"] = admin_user.get("department", "Administration")
            sess["org_id"] = None  # Explicitly None to test resilience

        resp = client.get("/super-admin/my-tickets")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "My Tickets" in html or "Submitted Tickets" in html
