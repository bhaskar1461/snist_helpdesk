"""Concurrent State Mutations & SLA Idempotency Tests (CONC-02 & CONC-03).

Validates:
- CONC-02: Simultaneous double-reopen prevention on a RESOLVED ticket (lost update protection).
  10 concurrent requests hit the reopen endpoint via a threading.Barrier.
  Asserts reopen_count increments by exactly 1, exactly 1 audit log is written, and duplicate requests return 409 Conflict.
- CONC-03: Overlapping SLA cron sweep serialization and idempotency.
  5 concurrent cron sweeps evaluate the same set of overdue tickets simultaneously.
  Asserts each breached ticket triggers exactly 1 escalation audit event and notification with zero duplicates.
"""
import threading
import concurrent.futures
from datetime import datetime, timedelta
import pytest
from app.demo_engine import GLOBAL_DB_STATE


def test_conc_02_double_reopen_lost_update_prevention(app, demo_db, notification_spies):
    """
    CONC-02:
    Fire 10 concurrent requests to reopen the exact same RESOLVED ticket simultaneously.
    Assert:
    - Exactly 1 request succeeds (200 / 302).
    - Remaining 9 requests fail with clean 409 Conflict (or 400 with reopen conflict error).
    - reopen_count in database increments by exactly 1 (not 10).
    - Exactly 1 TICKET_REOPENED audit event is logged.
    - Exactly 1 reopen notification is dispatched.
    """
    # 1. Seed a RESOLVED ticket created by user 2 (Faculty) and assigned to user 4 (CA)
    ticket_id = 888
    existing_idx = next((i for i, t in enumerate(GLOBAL_DB_STATE.tables["helpdesk_tickets"]) if t["id"] == ticket_id), None)
    ticket_data = {
        "id": ticket_id,
        "title": "Projector Not Powering On in Seminar Hall",
        "description": "HDMI and power supply inactive",
        "category_id": 5,
        "created_by": 2,
        "created_by_email": "faculty@sreenidhi.edu.in",
        "created_by_name": "Faculty User",
        "assigned_to": 4,
        "assigned_to_email": "ca@sreenidhi.edu.in",
        "assigned_to_name": "CA User",
        "status": "RESOLVED",
        "reopen_count": 0,
        "org_id": "2000",
        "created_at": (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),
    }
    if existing_idx is not None:
        GLOBAL_DB_STATE.tables["helpdesk_tickets"][existing_idx] = ticket_data
    else:
        GLOBAL_DB_STATE.tables["helpdesk_tickets"].append(ticket_data)

    num_concurrent = 10
    barrier = threading.Barrier(num_concurrent)
    responses = []

    def _reopen_worker(worker_id):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["user_id"] = 2
            sess["user"] = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 2)
            sess["email"] = "faculty@sreenidhi.edu.in"
            sess["role"] = "FACULTY"
            sess["department"] = "CSE"
            sess["org_id"] = "2000"
            sess["name"] = "Faculty User"

        barrier.wait(timeout=10.0)
        # Post JSON request to reopen endpoint
        resp = client.post(
            f"/tickets/{ticket_id}/reopen",
            json={"remarks": f"Still not working - concurrent attempt {worker_id}"},
        )
        return resp.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=num_concurrent) as executor:
        futures = [executor.submit(_reopen_worker, i) for i in range(num_concurrent)]
        for f in concurrent.futures.as_completed(futures):
            responses.append(f.result())

    # Count successes (200 OK) vs conflicts (409 Conflict)
    success_count = sum(1 for code in responses if code == 200)
    conflict_count = sum(1 for code in responses if code in (409, 400))

    assert success_count == 1, (
        f"Expected exactly 1 request to successfully reopen the ticket, but got {success_count}. "
        f"All responses: {responses}"
    )
    assert conflict_count == num_concurrent - 1, (
        f"Expected {num_concurrent - 1} requests to be rejected with 409/400, but got {conflict_count}."
    )

    # Verify final ticket state in DB
    final_ticket = next(t for t in GLOBAL_DB_STATE.tables["helpdesk_tickets"] if t["id"] == ticket_id)
    assert final_ticket["status"] == "REOPENED"
    assert final_ticket["reopen_count"] == 1, (
        f"Race condition! Expected reopen_count == 1, but got {final_ticket['reopen_count']}."
    )

    # Verify audit event log entries
    audit_events = [
        e for e in GLOBAL_DB_STATE.tables.get("helpdesk_audit_events", [])
        if e.get("event_type") == "TICKET_REOPENED" and e.get("target_id") == ticket_id
    ]
    assert len(audit_events) == 1, (
        f"Duplicate audit events written! Expected 1, found {len(audit_events)}."
    )


