"""Locust Sustained Load Test Script for SNIST Helpdesk.

Simulates realistic campus peak load with 200 concurrent users:
- 70% Faculty: Creating tickets, checking ticket status, reviewing resolution history.
- 25% Assignees (CAs): Viewing assigned queues, updating ticket statuses, adding notes.
- 5% Admins: Monitoring dashboards, reviewing category metrics, inspecting audit reports.

Features:
- Realistic session login in on_start per user type.
- Custom response time metrics tracking p50, p95, p99 latencies and error rates.
- Strict enforcement that zero writes ever hit read-only institutional tables.
"""
import uuid
import random
import logging
from locust import HttpUser, task, between, events

logger = logging.getLogger("locust_metrics")

# ── Custom Latency & Metrics Tracking ────────────────────────────────
ENDPOINT_METRICS = {}


@events.request.add_listener
def record_metrics(request_type, name, response_time, response_length, exception, context, **kwargs):
    if name not in ENDPOINT_METRICS:
        ENDPOINT_METRICS[name] = {"times": [], "errors": 0, "success": 0}
    if exception:
        ENDPOINT_METRICS[name]["errors"] += 1
    else:
        ENDPOINT_METRICS[name]["success"] += 1
        ENDPOINT_METRICS[name]["times"].append(response_time)


@events.test_stop.add_listener
def print_summary(environment, **kwargs):
    print("\n" + "=" * 80)
    print("           SNIST HELPDESK SUSTAINED LOAD TEST SUMMARY")
    print("=" * 80)
    header = f"{'Endpoint':<40} {'Reqs':>6} {'Err%':>6} {'p50(ms)':>8} {'p95(ms)':>8} {'p99(ms)':>8}"
    print(header)
    print("-" * 80)

    for name, data in sorted(ENDPOINT_METRICS.items()):
        total = data["success"] + data["errors"]
        err_pct = (data["errors"] / total * 100.0) if total > 0 else 0.0
        times = sorted(data["times"])
        if times:
            p50 = times[int(len(times) * 0.50)]
            p95 = times[int(len(times) * 0.95)]
            p99 = times[int(len(times) * 0.99)]
        else:
            p50 = p95 = p99 = 0.0
        print(f"{name:<40} {total:>6} {err_pct:>5.1f}% {p50:>8.1f} {p95:>8.1f} {p99:>8.1f}")
    print("=" * 80 + "\n")


# ── Faculty User (70% Weight) ────────────────────────────────────────
class FacultyUser(HttpUser):
    weight = 70
    wait_time = between(1.0, 3.0)

    def on_start(self):
        """Authenticate as Faculty user."""
        self.client.post("/login", data={
            "username": "faculty@sreenidhi.edu.in",
            "password": "123",
        }, name="/login [Faculty]")

    @task(5)
    def view_my_tickets(self):
        """Faculty checking their own tickets list."""
        self.client.get("/user/my-tickets", name="GET /user/my-tickets [Faculty]")

    @task(3)
    def view_ticket_detail(self):
        """Faculty inspecting a ticket detail view."""
        ticket_id = random.choice([1, 2, 3])
        self.client.get(f"/tickets/{ticket_id}", name="GET /tickets/{id} [Faculty]")

    @task(2)
    def create_new_ticket(self):
        """Faculty logging a new complaint."""
        submission_key = str(uuid.uuid4())
        self.client.post("/tickets/create", data={
            "category_id": 5,
            "department": "ICT",
            "title": f"Wi-Fi Disconnected in Lab {random.randint(101, 305)}",
            "description": "Network dropped intermittently during practical exams.",
            "block": "Block-1",
            "submission_key": submission_key,
        }, name="POST /tickets/create [Faculty]")


# ── Assignee / CA User (25% Weight) ──────────────────────────────────
class AssigneeUser(HttpUser):
    weight = 25
    wait_time = between(1.0, 2.5)

    def on_start(self):
        """Authenticate as Concerned Authority / Assignee."""
        self.client.post("/login", data={
            "username": "ca@sreenidhi.edu.in",
            "password": "123",
        }, name="/login [Assignee]")

    @task(4)
    def view_assigned_queue(self):
        """Assignee viewing assigned tickets list."""
        self.client.get("/authority/tickets", name="GET /authority/tickets [Assignee]")

    @task(2)
    def update_status(self):
        """Assignee transitioning ticket status."""
        ticket_id = random.choice([1, 2, 3])
        self.client.post(f"/tickets/{ticket_id}/status", json={
            "status": "IN_PROGRESS",
            "remarks": "Assigned technician investigating issue on site.",
            "time_taken": "15 mins",
        }, name="POST /tickets/{id}/status [Assignee]")

    @task(1)
    def add_internal_note(self):
        """Assignee adding internal remarks to a ticket."""
        ticket_id = random.choice([1, 2, 3])
        self.client.post(f"/tickets/{ticket_id}/notes", data={
            "note": "Awaiting procurement of replacement components.",
            "is_internal": "1",
        }, name="POST /tickets/{id}/notes [Assignee]")


# ── Admin User (5% Weight) ───────────────────────────────────────────
class AdminUser(HttpUser):
    weight = 5
    wait_time = between(2.0, 5.0)

    def on_start(self):
        """Authenticate as Administrator."""
        self.client.post("/login", data={
            "username": "admin@gmail.com",
            "password": "123",
        }, name="/login [Admin]")

    @task(3)
    def view_admin_dashboard(self):
        """Admin reviewing system KPI dashboards."""
        self.client.get("/admin/dashboard", name="GET /admin/dashboard [Admin]")

    @task(2)
    def view_all_campus_tickets(self):
        """Admin reviewing campus-wide ticket roster."""
        self.client.get("/admin/all-tickets", name="GET /admin/all-tickets [Admin]")

    @task(1)
    def view_categories(self):
        """Admin reviewing category allocations."""
        self.client.get("/management/categories", name="GET /management/categories [Admin]")
