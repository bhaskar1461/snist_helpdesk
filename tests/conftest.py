import os
import re
import pytest
from unittest.mock import patch
from werkzeug.security import generate_password_hash

os.environ["TESTING"] = "true"

from app import create_app
from app.helpers import LOGIN_ATTEMPTS
from app.demo_engine import GLOBAL_DB_STATE, MockConnection, MockCursor
import db_services

flask_app = create_app(testing=True)
flask_app.config["TESTING"] = True
flask_app.config["WTF_CSRF_ENABLED"] = False
flask_app.config["SECRET_KEY"] = "test-secret"
GLOBAL_DB_STATE.enable_persistence = False


class NotificationSpies:
    def __init__(self):
        self.sms_calls = []
        self.whatsapp_calls = []
        self.email_calls = []
        self._should_fail = False
        self._failure_exc = None

    def simulate_failure(self, exc=None):
        self._should_fail = True
        self._failure_exc = exc or TimeoutError("Notification gateway timed out")

    def reset_failure(self):
        self._should_fail = False
        self._failure_exc = None

    def reset(self):
        self.sms_calls.clear()
        self.whatsapp_calls.clear()
        self.email_calls.clear()
        self.reset_failure()

    def handle_sms(self, func_name, *args, **kwargs):
        if self._should_fail:
            raise self._failure_exc
        record = {"function": func_name, "args": args, "kwargs": kwargs}
        self.sms_calls.append(record)
        return True, "Mock SMS success"

    def handle_whatsapp(self, func_name, *args, **kwargs):
        if self._should_fail:
            raise self._failure_exc
        record = {"function": func_name, "args": args, "kwargs": kwargs}
        self.whatsapp_calls.append(record)
        return True

    def handle_email(self, func_name, *args, **kwargs):
        if self._should_fail:
            raise self._failure_exc
        record = {"function": func_name, "args": args, "kwargs": kwargs}
        self.email_calls.append(record)
        return True


GLOBAL_NOTIFICATION_SPIES = NotificationSpies()


@pytest.fixture(autouse=True)
def isolated_db(request):
    """Guarantee complete test isolation and transaction safety."""
    GLOBAL_DB_STATE.reset()
    LOGIN_ATTEMPTS.clear()
    GLOBAL_NOTIFICATION_SPIES.reset()

    # Seed Org 3000 (SNU) role matrix users if missing
    pwd_hash = generate_password_hash("123")
    existing_ids = {u["id"] for u in GLOBAL_DB_STATE.tables["helpdesk_users"]}
    org2_users = [
        {"id": 802, "name": "SNU Admin", "email": "snu.campus.admin@snu.edu.in", "password": pwd_hash, "role": "ADMIN", "department": "Administration", "phone": "9876543802", "org_id": "3000"},
        {"id": 803, "name": "SNU HOD", "email": "snu.hod@snu.edu.in", "password": pwd_hash, "role": "HOD", "department": "CSE_SNU", "phone": "9876543803", "org_id": "3000"},
        {"id": 804, "name": "SNU CA", "email": "snu.ca@snu.edu.in", "password": pwd_hash, "role": "CA", "department": "CSE_SNU", "phone": "9876543804", "org_id": "3000"},
        {"id": 807, "name": "SNU Faculty", "email": "snu.faculty@snu.edu.in", "password": pwd_hash, "role": "FACULTY", "department": "CSE_SNU", "phone": "9876543807", "org_id": "3000"},
    ]
    for u in org2_users:
        if u["id"] not in existing_ids:
            GLOBAL_DB_STATE.tables["helpdesk_users"].append(u)
            GLOBAL_DB_STATE.tables["helpdesk_staff_roles"].append({
                "id": u["id"],
                "teacher_id": u["id"],
                "name": u["name"],
                "email": u["email"],
                "password_hash": u["password"],
                "role": u["role"],
                "department": u["department"],
                "phone": u["phone"],
                "is_active": 1,
                "org_id": u["org_id"]
            })

    # Seed Org 3000 category
    cat_ids = {c["id"] for c in GLOBAL_DB_STATE.tables["helpdesk_categories"]}
    if 100 not in cat_ids:
        GLOBAL_DB_STATE.tables["helpdesk_categories"].append({
            "id": 100,
            "category_name": "Network SNU",
            "department": "CSE_SNU",
            "assigned_ca_id": 804,
            "is_active": 1,
            "org_id": "3000"
        })

    if "test_pool_resilience" in request.node.nodeid or "test_load_01" in request.node.nodeid:
        yield
        return

    with patch.object(db_services.BaseMySQLService, "connection", return_value=MockConnection(GLOBAL_DB_STATE)):
        yield


