"""Concurrency & Routing Race Condition Tests (CONC-01).

Validates:
- Simultaneous least-loaded CA routing under high concurrency (30 concurrent threads hitting a threading.Barrier).
- Deterministic and balanced ticket distribution across eligible CAs (~10 tickets each across 3 CAs).
- Zero HTTP 500s, zero deadlocks, and zero lock-wait timeouts.
"""
import threading
import concurrent.futures
import pytest
from app.demo_engine import GLOBAL_DB_STATE


@pytest.fixture
def seed_three_cas_for_ict():
    """Seed 3 active CAs mapped to 'All Blocks' for category 901 (ICT)."""
    cat_id = 901
    ca_ids = [911, 912, 913]

    # Ensure department exists
    dept_exists = any(b.get("BRANCH_CODE") == "ICT" for b in GLOBAL_DB_STATE.tables["branch_detail"])
    if not dept_exists:
        GLOBAL_DB_STATE.tables["branch_detail"].append({
            "BRANCH_ID": 90, "BRANCH_CODE": "ICT", "department_code": "ICT",
            "BRANCH_NAME": "ICT", "department_name": "ICT", "ORG_ID": "2000", "org_id": "2000", "is_archived": 0
        })

    # Ensure CAs exist and have 0 tickets
    for cid, name in zip(ca_ids, ["CA ICT One", "CA ICT Two", "CA ICT Three"]):
        user = next((u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == cid), None)
        if not user:
            GLOBAL_DB_STATE.tables["helpdesk_users"].append({
                "id": cid, "name": name, "email": f"ca{cid}@sreenidhi.edu.in",
                "role": "CA", "department": "ICT", "is_active": 1, "org_id": "2000", "phone": f"9000000{cid}"
            })
        else:
            user["role"] = "CA"
            user["department"] = "ICT"
            user["is_active"] = 1

    # Remove any existing assignments or tickets for these CAs
    GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = [
        a for a in GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"]
        if a.get("category_id") != cat_id and a.get("ca_id") not in ca_ids
    ]
    GLOBAL_DB_STATE.tables["helpdesk_tickets"] = [
        t for t in GLOBAL_DB_STATE.tables["helpdesk_tickets"]
        if t.get("assigned_to") not in ca_ids
    ]

    # Map all 3 CAs to 'All Blocks' for category 901
    for idx, cid in enumerate(ca_ids, start=901):
        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"].append({
            "id": idx, "category_id": cat_id, "ca_id": cid, "block": "All Blocks", "org_id": "2000"
        })

    # Ensure Category 901 exists
    cat = next((c for c in GLOBAL_DB_STATE.tables["helpdesk_categories"] if c["id"] == cat_id), None)
    if not cat:
        GLOBAL_DB_STATE.tables["helpdesk_categories"].append({
            "id": cat_id, "category_name": "ICT Network Infrastructure", "department": "ICT",
            "assigned_ca_id": 911, "is_active": 1, "org_id": "2000"
        })
    else:
        cat["is_active"] = 1
        cat["department"] = "ICT"
        cat["assigned_ca_id"] = 911

    return cat_id, ca_ids


def test_conc_01_simultaneous_least_loaded_assignment_service(demo_db, seed_three_cas_for_ict):
    """
    CONC-01 Service Level:
    Fire 30 concurrent ticket creations across 3 CAs mapped to 'All Blocks'.
    Synchronized via threading.Barrier to hit routing engine at the exact same millisecond.
    Assert zero exceptions and perfectly balanced distribution (10 tickets each).
    """
    cat_id, ca_ids = seed_three_cas_for_ict
    num_requests = 30
    barrier = threading.Barrier(num_requests)
    created_ticket_ids = []
    errors = []
    lock = threading.Lock()

    def _worker(thread_idx):
        try:
            # Wait for all 30 threads to be ready before firing simultaneously
            barrier.wait(timeout=10.0)
            tid = demo_db.create_ticket(
                title=f"Concurrent Test Ticket {thread_idx}",
                description="Simultaneous least-loaded routing validation",
                category_id=cat_id,
                created_by=2,  # Faculty
                org_id="2000",
                block="Block-1",
            )
            with lock:
                created_ticket_ids.append(tid)
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(num_requests)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    # 1. Assert zero errors / exceptions
    assert len(errors) == 0, f"Encountered {len(errors)} concurrency errors: {errors}"
    assert len(created_ticket_ids) == num_requests

    # 2. Assert ticket distribution across the 3 CAs
    tickets = [t for t in GLOBAL_DB_STATE.tables["helpdesk_tickets"] if t["id"] in created_ticket_ids]
    distribution = {cid: 0 for cid in ca_ids}
    for t in tickets:
        assigned_ca = t.get("assigned_to")
        assert assigned_ca in distribution, f"Unexpected CA assignment: {assigned_ca}"
        distribution[assigned_ca] += 1

    # In a synchronized least-loaded auto-routing engine, 30 tickets across 3 CAs
    # with 0 initial load must distribute exactly 10 to each CA (30 / 3 = 10).
    for cid in ca_ids:
        assert distribution[cid] == 10, (
            f"Race condition detected! CA {cid} received {distribution[cid]} tickets instead of 10. "
            f"Full distribution: {distribution}"
        )


def test_conc_01_simultaneous_least_loaded_assignment_http(app, faculty_client, seed_three_cas_for_ict):
    """
    CONC-01 HTTP Level:
    Fire 30 concurrent HTTP POST /tickets/create requests simultaneously via ThreadPoolExecutor.
    Assert zero 500 errors, all 30 succeed (200/302), and tickets are distributed evenly across the 3 CAs.
    """
    cat_id, ca_ids = seed_three_cas_for_ict
    num_requests = 30
    barrier = threading.Barrier(num_requests)
    results = []

    def _http_worker(idx):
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
        resp = client.post("/tickets/create", data={
            "category_id": cat_id,
            "department": "ICT",
            "title": f"HTTP Concurrent Ticket {idx}",
            "description": "Concurrent load testing via HTTP POST",
            "block": "Block-1",
            "submission_key": f"http-concurrent-key-{idx}",
        }, follow_redirects=False)
        return resp.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=num_requests) as executor:
        futures = [executor.submit(_http_worker, i) for i in range(num_requests)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    # Assert zero 500s, all successful 302 redirects
    assert all(code == 302 for code in results), f"Non-302 status codes encountered: {results}"

    # Check distribution of the 30 created tickets
    http_tickets = [
        t for t in GLOBAL_DB_STATE.tables["helpdesk_tickets"]
        if "HTTP Concurrent Ticket" in t.get("title", "")
    ]
    assert len(http_tickets) == num_requests

    dist = {cid: 0 for cid in ca_ids}
    for t in http_tickets:
        dist[t["assigned_to"]] += 1

    for cid in ca_ids:
        assert dist[cid] == 10, (
            f"HTTP race condition detected! CA {cid} received {dist[cid]} tickets. Full distribution: {dist}"
        )
