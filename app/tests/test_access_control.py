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
        staff.complete_pickup = lambda *args, **kwargs: 0
        staff.mark_no_show = lambda *args, **kwargs: {"runner_up": None}
        staff.cancel_auction = lambda *args, **kwargs: {"released": 0, "refunded": 0}
        def owner_query(sql, params=None, one=False):
            if one and "FROM pickups" in sql:
                return {"no_show_rate": 0, "revenue_30d": 0}
            if one:
                return {"sell_through": 0, "median_ratio": 0, "live": 0}
            return []
        owner.query = owner_query
        owner.end_auction_now = lambda *args, **kwargs: {"winner": None}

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

    def test_owner_can_dashboard_and_handle_pickups(self):
        # decision (Dec 5): staff OR owner can mark Collected / No-show
        self.login("owner")
        self.assertEqual(self.client.get("/owner/").status_code, 200)
        self.assertEqual(self.client.get("/staff/pickups").status_code, 200)
        self.assertEqual(self.client.post("/staff/pickups/1/collected").status_code, 302)
        self.assertEqual(self.client.post("/staff/pickups/1/no-show").status_code, 302)

    def test_items_schedule_and_cancel_are_staff_and_owner_only(self):
        self.login("bidder")
        self.assertEqual(self.client.get("/staff/items").status_code, 403)
        self.assertEqual(self.client.get("/staff/items/1/schedule").status_code, 403)
        self.assertEqual(self.client.post("/staff/auctions/1/cancel", data={"reason": "x"}).status_code, 403)
        for role in ("staff", "owner"):
            self.login(role)
            for tab in ("new", "relist", "scheduled", "sold"):
                self.assertEqual(self.client.get(f"/staff/items?tab={tab}").status_code, 200)
            self.assertEqual(self.client.post("/staff/auctions/1/cancel", data={"reason": "x"}).status_code, 302)

    def test_only_owner_can_end_an_auction_early(self):
        for role in ("bidder", "staff"):
            self.login(role)
            self.assertEqual(self.client.post("/owner/auctions/1/end").status_code, 403)
        self.login("owner")
        self.assertEqual(self.client.post("/owner/auctions/1/end").status_code, 302)

    def test_signup_page_is_public_and_validates(self):
        from datetime import date
        from app.auth import validate_signup
        self.assertEqual(self.client.get("/signup").status_code, 200)
        good = {"full_name": "Ada Lovelace", "username": "ada_l", "email": "Ada@Example.com", "password": "secret123",
                "confirm": "secret123", "date_of_birth": "2000-01-31", "card_number": "1111 2222 3333 4444",
                "card_exp": "08/29", "card_cvv": "123"}
        errors, v = validate_signup(good, today=date(2026, 12, 5))
        self.assertEqual(errors, [])
        self.assertEqual((v["email"], v["card_last4"]), ("ada@example.com", "4444"))
        for field, bad in [("username", "a!"), ("email", "nope"), ("confirm", "different"),
                           ("date_of_birth", "2010-01-01"), ("card_number", "12ab"), ("card_exp", "01/20"), ("card_cvv", "1")]:
            errors, _ = validate_signup({**good, field: bad}, today=date(2026, 12, 5))
            self.assertTrue(errors, field)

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
