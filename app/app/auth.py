"""Sign-in with Flask-Login, and the role checks every protected route uses.

Access rules (from the design):
  bidder: own bids, wallet, watchlist, offers; can bid
  anyone: browse live auctions, sign up (new accounts are always bidders)
  staff:  items, scheduling, listings, pickup queue, cancelling auctions; cannot see wallets
  owner:  everything staff can do, plus reports
Every protected route uses @role_required(...), so a page is never reachable just by typing its URL.
"""
import re
from datetime import date
from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
import psycopg
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_conn, query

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
        login_id = request.form.get("login", "").strip().lower()      # email or username
        password = request.form.get("password", "")
        row = query("SELECT user_id, role, full_name, email, status, no_show_count, password_hash "
                    "FROM users WHERE lower(email) = %s OR lower(username) = %s", (login_id, login_id), one=True)
        # generated users have password_hash '!' and can never sign in
        ok = row and row["password_hash"].startswith("pbkdf2:") and check_password_hash(row["password_hash"], password)
        if not ok:
            flash("Wrong email/username or password.", "error")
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


# ---------------------------------------------------------------- sign-up
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def card_brand(number):
    """Brand from the first digits (display only; the demo accepts any number)."""
    if number.startswith("4"):
        return "Visa"
    if number[:2] in ("34", "37"):
        return "Amex"
    if number[:2] in ("51", "52", "53", "54", "55") or number.startswith("2"):
        return "Mastercard"
    if number.startswith("6"):
        return "Discover"
    return "Card"


def validate_signup(f, today=None):
    """Check the sign-up form. Returns (errors, clean values). The card is a demo: any digits work,
    only the shape is checked, and only the brand, last 4 digits and expiry are kept."""
    today = today or date.today()
    errors, v = [], {}
    v["full_name"] = " ".join(f.get("full_name", "").split())
    if not 2 <= len(v["full_name"]) <= 80:
        errors.append("Enter your full name.")
    v["username"] = f.get("username", "").strip()
    if not USERNAME_RE.match(v["username"]):
        errors.append("Username must be 3–20 letters, numbers or underscores.")
    v["email"] = f.get("email", "").strip().lower()
    if len(v["email"]) > 254 or not EMAIL_RE.match(v["email"]):
        errors.append("Enter a valid email address.")
    pw = f.get("password", "")
    if len(pw) < 8:
        errors.append("Password must be at least 8 characters.")
    elif pw != f.get("confirm", ""):
        errors.append("The two passwords don't match.")
    v["password"] = pw
    try:
        dob = date.fromisoformat(f.get("date_of_birth", ""))
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if age < 18:
            errors.append("You must be 18 or older to bid.")
        elif age > 120:
            errors.append("Check your date of birth.")
        v["date_of_birth"] = dob
    except ValueError:
        errors.append("Enter your date of birth.")
    number = re.sub(r"[\s-]", "", f.get("card_number", ""))
    if not re.fullmatch(r"\d{12,19}", number):
        errors.append("Card number must be 12–19 digits.")
    v["card_last4"], v["card_brand"] = number[-4:], card_brand(number)
    exp = f.get("card_exp", "").strip()
    m = re.fullmatch(r"(0[1-9]|1[0-2])/(\d{2})", exp)
    if not m:
        errors.append("Card expiry must look like MM/YY.")
    elif (2000 + int(m.group(2)), int(m.group(1))) < (today.year, today.month):
        errors.append("This card has expired.")
    v["card_exp"] = exp
    if not re.fullmatch(r"\d{3,4}", f.get("card_cvv", "").strip()):
        errors.append("CVV must be 3 or 4 digits.")
    return errors, v


@bp.route("/signup", methods=["GET", "POST"])
def signup():
    if current_user.is_authenticated:
        return redirect(url_for(HOME[current_user.role]))
    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        errors, v = validate_signup(request.form)
        if not errors:
            taken = query("SELECT lower(username) = lower(%s) AS same_user, lower(email) = %s AS same_email FROM users "
                          "WHERE lower(username) = lower(%s) OR lower(email) = %s", (v["username"], v["email"], v["username"], v["email"]))
            if any(t["same_user"] for t in taken):
                errors.append("That username is taken.")
            if any(t["same_email"] for t in taken):
                errors.append("An account with that email already exists.")
        if not errors:
            conn = get_conn()
            try:
                # user and wallet in one transaction; the unique indexes catch two sign-ups racing for one name
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute("""INSERT INTO users (role, full_name, username, email, password_hash, date_of_birth,
                                                      card_brand, card_last4, card_exp)
                                   VALUES ('bidder', %s, %s, %s, %s, %s, %s, %s, %s)
                                   RETURNING user_id, role, full_name, email, status, no_show_count""",
                                (v["full_name"], v["username"], v["email"],
                                 generate_password_hash(v["password"], method="pbkdf2:sha256"),
                                 v["date_of_birth"], v["card_brand"], v["card_last4"], v["card_exp"]))
                    row = cur.fetchone()
                    cur.execute("INSERT INTO wallets (user_id) VALUES (%s)", (row["user_id"],))
            except psycopg.errors.UniqueViolation as e:
                which = (e.diag.constraint_name or "")
                errors.append("That username is taken." if "username" in which else "An account with that email already exists.")
            else:
                login_user(User(row))
                flash(f"Welcome, {row['full_name'].split()[0]}! Top up your wallet to start bidding.", "ok")
                return redirect(url_for("bidder.wallet"))
        for e in errors:
            flash(e, "error")
    return render_template("signup.html", form=form)

