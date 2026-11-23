import pytest
from app.demo_engine import GLOBAL_DB_STATE


class TestTicketLifecycle:
    """Ticket Lifecycle, State Transitions, Audit Logging, and Notification Resilience Tests."""

    def test_life_01_valid_transitions_and_audit_trail(self, demo_db, assignee_client, notification_spies):
        """LIFE-01: Walk a ticket through PENDING -> IN_PROGRESS -> ON_HOLD -> IN_PROGRESS -> RESOLVED. Assert activity logs & closure notification."""
        user_ca = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 4)

        # Seed ticket assigned to CA 4
        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [{
            "id": 50,
            "title": "Lifecycle Test Ticket",
            "description": "State transition check",
            "category_id": 1,
            "status": "PENDING",
            "created_by": 7,
            "assigned_to": 4,
            "org_id": "2000",
            "location_id": 1,
            "reopen_count": 0,
        }]
        GLOBAL_DB_STATE.tables["helpdesk_ticket_activity"] = []

        # 1. PENDING -> IN_PROGRESS
        demo_db.update_ticket_status(50, actor=user_ca, status="IN_PROGRESS", remarks="Starting work")
        ticket = demo_db.get_ticket(50)
        assert ticket["status"] == "IN_PROGRESS"

        # 2. IN_PROGRESS -> ON_HOLD
        demo_db.update_ticket_status(50, actor=user_ca, status="ON_HOLD", remarks="Waiting for replacement parts")
        ticket = demo_db.get_ticket(50)
        assert ticket["status"] == "ON_HOLD"

        # 3. ON_HOLD -> IN_PROGRESS
        demo_db.update_ticket_status(50, actor=user_ca, status="IN_PROGRESS", remarks="Parts received, resuming")
        ticket = demo_db.get_ticket(50)
        assert ticket["status"] == "IN_PROGRESS"

        # 4. IN_PROGRESS -> RESOLVED
        demo_db.update_ticket_status(50, actor=user_ca, status="RESOLVED", remarks="Repaired successfully")
        ticket = demo_db.get_ticket(50)
        assert ticket["status"] == "RESOLVED"

        # Verify audit activity entries
        activities = demo_db.list_ticket_activity(50)
        assert len(activities) >= 4, f"Expected at least 4 status transitions in audit log, got {len(activities)}"

        # Verify closure notification spy recorded the resolution event
        closure_sms = [c for c in notification_spies.sms_calls if c["function"] == "send_closure_sms"]
        closure_email = [c for c in notification_spies.email_calls if c["function"] == "send_closure_email"]
        assert len(closure_sms) > 0 or len(closure_email) > 0, "Closure notification must be triggered on ticket resolution"

    def test_life_02_unauthorized_mutation(self, demo_db, faculty_client):
        """LIFE-02: FACULTY attempting to change status or reassign a ticket returns 403 Forbidden / raises PermissionError."""
        faculty_user = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 7)

        # Seed ticket assigned to CA 4
        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [{
            "id": 51,
            "title": "Faculty Mutation Ticket",
            "description": "Attempt unauthorized change",
            "category_id": 1,
            "status": "PENDING",
            "created_by": 23,  # another faculty
            "assigned_to": 4,
            "org_id": "2000",
        }]

        # 1. Service layer direct check
        with pytest.raises(PermissionError) as exc_info:
            demo_db.update_ticket_status(51, actor=faculty_user, status="RESOLVED", remarks="Unauthorized resolution")
        assert "only the assigned assignee" in str(exc_info.value).lower() or "permission" in str(exc_info.value).lower()

        # 2. HTTP route check
        res = faculty_client.post("/tickets/51/status", json={"status": "RESOLVED", "remarks": "Unauthorized HTTP"})
        assert res.status_code == 403

    def test_life_03_reopen_logic(self, demo_db, notification_spies):
        """LIFE-03: Reopening a RESOLVED ticket sets REOPENED, increments reopen_count, logs audit, and notifies CA."""
        creator_user = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 7)

        # Seed RESOLVED ticket
        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [{
            "id": 52,
            "title": "Reopen Ticket Test",
            "description": "Issue recurred",
            "category_id": 1,
            "status": "RESOLVED",
            "created_by": 7,
            "created_by_email": creator_user["email"],
            "assigned_to": 4,
            "assigned_to_email": "ca@gmail.com",
            "org_id": "2000",
            "reopen_count": 0,
        }]
        GLOBAL_DB_STATE.tables["helpdesk_ticket_activity"] = []

        # 1. Creator reopens the resolved ticket
        demo_db.update_ticket_status(52, actor=creator_user, status="REOPENED", remarks="Issue not fully fixed")
        ticket = demo_db.get_ticket(52)
        assert ticket["status"] == "REOPENED"
        assert ticket["reopen_count"] == 1

        # Check activity entry and audit event
        activities = demo_db.list_ticket_activity(52)
        reopen_activities = [a for a in activities if a.get("to_status") == "REOPENED"]
        assert len(reopen_activities) > 0, "Ticket activity must record to_status=REOPENED"

        audit_events = [e for e in GLOBAL_DB_STATE.tables["helpdesk_audit_events"] if e.get("event_type") == "TICKET_REOPENED"]
        assert len(audit_events) > 0, "Audit events must record TICKET_REOPENED"

        # Check allocation notification dispatched to CA
        ca_notifications = [c for c in notification_spies.email_calls if c["function"] == "send_allocation_email"]
        assert len(ca_notifications) > 0, "Reopening ticket must notify the assigned CA"

        # 2. Attempting to reopen a ticket that is already PENDING/IN_PROGRESS must be rejected
        ticket["status"] = "PENDING"
        with pytest.raises(ValueError) as exc_info:
            demo_db.update_ticket_status(52, actor=creator_user, status="REOPENED", remarks="Illegal reopen of PENDING")
        assert "invalid" in str(exc_info.value).lower() or "transition" in str(exc_info.value).lower()

    def test_life_04_invalid_state_transitions(self, demo_db):
        """LIFE-04: Attempt illegal jumps (RESOLVED -> ON_HOLD or invalid strings) and assert rejection."""
        user_ca = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 4)

        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [{
            "id": 53,
            "title": "Illegal Transition Ticket",
            "description": "Test",
            "category_id": 1,
            "status": "RESOLVED",
            "created_by": 7,
            "assigned_to": 4,
            "org_id": "2000",
        }]

        # 1. Illegal jump: RESOLVED -> ON_HOLD directly (without reopening)
        with pytest.raises(ValueError) as exc_info:
            demo_db.update_ticket_status(53, actor=user_ca, status="ON_HOLD", remarks="Illegal jump")
        assert "invalid status transition" in str(exc_info.value).lower()

        # 2. Invalid status string
        with pytest.raises(ValueError) as exc_info2:
            demo_db.update_ticket_status(53, actor=user_ca, status="BOGUS_STATUS", remarks="Invalid status")
        assert "invalid" in str(exc_info2.value).lower()

    def test_life_05_notification_failure_resilience(self, demo_db, notification_spies):
        """LIFE-05: Notification gateway timeout/500 does NOT crash ticket creation or resolution (database commits cleanly)."""
        user_ca = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 4)

        # Simulate total notification gateway failure
        notification_spies.simulate_failure(TimeoutError("SMS/Email provider unreachable (500/timeout)"))

        # 1. Ticket creation must succeed despite notification failure
        ticket_id = demo_db.create_ticket(
            title="Resilience Ticket",
            description="Created during gateway outage",
            category_id=1,
            created_by=7,
            org_id="2000",
            block="Block 1",
        )
        assert ticket_id is not None
        ticket = demo_db.get_ticket(ticket_id)
        assert ticket is not None
        assert ticket["title"] == "Resilience Ticket"

        # 2. Ticket resolution must succeed despite notification failure
        demo_db.update_ticket_status(ticket_id, actor=user_ca, status="RESOLVED", remarks="Resolved safely during outage")
        resolved_ticket = demo_db.get_ticket(ticket_id)
        assert resolved_ticket["status"] == "RESOLVED"

    def test_life_06_location_and_room_database_resolution(self, demo_db, faculty_client):
        """LIFE-06: Ticket creation with location_id or block/room properly resolves and populates database location."""
        # Seed test locations
        GLOBAL_DB_STATE.tables["location"] = [
            {"id": 1, "block": "Academic Block 1", "floor": "1st Floor", "room_no": "1202", "name": "EDC Lab", "org_id": "2000"},
            {"id": 2, "block": "Academic Block 1", "floor": "1st Floor", "room_no": "1203", "name": "Classroom", "org_id": "2000"},
            {"id": 3, "block": "Admin Block", "floor": "Ground Floor", "room_no": "G01", "name": "Principal Office", "org_id": "2000"},
        ]

        # 1. Create with location_id
        t1_id = demo_db.create_ticket(
            title="Light issue in EDC Lab",
            description="Tube light flickering",
            category_id=1,
            created_by=7,
            org_id="2000",
            location_id=1,
            block="Academic Block 1"
        )
        t1 = demo_db.get_ticket(t1_id)
        assert t1["location_id"] == 1
        assert t1["location_block"] == "Academic Block 1"
        assert t1["location_room_no"] == "1202"

        # 2. Create with description containing Location: 1st year block (auto-resolves to Academic Block 1)
        t2_id = demo_db.create_ticket(
            title="Fan not working",
            description="Speed regulator stuck\nLocation: 1st year block - Room 1203",
            category_id=1,
            created_by=7,
            org_id="2000"
        )
        t2 = demo_db.get_ticket(t2_id)
        assert t2["location_id"] == 2
        assert t2["location_block"] == "Academic Block 1"
        assert t2["location_room_no"] == "1203"

