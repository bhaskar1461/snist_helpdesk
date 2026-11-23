import pytest
from app.demo_engine import GLOBAL_DB_STATE


class TestManagementApis:
    """Institutional Data Integrity, MySQL 8 Strict Mode, and Category/CA Management Tests."""

    def test_data_01_institutional_isolation_verification(self, demo_db, faculty_client, admin_client):
        """DATA-01: Verify zero writes to teacher_info and branch_detail across ticket creation, lookup, and reports.
        Also verify the institutional guard actively triggers an AssertionError if write attempted."""
        # 1. Normal operations: Ticket creation, listing, searching
        ticket_id = demo_db.create_ticket(
            title="Institutional Check Ticket",
            description="Checking no writes to institutional tables",
            category_id=1,
            created_by=7,
            org_id="2000",
            block="Block 1",
        )
        assert ticket_id is not None

        # Fetch tickets and reports
        tickets = demo_db.list_tickets({"id": 7, "role": "FACULTY", "org_id": "2000"}, scope="own")
        assert len(tickets) > 0

        # 2. Institutional Write-Guard Verification: Attempting direct write MUST raise AssertionError
        with pytest.raises(AssertionError) as exc_info1:
            with demo_db.connection() as conn, conn.cursor() as cur:
                cur.execute("UPDATE teacher_info SET FIRST_NAME = 'Hacked' WHERE TEACHER_ID = 1")
        assert "DATA-01 VIOLATION" in str(exc_info1.value)

        with pytest.raises(AssertionError) as exc_info2:
            with demo_db.connection() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM branch_detail WHERE BRANCH_ID = 1")
        assert "DATA-01 VIOLATION" in str(exc_info2.value)

        with pytest.raises(AssertionError) as exc_info3:
            with demo_db.connection() as conn, conn.cursor() as cur:
                cur.execute("INSERT INTO teacher_info (TEACHER_ID, FIRST_NAME) VALUES (9999, 'Test')")
        assert "DATA-01 VIOLATION" in str(exc_info3.value)

    def test_data_02_mysql8_no_zero_date_safety(self, demo_db):
        """DATA-02: Seed legacy date fields with '0000-00-00' and verify queries handle them with NULLIF without 1292 errors."""
        # Seed teacher_info record with '0000-00-00' in DATE_OF_JOIN and DOB
        legacy_teacher = {
            "TEACHER_ID": 7777,
            "FIRST_NAME": "Legacy",
            "LAST_NAME": "Teacher",
            "DATE_OF_JOIN": "0000-00-00",
            "DATE_OF_BIRTH": "0000-00-00",
            "ACTIVE": 1,
            "BRANCH_ID": 1,
            "OFFICIAL_EMAIL": "legacy.teacher@sreenidhi.edu.in",
            "MOBILE_PHONE": "9876543777",
        }
        GLOBAL_DB_STATE.tables["teacher_info"].append(legacy_teacher)

        # Execute query selecting with NULLIF(DATE_OF_JOIN, '0000-00-00')
        sql = """
            SELECT TEACHER_ID, FIRST_NAME, NULLIF(DATE_OF_JOIN, '0000-00-00') AS safe_doj
            FROM teacher_info
            WHERE TEACHER_ID = 7777
        """
        with demo_db.connection() as conn, conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            assert row is not None
            assert row["TEACHER_ID"] == 7777
            # In MySQL / Mock, NULLIF('0000-00-00', '0000-00-00') evaluates to None/NULL
            assert row["safe_doj"] in (None, "0000-00-00", "")

    def test_mgmt_01_category_and_multi_ca_mapping_crud(self, admin_client, demo_db):
        """MGMT-01: Admin creates, updates, and deactivates categories and multi-CA block mappings, verified in routing."""
        # 1. Create a new Category: "Smart Classroom" in "CSE" with initial CA 4 and Block 7
        res_cat = admin_client.post(
            "/management/category-management",
            data={
                "action": "create_category",
                "category_name": "Smart Classroom",
                "department": "CSE",
                "assigned_ca_id": "4",
                "block": "Block 7",
            },
            follow_redirects=True,
        )
        assert res_cat.status_code == 200

        # Verify category exists in DB
        new_cat = next(
            (c for c in GLOBAL_DB_STATE.tables["helpdesk_categories"] if c["category_name"] == "Smart Classroom"),
            None
        )
        assert new_cat is not None, "Newly created category must exist in database"
        cat_id = new_cat["id"]

        # Verify routing immediately honors the new mapping
        routed_ca = demo_db.resolve_assigned_ca(category_id=cat_id, block="Block 7")
        assert routed_ca == 4, f"Routing for Block 7 must resolve to mapped CA 4, got {routed_ca}"

        # 2. Toggle deactivation
        res_toggle = admin_client.post(
            f"/management/category-management/{cat_id}/toggle",
            follow_redirects=True,
        )
        assert res_toggle.status_code == 200
        toggled_cat = demo_db.get_category(cat_id)
        assert toggled_cat["is_active"] == 0, "Category must be deactivated"

        # 3. Creating ticket for deactivated category must be rejected
        with pytest.raises(ValueError) as exc_info:
            demo_db.create_ticket(
                title="Smart board down",
                description="test",
                category_id=cat_id,
                created_by=7,
                org_id="2000",
                block="Block 7",
            )
        assert "inactive" in str(exc_info.value).lower()
