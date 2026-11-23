"""Database Connection Pool Stress & External I/O Isolation Tests (LOAD-01 & LOAD-02).

Validates:
- LOAD-01: Connection pool stress testing under realistic production ceiling (pool_size=10, max_overflow=5).
  Runs 100 concurrent mixed requests across multiple org_id tenants.
  Asserts zero unhandled pool exhaustion crashes and 0 leaked connections (in_use == 0).
- LOAD-02: Slow notification gateway isolation (anti-starvation).
  Mocks SMS/WhatsApp/SMTP gateway to simulate slow external network I/O (sleep 1-3 seconds).
  Fires 25 ticket creations concurrently with 25 read requests.
  Measures p95 read latency and verifies read operations do NOT stall or starve.
"""
import time
import threading
import concurrent.futures
import statistics
from unittest.mock import patch
import pytest

from db_services import (
    BaseMySQLService,
    DbConfig,
    PooledConnection,
    PooledCursor,
)
from app.demo_engine import GLOBAL_DB_STATE


class MockStressCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 1

    def execute(self, query, args=None):
        time.sleep(0.002)  # Simulate small DB query latency
        return 1

    def fetchall(self):
        return [{"id": 1, "status": "PENDING", "title": "Mock Ticket"}]

    def fetchone(self):
        return {"id": 1, "status": "PENDING", "title": "Mock Ticket"}

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


class MockStressRawConn:
    def __init__(self):
        self.alive = True
        self.closed = False
        self._created_at = time.time()
        self._last_used_at = time.time()
        self.cursor_instance = MockStressCursor(self)

    def ping(self, reconnect=True):
        if not self.alive:
            raise RuntimeError("Connection dead")

    def cursor(self, *args, **kwargs):
        return self.cursor_instance

    def close(self):
        self.closed = True


class StressPoolService(BaseMySQLService):
    """Test pool service with realistic production ceiling."""
    def __init__(self, pool_size=10, pool_wait=5.0):
        super().__init__(DbConfig("localhost", 3306, "test", "test", "helpdesk"))
        self._maxsize = pool_size
        self._pool_wait = pool_wait
        self.created_conns = []

    def _create_new_connection(self):
        conn = MockStressRawConn()
        self.created_conns.append(conn)
        return conn


def test_load_01_connection_pool_stress_and_leak_check():
    """
    LOAD-01:
    Configure pool to ceiling (pool_size=10).
    Run 100 concurrent mixed operations (50 reads, 30 lookups, 20 writes) across multiple org_id tenants.
    Assert:
    - Zero pool limit crashes or connection acquisition failures.
    - Checked-out connections return to 0 (zero leaks).
    """
    pool_service = StressPoolService(pool_size=10, pool_wait=5.0)
    num_requests = 100
    errors = []
    completed = []

    def _simulated_request(req_idx):
        try:
            # 50% ticket list reads, 30% status lookups, 20% ticket creations
            org_id = "2000" if req_idx % 2 == 0 else "3000"
            if req_idx < 50:
                # Ticket list read
                with pool_service.connection() as conn, conn.cursor() as cur:
                    cur.execute("SELECT id, title, status FROM helpdesk_tickets WHERE org_id = %s", (org_id,))
                    _ = cur.fetchall()
            elif req_idx < 80:
                # Ticket status lookup
                with pool_service.connection() as conn, conn.cursor() as cur:
                    cur.execute("SELECT status, reopen_count FROM helpdesk_tickets WHERE id = %s", (req_idx,))
                    _ = cur.fetchone()
            else:
                # Ticket creation
                with pool_service.connection() as conn, conn.cursor() as cur:
                    cur.execute("INSERT INTO helpdesk_tickets (title, status, org_id) VALUES (%s, %s, %s)",
                                (f"Stress Ticket {req_idx}", "PENDING", org_id))
            completed.append(req_idx)
        except Exception as exc:
            errors.append(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=25) as executor:
        futures = [executor.submit(_simulated_request, i) for i in range(num_requests)]
        for f in concurrent.futures.as_completed(futures):
            f.result()

    # 1. Assert zero failures
    assert len(errors) == 0, f"Encountered {len(errors)} connection pool errors: {errors}"
    assert len(completed) == num_requests

    # 2. Assert zero connection leaks: active in-use connections must return to 0
    assert pool_service._in_use == 0, (
        f"Connection leak detected! Pool shows {pool_service._in_use} connections still checked out."
    )
    assert pool_service._waiters == 0, (
        f"Waiters leak detected! Pool shows {pool_service._waiters} threads still waiting."
    )


