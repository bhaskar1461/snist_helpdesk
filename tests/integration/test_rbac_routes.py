import pytest
from app.demo_engine import GLOBAL_DB_STATE


class TestRbacRoutes:
    """Multi-Tenant & RBAC Security Route Tests."""

    def test_auth_01_faculty_and_assignee_blocked_from_admin_endpoints(self, faculty_client, assignee_client):
        """AUTH-01: Verify FACULTY and ASSIGNEE receive 403 or unauthorized redirect on admin routes."""
        restricted_paths = [
            "/management/category-management",
            "/user-management",
            "/hod/ca-assignments",
            "/super-admin/locations",
        ]

        # 1. Faculty checks
        for path in restricted_paths:
            # Browser GET request should redirect away to dashboard
            res = faculty_client.get(path, follow_redirects=False)
            assert res.status_code in (302, 403), f"Faculty should be blocked from {path}"

            # API / JSON request must return 403 Forbidden
            res_json = faculty_client.get(path, headers={"Accept": "application/json"})
            assert res_json.status_code == 403, f"Faculty JSON request to {path} must return 403"

        # 2. Assignee checks
        for path in restricted_paths:
            res = assignee_client.get(path, follow_redirects=False)
            assert res.status_code in (302, 403), f"Assignee should be blocked from {path}"

            res_json = assignee_client.get(path, headers={"Accept": "application/json"})
            assert res_json.status_code == 403, f"Assignee JSON request to {path} must return 403"

    def test_auth_01_hod_and_admin_tier_permissions(self, hod_client, admin_client, super_admin_client):
        """AUTH-01: Verify HOD, ADMIN, and SUPER_ADMIN access matches their permitted tier."""
        # HOD can access CA assignments and ticket management
        res_hod_ca = hod_client.get("/hod/ca-assignments")
        assert res_hod_ca.status_code == 200

        res_hod_mgmt = hod_client.get("/hod/ticket-management")
        assert res_hod_mgmt.status_code == 200

        # HOD cannot access super-admin locations
        res_hod_loc = hod_client.get("/super-admin/locations", headers={"Accept": "application/json"})
        assert res_hod_loc.status_code == 403

        # ADMIN can access categories and users
        res_admin_cat = admin_client.get("/management/category-management")
        assert res_admin_cat.status_code == 200

        res_admin_users = admin_client.get("/user-management")
        assert res_admin_users.status_code == 200

        # SUPER_ADMIN can access locations
        res_super_loc = super_admin_client.get("/super-admin/locations")
        assert res_super_loc.status_code == 200

    def test_auth_03_ticket_queue_isolation(self, demo_db):
        """AUTH-03: Verify ASSIGNEE only sees assigned tickets in 'assigned' scope and own tickets in 'own' scope."""
        # User 4 (Assignee CSE), User 5 (Assignee Facilities), User 7 (Faculty)
        user_4 = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 4)

        # Clear and seed tickets
        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [
            # Ticket 101: Created by User 4, Assigned to User 5
            {"id": 101, "title": "T101 Own", "description": "d", "category_id": 3, "status": "PENDING", "created_by": 4, "assigned_to": 5, "org_id": "2000"},
            # Ticket 102: Created by User 7, Assigned to User 4
            {"id": 102, "title": "T102 Assigned", "description": "d", "category_id": 1, "status": "PENDING", "created_by": 7, "assigned_to": 4, "org_id": "2000"},
            # Ticket 103: Created by User 7, Assigned to User 5
            {"id": 103, "title": "T103 Other", "description": "d", "category_id": 3, "status": "PENDING", "created_by": 7, "assigned_to": 5, "org_id": "2000"},
        ]

        # 1. Assigned queue: MUST only contain Ticket 102
        assigned_tickets = demo_db.list_tickets(user_4, scope="assigned")
        assigned_ids = [t["id"] for t in assigned_tickets]
        assert 102 in assigned_ids, "Assigned ticket must be present"
        assert 101 not in assigned_ids, "Own ticket created by CA must not leak into assigned queue"
        assert 103 not in assigned_ids, "Tickets assigned to other CAs must not be visible"

        # 2. My Tickets (own) queue: MUST only contain Ticket 101
        own_tickets = demo_db.list_tickets(user_4, scope="own")
        own_ids = [t["id"] for t in own_tickets]
        assert 101 in own_ids, "Own ticket must be present in My Tickets queue"
        assert 102 not in own_ids, "Assigned ticket must not leak into My Tickets queue"
        assert 103 not in own_ids, "Other tickets must not leak into My Tickets queue"

    def test_tenant_01_cross_org_isolation(self, faculty_client, assignee_client, admin_client, demo_db):
        """TENANT-01: User from org_1 attempting to view, update, comment, or reassign an org_2 ticket MUST receive 403/404."""
        # Seed Ticket 99 belonging to Org 3000 (SNU)
        GLOBAL_DB_STATE.tables["helpdesk_tickets"].append({
            "id": 99,
            "title": "SNU Cross Org Ticket",
            "description": "Cross tenant test",
            "category_id": 100,
            "status": "PENDING",
            "created_by": 807,
            "assigned_to": 804,
            "org_id": "3000",
            "location_id": 1,
        })

        # 1. View cross-org ticket
        res_view = faculty_client.get("/tickets/99")
        assert res_view.status_code == 403, "Faculty from org 2000 viewing org 3000 ticket must receive 403"

        res_view_admin = admin_client.get("/tickets/99")
        assert res_view_admin.status_code == 403, "Admin from org 2000 viewing org 3000 ticket must receive 403"

        # 2. Update status cross-org
        res_update = assignee_client.post(
            "/tickets/99/status",
            json={"status": "IN_PROGRESS", "remarks": "Malicious update"},
        )
        assert res_update.status_code == 403, "Assignee from org 2000 updating org 3000 ticket must receive 403"

        # 3. Add note cross-org
        res_note = assignee_client.post(
            "/tickets/99/notes",
            data={"note": "Unauthorized note", "is_internal": "1"},
        )
        assert res_note.status_code == 403, "Adding note to org 3000 ticket by org 2000 user must return 403"

        # 4. Reopen cross-org
        res_reopen = faculty_client.post(
            "/tickets/99/reopen",
            data={"remarks": "Unauthorized reopen"},
        )
        assert res_reopen.status_code == 403, "Reopening org 3000 ticket by org 2000 user must return 403"

        # 5. Service layer reassignment cross-org check
        admin_user = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 2)
        with pytest.raises(PermissionError) as exc_info:
            demo_db.reassign_tickets(
                ticket_ids=[99],
                source_ca_id=804,
                target_ca_id=4,
                actor=admin_user,
                remarks="Illegal cross-org transfer",
            )
        assert "different organization" in str(exc_info.value).lower()