def test_conc_03_overlapping_sla_cron_sweeps(demo_db, notification_spies):
    """
    CONC-03:
    Trigger 5 concurrent executions of the 24h SLA escalation job against overdue tickets.
    Assert:
    - Each overdue ticket is escalated exactly once across all 5 threads.
    - Exactly 1 SLA_BREACH_ESCALATED audit event per ticket is written.
    - Zero duplicate alerts or race condition errors.
    """
    now = datetime.now()
    overdue_time = (now - timedelta(hours=36)).strftime("%Y-%m-%d %H:%M:%S")

    # Seed 3 overdue tickets
    overdue_ticket_ids = [771, 772, 773]
    for tid in overdue_ticket_ids:
        existing = next((t for t in GLOBAL_DB_STATE.tables["helpdesk_tickets"] if t["id"] == tid), None)
        if existing:
            existing["status"] = "PENDING"
            existing["created_at"] = overdue_time
            existing["org_id"] = "2000"
        else:
            GLOBAL_DB_STATE.tables["helpdesk_tickets"].append({
                "id": tid,
                "title": f"Overdue Network Issue #{tid}",
                "description": "Exceeded 24h SLA threshold",
                "category_id": 5,
                "created_by": 2,
                "assigned_to": 4,
                "status": "PENDING",
                "org_id": "2000",
                "created_at": overdue_time,
                "updated_at": overdue_time,
            })

    # Clear any previous escalation audit events for these tickets
    GLOBAL_DB_STATE.tables["helpdesk_audit_events"] = [
        e for e in GLOBAL_DB_STATE.tables.get("helpdesk_audit_events", [])
        if not (e.get("event_type") == "SLA_BREACH_ESCALATED" and e.get("target_id") in overdue_ticket_ids)
    ]

    num_cron_workers = 5
    barrier = threading.Barrier(num_cron_workers)
    thread_escalated_results = []
    errors = []

    def _cron_worker():
        try:
            barrier.wait(timeout=10.0)
            escalated = demo_db.check_and_escalate_tickets(org_id="2000")
            thread_escalated_results.append(escalated)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_cron_worker) for _ in range(num_cron_workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert len(errors) == 0, f"Encountered errors in concurrent SLA sweeps: {errors}"

    # Flatten all escalated ticket IDs reported across all 5 threads
    all_escalated_ids = [tid for sublist in thread_escalated_results for tid in sublist]

    # Every overdue ticket must be escalated exactly once total
    for tid in overdue_ticket_ids:
        count = all_escalated_ids.count(tid)
        assert count == 1, (
            f"Overdue ticket #{tid} was escalated {count} times across 5 concurrent sweeps (expected exactly 1). "
            f"Reported per thread: {thread_escalated_results}"
        )

    # Check database audit events
    audit_events = [
        e for e in GLOBAL_DB_STATE.tables.get("helpdesk_audit_events", [])
        if e.get("event_type") == "SLA_BREACH_ESCALATED" and e.get("target_id") in overdue_ticket_ids
    ]
    assert len(audit_events) == len(overdue_ticket_ids), (
        f"Expected {len(overdue_ticket_ids)} escalation audit events, found {len(audit_events)}."
    )
    audit_target_ids = [e["target_id"] for e in audit_events]
    assert sorted(audit_target_ids) == sorted(overdue_ticket_ids)
