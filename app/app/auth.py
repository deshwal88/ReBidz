"""Sign-in with Flask-Login, and the role checks every protected route uses.

Access rules (from the design):
  bidder: own bids, wallet, watchlist, offers; can bid
  staff:  listings, pickup queue (buyer name and contact on pickups only); cannot see wallets
  owner:  everything, including reports
Every protected route uses @role_required(...), so a page is never reachable just by typing its URL.
"""
from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash

from .db import query

bp = Blueprint("auth", __name__)
login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "Please sign in to continue."


class User(UserMixin):
    def __init__(self, row):
        self.id = row["user_id"]
        self.role = row["role"]
        self.full_name = row["full_name"]
        self.email = row["email"]
        self.status = row["status"]
        self.no_show_count = row["no_show_count"]

    @property
    def is_active(self):
        return self.status == "active"


@login_manager.user_loader
def load_user(user_id):
    row = query("SELECT user_id, role, full_name, email, status, no_show_count FROM users WHERE user_id = %s",
                (int(user_id),), one=True)
    return User(row) if row else None


def role_required(*roles):
    """Allow only active, signed-in users with one of these roles; everyone else gets 403."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.status != "active" or current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


HOME = {"bidder": "bidder.browse", "staff": "staff.pickups", "owner": "owner.dashboard"}


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for(HOME[current_user.role]))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        row = query("SELECT user_id, role, full_name, email, status, no_show_count, password_hash "
                    "FROM users WHERE lower(email) = %s", (email,), one=True)
        # generated users have password_hash '!' and can never sign in
        ok = row and row["password_hash"].startswith("pbkdf2:") and check_password_hash(row["password_hash"], password)
        if not ok:
            flash("Wrong email or password.", "error")
        elif row["status"] != "active":
            flash("This account is suspended after three missed pickups.", "error")
        else:
            login_user(User(row))
            return redirect(request.args.get("next") or url_for(HOME[row["role"]]))
    return render_template("login.html")


@bp.route("/logout")
def logout():
    logout_user()
    return redirect(url_for("bidder.browse"))