@pytest.fixture(autouse=True)
def institutional_guard(request):
    """
    CRITICAL Institutional Table Write-Guard (DATA-01).
    Raises an immediate AssertionError if ANY write query targets teacher_info or branch_detail.
    """
    node_id_norm = request.node.nodeid.replace("\\", "/")
    if "tests/unit" in node_id_norm or "tests/integration" in node_id_norm or "tests/load" in node_id_norm or "test_institutional" in node_id_norm:
        institutional_tables = ("teacher_info", "branch_detail")
        write_patterns = [
            re.compile(r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE|TRUNCATE\s+TABLE|REPLACE\s+INTO)\s+[`']?([a-zA-Z0-9_]+)[`']?", re.IGNORECASE),
        ]

        original_execute = MockCursor.execute

        def guarded_execute(self, sql, params=None):
            clean_sql = " ".join(sql.split()).strip()
            for pattern in write_patterns:
                match = pattern.search(clean_sql)
                if match:
                    target_table = match.group(2).lower()
                    if target_table in institutional_tables:
                        raise AssertionError(
                            f"CRITICAL DATA-01 VIOLATION: Disallowed write operation on read-only institutional table '{target_table}': {clean_sql}"
                        )
            return original_execute(self, sql, params)

        with patch.object(MockCursor, "execute", guarded_execute):
            yield
    else:
        yield


@pytest.fixture(autouse=True)
def notification_spies():
    """Mock/spy on SMS gateway, WhatsApp API, and SMTP email dispatchers."""
    spies = GLOBAL_NOTIFICATION_SPIES
    spies.reset()

    with patch("sms_services.send_allocation_sms", side_effect=lambda *args, **kwargs: spies.handle_sms("send_allocation_sms", *args, **kwargs)), \
         patch("sms_services.send_closure_sms", side_effect=lambda *args, **kwargs: spies.handle_sms("send_closure_sms", *args, **kwargs)), \
         patch("sms_services.send_whatsapp_allocation_async", side_effect=lambda *args, **kwargs: spies.handle_whatsapp("send_whatsapp_allocation_async", *args, **kwargs)), \
         patch("sms_services.send_whatsapp_closure_async", side_effect=lambda *args, **kwargs: spies.handle_whatsapp("send_whatsapp_closure_async", *args, **kwargs)), \
         patch("sms_services._send_sms_sync", side_effect=lambda *args, **kwargs: spies.handle_sms("_send_sms_sync", *args, **kwargs)), \
         patch("email_services.send_allocation_email", side_effect=lambda *args, **kwargs: spies.handle_email("send_allocation_email", *args, **kwargs)), \
         patch("email_services.send_ticket_created_email", side_effect=lambda *args, **kwargs: spies.handle_email("send_ticket_created_email", *args, **kwargs)), \
         patch("email_services.send_closure_email", side_effect=lambda *args, **kwargs: spies.handle_email("send_closure_email", *args, **kwargs)), \
         patch("email_services._send_email_sync", side_effect=lambda *args, **kwargs: spies.handle_email("_send_email_sync", *args, **kwargs)):
        yield spies


@pytest.fixture
def app():
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def demo_db():
    from app import get_demo_db
    db = get_demo_db()
    if not db or not db.enabled:
        from db_services import DemoDbService, DbConfig
        db = DemoDbService(DbConfig(host="localhost", port=3306, user="demo", password="", database="helpdesk"))
    return db


@pytest.fixture
def auth_client(app):
    """Factory fixture returning an authenticated client for any role and org."""
    def _authenticate(role="FACULTY", org_id="2000"):
        client = app.test_client()
        role_search = "CA" if role == "ASSIGNEE" else role
        user = next(
            (u for u in GLOBAL_DB_STATE.tables["helpdesk_users"]
             if u.get("role") in (role_search, role) and str(u.get("org_id")) == str(org_id)),
            None
        )
        if not user:
            raise ValueError(f"No user found with role={role} and org_id={org_id}")

        with client.session_transaction() as sess:
            sess["user_id"] = user["id"]
            sess["user"] = user
            sess["email"] = user["email"]
            sess["role"] = user["role"]
            sess["department"] = user.get("department", "CSE")
            sess["org_id"] = str(user.get("org_id", "2000"))
            sess["name"] = user["name"]
        return client

    return _authenticate


@pytest.fixture
def super_admin_client(auth_client):
    return auth_client("SUPER_ADMIN", "2000")


@pytest.fixture
def admin_client(auth_client):
    return auth_client("ADMIN", "2000")


@pytest.fixture
def hod_client(auth_client):
    return auth_client("HOD", "2000")


@pytest.fixture
def assignee_client(auth_client):
    return auth_client("ASSIGNEE", "2000")


@pytest.fixture
def faculty_client(auth_client):
    return auth_client("FACULTY", "2000")


@pytest.fixture
def org2_admin_client(auth_client):
    return auth_client("ADMIN", "3000")


@pytest.fixture
def org2_assignee_client(auth_client):
    return auth_client("ASSIGNEE", "3000")


@pytest.fixture
def org2_faculty_client(auth_client):
    return auth_client("FACULTY", "3000")