def test_load_02_slow_notification_gateway_isolation(app, demo_db):
    """
    LOAD-02:
    Simulate slow external notification gateway (SMS/SMTP sleeping 3.0 seconds per dispatch).
    Fire 25 ticket creations concurrently while simultaneously firing 25 read requests.
    Assert:
    - Read requests do NOT starve or wait for notification sleeps.
    - p95 latency of read requests remains below 2.0s (far below the 3.0s gateway delay).
    """
    slow_sleep_seconds = 3.0

    def slow_sms(*args, **kwargs):
        time.sleep(slow_sleep_seconds)
        return True, "Slow SMS sent"

    def slow_email(*args, **kwargs):
        time.sleep(slow_sleep_seconds)
        return True

    num_creations = 25
    num_reads = 25
    total_workers = num_creations + num_reads
    barrier = threading.Barrier(total_workers)

    read_latencies = []
    read_errors = []
    creation_errors = []

    def _creation_worker(idx):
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
        try:
            resp = client.post("/tickets/create", data={
                "category_id": 5,
                "department": "ICT",
                "title": f"Slow Gateway Ticket {idx}",
                "description": "Validating notification decoupling",
                "block": "Block-1",
                "submission_key": f"slow-key-{idx}",
            })
            if resp.status_code not in (200, 302):
                creation_errors.append(f"HTTP {resp.status_code}")
        except Exception as exc:
            creation_errors.append(str(exc))

    def _read_worker(idx):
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
        t_start = time.perf_counter()
        try:
            resp = client.get("/user/my-tickets")
            t_end = time.perf_counter()
            latency = (t_end - t_start)
            read_latencies.append(latency)
            if resp.status_code != 200:
                read_errors.append(f"HTTP {resp.status_code}")
        except Exception as exc:
            read_errors.append(str(exc))

    with patch("sms_services.send_allocation_sms", side_effect=slow_sms), \
         patch("email_services.send_ticket_created_email", side_effect=slow_email), \
         patch("email_services.send_allocation_email", side_effect=slow_email):

        with concurrent.futures.ThreadPoolExecutor(max_workers=total_workers) as executor:
            creation_futures = [executor.submit(_creation_worker, i) for i in range(num_creations)]
            read_futures = [executor.submit(_read_worker, i) for i in range(num_reads)]

            concurrent.futures.wait(read_futures)
            concurrent.futures.wait(creation_futures)

    # 1. Assert zero read errors
    assert len(read_errors) == 0, f"Read operations encountered errors: {read_errors}"
    assert len(creation_errors) == 0, f"Creation operations encountered errors: {creation_errors}"
    assert len(read_latencies) == num_reads

    # 2. Compute read latencies (p50, p95)
    sorted_latencies = sorted(read_latencies)
    p50 = sorted_latencies[int(len(sorted_latencies) * 0.50)]
    p95 = sorted_latencies[int(len(sorted_latencies) * 0.95)]

    # If notifications held open DB connections, reads would have queued and taken > 3.0s
    # Because notifications are decoupled from DB connection lifecycle, reads complete without waiting for notification I/O.
    assert p95 < 2.0, (
        f"CRITICAL PRODUCTION BOTTLENECK: Read requests stalled behind slow notification I/O! "
        f"p95 latency was {p95:.3f}s (threshold 2.0s), p50 was {p50:.3f}s."
    )
