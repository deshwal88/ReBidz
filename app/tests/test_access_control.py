import os
import unittest

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("SECRET_KEY", "access-control-test-secret")

from flask_login import login_user

from app import create_app
from app.auth import User
from app import db
from app.routes import bidder, owner, staff


USERS = {
    "bidder": {
        "user_id": 1, "role": "bidder", "full_name": "Test Bidder",
        "email": "bidder@test.local", "status": "active", "no_show_count": 0,
    },
    "staff": {
        "user_id": 2, "role": "staff", "full_name": "Test Staff",
        "email": "staff@test.local", "status": "active", "no_show_count": 0,
    },
    "owner": {
        "user_id": 3, "role": "owner", "full_name": "Test Owner",
        "email": "owner@test.local", "status": "active", "no_show_count": 0,
    },
    "suspended": {
        "user_id": 4, "role": "bidder", "full_name": "Suspended Bidder",
        "email": "suspended@test.local", "status": "suspended", "no_show_count": 3,
    },
}


class AccessControlTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True)

        from app.auth import login_manager
        login_manager.user_loader(lambda user_id: User(USERS[next(
            (name for name, row in USERS.items() if str(row["user_id"]) == str(user_id)),
            "bidder",
        )]))

        @self.app.route("/_test-login/<role>")
        def test_login(role):
            login_user(User(USERS[role]))
            return "", 204

        self.client = self.app.test_client()

        # Protected routes that are allowed in these tests need harmless read results.
        bidder.query = lambda *args, **kwargs: [] if not kwargs.get("one") else {"n": 0}
        staff.query = lambda *args, **kwargs: [] if not kwargs.get("one") else {}
        staff.close_expired = lambda *args, **kwargs: 0
        def owner_query(sql, params=None, one=False):
            if one and "FROM pickups" in sql:
                return {"no_show_rate": 0, "revenue_30d": 0}
            if one:
                return {"sell_through": 0, "median_ratio": 0, "live": 0}
            return []
        owner.query = owner_query

    def login(self, role):
        response = self.client.get(f"/_test-login/{role}")
        self.assertEqual(response.status_code, 204)

    def test_signed_out_protected_routes_redirect_to_login(self):
        for path in ("/my/bids", "/staff/pickups", "/owner/"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302)

    def test_bidder_cannot_access_staff_owner_or_mutate_pickup(self):
        self.login("bidder")
        self.assertEqual(self.client.get("/staff/pickups").status_code, 403)
        self.assertEqual(self.client.post("/staff/pickups/1/collected").status_code, 403)
        self.assertEqual(self.client.get("/owner/").status_code, 403)

    def test_staff_can_read_pickups_but_not_owner_dashboard(self):
        self.login("staff")
        self.assertEqual(self.client.get("/staff/pickups").status_code, 200)
        self.assertEqual(self.client.get("/owner/").status_code, 403)

    def test_owner_can_dashboard_and_read_pickups_not_mutate_them(self):
        self.login("owner")
        self.assertEqual(self.client.get("/owner/").status_code, 200)
        self.assertEqual(self.client.get("/staff/pickups").status_code, 200)
        self.assertEqual(self.client.post("/staff/pickups/1/collected").status_code, 403)

    def test_listing_creation_roles(self):
        self.login("bidder")
        self.assertEqual(self.client.get("/staff/listings/new").status_code, 403)
        self.login("staff")
        self.assertEqual(self.client.get("/staff/listings/new").status_code, 200)
        self.login("owner")
        self.assertEqual(self.client.get("/staff/listings/new").status_code, 200)

    def test_suspended_account_is_denied_on_protected_routes(self):
        self.login("suspended")
        self.assertEqual(self.client.get("/my/bids").status_code, 302)


if __name__ == "__main__":
    unittest.main()
