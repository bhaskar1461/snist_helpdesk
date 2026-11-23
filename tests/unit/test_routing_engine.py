import pytest
from app.demo_engine import GLOBAL_DB_STATE


class TestRoutingEngine:
    """Multi-CA Dynamic Auto-Routing Engine Unit Tests."""

    def test_rout_01_exact_block_match(self, demo_db):
        """ROUT-01: Ticket created in Block 10 for ICT routes to the specific CA mapped to Block 10."""
        # Category 1: Internet (CSE), Default CA is 4
        # Add CA mapping: CA 20 (ICT Manager) specifically mapped to 'Block 10'
        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = [
            {"id": 501, "ca_id": 20, "category_id": 1, "block": "Block 10", "org_id": "2000"},
            {"id": 502, "ca_id": 4, "category_id": 1, "block": "Block 1", "org_id": "2000"},
        ]

        assigned_ca_id = demo_db.resolve_assigned_ca(category_id=1, block="Block 10")
        assert assigned_ca_id == 20, f"Expected CA 20 for Block 10 exact match, got {assigned_ca_id}"

    def test_rout_02_least_loaded_dynamic_balancing(self, demo_db):
        """ROUT-02: Least-Loaded Balancing: Multiple CAs mapped to 'All Blocks'. Route to CA with fewest active tickets."""
        # Map CA 4 and CA 5 to All Blocks for Category 1
        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = [
            {"id": 501, "ca_id": 4, "category_id": 1, "block": "All Blocks", "org_id": "2000"},
            {"id": 502, "ca_id": 5, "category_id": 1, "block": "All Blocks", "org_id": "2000"},
        ]

        # Seed CA 4 with 5 active tickets (PENDING/IN_PROGRESS)
        # Seed CA 5 with 1 active ticket and 10 RESOLVED tickets
        tickets = []
        tid = 1000
        for _ in range(5):
            tickets.append({
                "id": tid, "title": "CA4 Active", "description": "d", "category_id": 1,
                "status": "PENDING", "created_by": 7, "assigned_to": 4, "org_id": "2000"
            })
            tid += 1

        # CA 5: 1 active
        tickets.append({
            "id": tid, "title": "CA5 Active", "description": "d", "category_id": 1,
            "status": "IN_PROGRESS", "created_by": 7, "assigned_to": 5, "org_id": "2000"
        })
        tid += 1

        # CA 5: 10 resolved (must NOT count toward active load)
        for _ in range(10):
            tickets.append({
                "id": tid, "title": "CA5 Resolved", "description": "d", "category_id": 1,
                "status": "RESOLVED", "created_by": 7, "assigned_to": 5, "org_id": "2000"
            })
            tid += 1

        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = tickets

        # Resolution should pick CA 5 (active load: 1) over CA 4 (active load: 5)
        assigned_ca_id = demo_db.resolve_assigned_ca(category_id=1, block="Block 10")
        assert assigned_ca_id == 5, f"Least-loaded routing should pick CA 5 (load 1), but got {assigned_ca_id}"

    def test_rout_03_fallback_and_inactive_guards(self, demo_db):
        """ROUT-03: Unmapped block falls back to default CA; inactive categories and inactive CAs handled safely."""
        # 1. Unmapped block fallback
        # Category 1 has default assigned_ca_id = 4
        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = [
            {"id": 501, "ca_id": 20, "category_id": 1, "block": "Block 99", "org_id": "2000"},
        ]
        assigned_ca_id = demo_db.resolve_assigned_ca(category_id=1, block="Nonexistent Block")
        assert assigned_ca_id in (20, 4), "Should fall back gracefully to eligible CA or category default"

        # 2. Inactive category creation rejection
        # Deactivate Category 2
        cat2 = next(c for c in GLOBAL_DB_STATE.tables["helpdesk_categories"] if c["id"] == 2)
        cat2["is_active"] = 0

        with pytest.raises(ValueError) as exc_info:
            demo_db.create_ticket(
                title="Inactive Category Ticket",
                description="Should be rejected",
                category_id=2,
                created_by=7,
                org_id="2000",
                block="Block 1",
            )
        assert "inactive" in str(exc_info.value).lower()

        # 3. Inactive CA guard: If a mapped CA is deactivated, skip them
        # Map inactive CA (e.g. CA 4 deactivated) and active CA 5
        user_4 = next(u for u in GLOBAL_DB_STATE.tables["helpdesk_users"] if u["id"] == 4)
        user_4["is_active"] = 0

        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = [
            {"id": 501, "ca_id": 4, "category_id": 1, "block": "Block 5", "org_id": "2000"},
            {"id": 502, "ca_id": 5, "category_id": 1, "block": "All Blocks", "org_id": "2000"},
        ]

        assigned_ca_id = demo_db.resolve_assigned_ca(category_id=1, block="Block 5")
        assert assigned_ca_id == 5, f"Inactive CA 4 must be skipped in favor of active CA 5, got {assigned_ca_id}"

    def test_rout_04_tie_breaking_and_zero_ca(self, demo_db):
        """ROUT-04: Deterministic tie-breaking when active loads are equal, and graceful zero-CA handling."""
        # 1. Deterministic tie-breaking
        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = [
            {"id": 501, "ca_id": 4, "category_id": 1, "block": "All Blocks", "org_id": "2000"},
            {"id": 502, "ca_id": 5, "category_id": 1, "block": "All Blocks", "org_id": "2000"},
        ]
        GLOBAL_DB_STATE.tables["helpdesk_tickets"] = []

        # Run multiple times to verify deterministic assignment
        pick_1 = demo_db.resolve_assigned_ca(category_id=1, block="Block 1")
        pick_2 = demo_db.resolve_assigned_ca(category_id=1, block="Block 1")
        assert pick_1 == pick_2, f"Tie breaking must be deterministic: {pick_1} vs {pick_2}"
        assert pick_1 in (4, 5)

        # 2. Zero-CA edge case: Category with no assignments and no default CA
        GLOBAL_DB_STATE.tables["helpdesk_categories"].append({
            "id": 999,
            "category_name": "Orphan Category",
            "department": "CSE",
            "assigned_ca_id": None,
            "is_active": 1,
            "org_id": "2000"
        })
        GLOBAL_DB_STATE.tables["helpdesk_ca_assignments"] = []

        # Must not raise an unhandled 500 or crash
        orphan_ca = demo_db.resolve_assigned_ca(category_id=999, block="Block 1")
        assert orphan_ca is None or isinstance(orphan_ca, int)
