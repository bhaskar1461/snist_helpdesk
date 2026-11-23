from datetime import datetime, timedelta
import pytest
from app.demo_engine import GLOBAL_DB_STATE


class TestSlaEscalation:
    """SLA Escalation Engine Unit Tests."""

    def test_sla_01_24h_breach_detection(self, demo_db):
        """SLA-01: Ticket created 23h 59m ago is NOT flagged. Ticket created 24h 01m ago IS flagged."""
        now = datetime.now()
        t_23h59 = (now - timedelta(hours=23, minutes=59)).strftime("%Y-%m-%d %H:%M:%S")
        t_24h01 = (now - timedelta(hours=24, minutes=1)).strftime("%Y-%m-%d %H:%M:%S")

        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [
            # Ticket 701: Not overdue yet (23h 59m)
            {
                "id": 701, "title": "Almost Overdue", "description": "d", "category_id": 1,
                "status": "PENDING", "created_by": 7, "assigned_to": 4, "org_id": "2000",
                "created_at": t_23h59
            },
            # Ticket 702: Overdue (24h 01m)
            {
                "id": 702, "title": "Overdue Ticket", "description": "d", "category_id": 1,
                "status": "PENDING", "created_by": 7, "assigned_to": 4, "org_id": "2000",
                "created_at": t_24h01
            },
        ]
        GLOBAL_DB_STATE.tables["helpdesk_audit_events"] = []

        escalated_ids = demo_db.check_and_escalate_tickets()
        assert 701 not in escalated_ids, "Ticket at 23h 59m must NOT breach SLA"
        assert 702 in escalated_ids, "Ticket at 24h 01m MUST be detected and escalated"

    def test_sla_02_on_hold_and_resolved_pause(self, demo_db):
        """SLA-02: Tickets in RESOLVED or ON_HOLD after 25+ hours do NOT trigger SLA breach escalation."""
        now = datetime.now()
        t_30h = (now - timedelta(hours=30)).strftime("%Y-%m-%d %H:%M:%S")

        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [
            # Ticket 703: 30 hours old, but RESOLVED
            {
                "id": 703, "title": "Resolved Ticket Old", "description": "d", "category_id": 1,
                "status": "RESOLVED", "created_by": 7, "assigned_to": 4, "org_id": "2000",
                "created_at": t_30h
            },
            # Ticket 704: 30 hours old, but ON_HOLD (SLA paused)
            {
                "id": 704, "title": "On Hold Ticket Old", "description": "d", "category_id": 1,
                "status": "ON_HOLD", "created_by": 7, "assigned_to": 4, "org_id": "2000",
                "created_at": t_30h
            },
        ]
        GLOBAL_DB_STATE.tables["helpdesk_audit_events"] = []

        escalated_ids = demo_db.check_and_escalate_tickets()
        assert 703 not in escalated_ids, "Resolved tickets must never be escalated"
        assert 704 not in escalated_ids, "On-hold tickets (SLA paused) must not trigger active breach escalation"

    def test_sla_03_idempotent_escalation(self, demo_db):
        """SLA-03: Running the SLA escalation scan multiple times on the same breached ticket does NOT duplicate alerts."""
        now = datetime.now()
        t_48h = (now - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S")

        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [
            {
                "id": 705, "title": "Old Breached Ticket", "description": "d", "category_id": 1,
                "status": "IN_PROGRESS", "created_by": 7, "assigned_to": 4, "org_id": "2000",
                "created_at": t_48h
            }
        ]
        GLOBAL_DB_STATE.tables["helpdesk_audit_events"] = []

        # Run 1
        escalated_first = demo_db.check_and_escalate_tickets()
        assert 705 in escalated_first, "First run must escalate the breached ticket"

        # Check audit event was written
        events_run1 = [e for e in GLOBAL_DB_STATE.tables["helpdesk_audit_events"] if e.get("target_id") == 705]
        assert len(events_run1) == 1, "Exactly one SLA audit event must be logged"

        # Run 2 immediately
        escalated_second = demo_db.check_and_escalate_tickets()
        assert 705 not in escalated_second, "Second run must be idempotent and not re-escalate"

        # Events count must still be 1
        events_run2 = [e for e in GLOBAL_DB_STATE.tables["helpdesk_audit_events"] if e.get("target_id") == 705]
        assert len(events_run2) == 1, "Audit event must not be duplicated"
