import pytest
from app.helpers import LOGIN_ATTEMPTS
from app.demo_engine import GLOBAL_DB_STATE


class TestSecurityAuth:
    """Authentication, Brute-Force Rate Limiting, and Injection Defense Tests."""

    def test_auth_02_brute_force_lockout(self, client):
        """AUTH-02: Simulate 5 consecutive failed logins. Assert attempts increment, 6th attempt is blocked, and success resets."""
        email = "faculty@gmail.com"
        wrong_pwd = "wrong_password_123"
        correct_pwd = "123"

        # 5 consecutive failed attempts
        for attempt_num in range(1, 6):
            res = client.post("/", data={"email": email, "password": wrong_pwd}, follow_redirects=True)
            assert b"Invalid email or password" in res.data, f"Attempt {attempt_num} should fail with invalid credentials"

        # Verify LOGIN_ATTEMPTS tracks attempts for the IP
        # Default test client remote_addr is 127.0.0.1
        ip = "127.0.0.1"
        assert len(LOGIN_ATTEMPTS[ip]) >= 5, f"Expected at least 5 tracked attempts, got {len(LOGIN_ATTEMPTS[ip])}"

        # 6th attempt: Even with the CORRECT password, user must be throttled / locked out
        res_6 = client.post("/", data={"email": email, "password": correct_pwd}, follow_redirects=True)
        assert b"Too many failed login attempts" in res_6.data, "6th login attempt must be rate-limited"

        # Reset / Clear attempts simulation
        LOGIN_ATTEMPTS.clear()
        GLOBAL_DB_STATE.tables["helpdesk_login_attempts"] = []

        # Legitimate login after reset must succeed
        res_ok = client.post("/", data={"email": email, "password": correct_pwd}, follow_redirects=False)
        assert res_ok.status_code == 302, "Valid login after reset should succeed and redirect"
        assert len(LOGIN_ATTEMPTS[ip]) == 0, "Successful login must clear the attempt counter"

    def test_sec_01_sql_injection_and_input_fuzzing(self, client, demo_db):
        """SEC-01: Pass SQLi and command injection payloads into login, search, and ticket filters."""
        sqli_payloads = [
            "' OR '1'='1",
            "'; DROP TABLE helpdesk_tickets; --",
            "' UNION SELECT id, name, password, 'SUPER_ADMIN' FROM helpdesk_users --",
            "1; SELECT SLEEP(5); --",
            "<script>alert(1)</script>",
        ]

        # 1. SQLi on login
        for payload in sqli_payloads:
            res = client.post("/", data={"email": payload, "password": payload}, follow_redirects=True)
            # Must not crash with 500 and must not bypass authentication
            assert res.status_code == 200
            assert b"Invalid email or password" in res.data or b"Too many" in res.data

        # 2. SQLi on category listing and department filters
        for payload in sqli_payloads:
            try:
                cats = demo_db.list_categories(department=payload, org_id="2000")
                assert isinstance(cats, list)
            except Exception as e:
                pytest.fail(f"Safe parameterization failed on department filter: {e}")

        # 3. Assert database tables were not dropped or truncated by injections
        assert "helpdesk_tickets" in GLOBAL_DB_STATE.tables
        assert "helpdesk_users" in GLOBAL_DB_STATE.tables
        assert len(GLOBAL_DB_STATE.tables["helpdesk_users"]) > 0

    def test_sec_02_password_and_session_safety(self, client, demo_db):
        """SEC-02: Verify passwords are never stored in plaintext, and unauthenticated sessions cannot mutate state."""
        # 1. Verify all stored passwords are secure hashes
        for user in GLOBAL_DB_STATE.tables["helpdesk_users"]:
            pwd = user.get("password") or user.get("password_hash")
            assert pwd != "123", f"User {user['email']} has plaintext password!"
            assert (
                pwd.startswith("scrypt:") or pwd.startswith("pbkdf2:") or pwd.startswith("$2b$") or len(pwd) > 30
            ), f"Password hash is insecure or plaintext for {user['email']}: {pwd}"

        # 2. Verify unauthenticated client cannot mutate ticket status
        ticket_id = 1
        res_unauth = client.post(
            f"/authority/update-status/{ticket_id}",
            data={"status": "IN_PROGRESS", "remarks": "Unauthorized mutation"},
            follow_redirects=False,
        )
        assert res_unauth.status_code in (302, 401, 403), "Unauthenticated mutation must be rejected"

        # Verify ticket in DB was NOT modified
        ticket = demo_db.get_ticket(ticket_id)
        if ticket:
            assert ticket["status"] != "IN_PROGRESS"
