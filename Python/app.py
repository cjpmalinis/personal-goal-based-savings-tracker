import os
import re
import sqlite3
import psycopg2
from psycopg2.extras import DictCursor
from datetime import date, datetime, timedelta
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, g)
from markupsafe import Markup, escape
from werkzeug.security import generate_password_hash, check_password_hash

# Shared choices used by forms, transaction validation and analytics.
SECURITY_QUESTIONS = [
    "What was the name of your first pet?",
    "What is your mother's maiden name?",
    "What city were you born in?",
    "What was your first school's name?",
    "What is your favorite food?",
]
ACCOUNT_TYPES = {"bank": "Bank", "digital": "Digital Bank", "cash": "Cash"}
ACCOUNT_ICONS = {"bank": "bank", "digital": "card", "cash": "cash"}
CATEGORIES = {
    "income": "Income",
    "expense": "Expense",
    "investment": "Investment",
    "savings": "Savings",
    "emergency": "Emergency fund",
}
CHART_COLORS = {
    "income": "#1fa463",
    "expense": "#e5484d",
    "investment": "#3b82f6",
    "savings": "#f5a524",
    "emergency": "#8b5cf6",
}
TIERS = [(1_000_000, "₱1M"), (5_000_000, "₱5M"), (10_000_000, "₱10M")]
PERIODS = {
    "week": ("1 Week", 7, "day"),
    "2weeks": ("2 Weeks", 14, "day"),
    "month": ("1 Month", 30, "day"),
    "quarter": ("Quarterly", 91, "week"),
    "year": ("1 Year", 365, "month"),
    "2years": ("2 Years", 730, "month"),
    "5years": ("5 Years", 1825, "month"),
    "10years": ("10 Years", 3650, "year"),
}

# HTML and CSS live in the Web folder (one level up from this file)
app = Flask(__name__, template_folder="../Web", static_folder="../Web")
if os.environ.get("RENDER") and not os.environ.get("SECRET_KEY"):
    raise RuntimeError("SECRET_KEY is missing. Configure it in Render environment variables.")
app.secret_key = os.environ.get("SECRET_KEY", "local-development-only-change-me")

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "savings.db")
DATABASE_URL = os.environ.get("DATABASE_URL")


class CursorAdapter:
    def __init__(self, cursor, lastrowid=None):
        self.cursor = cursor
        self.lastrowid = lastrowid

    def fetchone(self):
        row = self.cursor.fetchone()
        return row

    def fetchall(self):
        return self.cursor.fetchall()

    def __iter__(self):
        return iter(self.cursor)


class DBAdapter:
    def __init__(self):
        self.is_pg = bool(DATABASE_URL)
        if self.is_pg:
            self.conn = psycopg2.connect(DATABASE_URL, sslmode="require", cursor_factory=DictCursor,
                                         connect_timeout=15)
        else:
            self.conn = sqlite3.connect(DB)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql, params=()):
        if not self.is_pg:
            return self.conn.execute(sql, params)
        sql = sql.replace("datetime('now','localtime')", "CURRENT_TIMESTAMP")
        sql = sql.replace("id IS NOT ?", "id IS DISTINCT FROM ?")
        sql = sql.replace("name COLLATE NOCASE", "lower(name)")
        cur = self.conn.cursor()
        lastrowid = None
        if sql.lstrip().upper().startswith("INSERT") and "RETURNING" not in sql.upper():
            cur.execute(sql.replace("?", "%s") + " RETURNING id", params)
            row = cur.fetchone()
            lastrowid = row["id"] if row else None
        else:
            cur.execute(sql.replace("?", "%s"), params)
        return CursorAdapter(cur, lastrowid)

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


def db():
    if "db" not in g:
        g.db = DBAdapter()
    return g.db


def init_db():
    if DATABASE_URL:
        conn = psycopg2.connect(DATABASE_URL, sslmode="require", cursor_factory=DictCursor,
                                connect_timeout=15)
        try:
            with conn.cursor() as c:
                c.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id BIGSERIAL PRIMARY KEY,
                        email TEXT UNIQUE,
                        password_hash TEXT NOT NULL,
                        first_name TEXT DEFAULT '',
                        last_name TEXT DEFAULT '',
                        security_question TEXT DEFAULT '',
                        security_answer_hash TEXT DEFAULT ''
                    );
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT;
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT;
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name TEXT DEFAULT '';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name TEXT DEFAULT '';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS security_question TEXT DEFAULT '';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS security_answer_hash TEXT DEFAULT '';
                    CREATE UNIQUE INDEX IF NOT EXISTS users_email_unique ON users(email);
                    CREATE TABLE IF NOT EXISTS accounts (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        name TEXT NOT NULL,
                        type TEXT NOT NULL CHECK(type IN ('bank','digital','cash')),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE IF NOT EXISTS goals (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        name TEXT NOT NULL,
                        target DOUBLE PRECISION NOT NULL CHECK(target > 0),
                        achieved INTEGER DEFAULT 0,
                        achieved_at TIMESTAMP
                    );
                    ALTER TABLE goals ADD COLUMN IF NOT EXISTS achieved INTEGER DEFAULT 0;
                    ALTER TABLE goals ADD COLUMN IF NOT EXISTS achieved_at TIMESTAMP;
                    CREATE TABLE IF NOT EXISTS transactions (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        account_id BIGINT REFERENCES accounts(id),
                        kind TEXT NOT NULL CHECK(kind IN ('deposit','withdraw')),
                        amount DOUBLE PRECISION NOT NULL CHECK(amount > 0),
                        note TEXT DEFAULT '',
                        category TEXT DEFAULT 'savings',
                        goal_id BIGINT REFERENCES goals(id) ON DELETE SET NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    ALTER TABLE transactions ADD COLUMN IF NOT EXISTS account_id BIGINT;
                    ALTER TABLE transactions ADD COLUMN IF NOT EXISTS category TEXT DEFAULT 'savings';
                    ALTER TABLE transactions ADD COLUMN IF NOT EXISTS goal_id BIGINT;
                    ALTER TABLE transactions ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;
                """)
                # Preserve legacy username-based accounts by assigning a synthetic email.
                c.execute("SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                          "WHERE table_schema=current_schema() AND table_name='users' AND column_name='username')")
                has_legacy_username = c.fetchone()[0]
                if has_legacy_username:
                    c.execute("UPDATE users SET email = lower(username) || '@legacy.local' "
                              "WHERE email IS NULL OR email=''")
                c.execute("""
                    INSERT INTO accounts(user_id,name,type)
                    SELECT DISTINCT t.user_id, 'Cash', 'cash'
                    FROM transactions t
                    WHERE t.account_id IS NULL
                    AND NOT EXISTS (
                        SELECT 1 FROM accounts a WHERE a.user_id=t.user_id AND a.type='cash'
                    )
                """)
                c.execute("""
                    UPDATE transactions t SET account_id=a.id
                    FROM accounts a
                    WHERE t.account_id IS NULL AND a.user_id=t.user_id AND a.type='cash'
                """)
                c.execute("""
                    UPDATE transactions SET category='expense'
                    WHERE category='goal' OR (goal_id IS NOT NULL AND category='savings')
                """)
                # One-time, explicit fresh-start reset requested by the project owner.
                # The migration marker prevents later deploys/restarts from clearing new data.
                c.execute("""
                    CREATE TABLE IF NOT EXISTS app_migrations (
                        migration_key TEXT PRIMARY KEY,
                        applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                c.execute(
                    "INSERT INTO app_migrations(migration_key) VALUES (%s) "
                    "ON CONFLICT (migration_key) DO NOTHING RETURNING migration_key",
                    ("2026-12-08-reset-all-user-data",)
                )
                if c.fetchone():
                    c.execute("TRUNCATE TABLE transactions, goals, accounts, users "
                              "RESTART IDENTITY CASCADE")
            conn.commit()
        finally:
            conn.close()
    else:
        with sqlite3.connect(DB) as c:
            c.execute("PRAGMA foreign_keys = ON")
            c.executescript(SCHEMA)
            if "username" in _cols(c, "users") and "email" not in _cols(c, "users"):
                c.execute("ALTER TABLE users RENAME COLUMN username TO email")
            if "username" not in _cols(c, "users"):
                c.execute("ALTER TABLE users ADD COLUMN username TEXT")
            for table, col, ddl in (
                ("users", "first_name", "TEXT DEFAULT ''"), ("users", "last_name", "TEXT DEFAULT ''"),
                ("users", "security_question", "TEXT DEFAULT ''"),
                ("users", "security_answer_hash", "TEXT DEFAULT ''"),
                ("transactions", "goal_id", "INTEGER"), ("transactions", "account_id", "INTEGER"),
                ("transactions", "category", "TEXT DEFAULT 'savings'"),
                ("goals", "achieved", "INTEGER DEFAULT 0"), ("goals", "achieved_at", "TEXT")):
                if col not in _cols(c, table):
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            for (uid,) in c.execute("SELECT DISTINCT user_id FROM transactions WHERE account_id IS NULL").fetchall():
                cur = c.execute("INSERT INTO accounts(user_id,name,type) VALUES(?,?,?)", (uid, "Cash", "cash"))
                c.execute("UPDATE transactions SET account_id=? WHERE user_id=? AND account_id IS NULL",
                          (cur.lastrowid, uid))
            c.execute("UPDATE transactions SET category='expense' "
                      "WHERE category='goal' OR (goal_id IS NOT NULL AND category='savings')")


init_db()


def get_user():
    if "user" not in g:
        uid = session.get("user_id")
        g.user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    return g.user


@app.context_processor
def inject_globals():
    return {"current_user": get_user(), "CATEGORIES": CATEGORIES,
            "ACCOUNT_TYPES": ACCOUNT_TYPES, "ACCOUNT_ICONS": ACCOUNT_ICONS}


@app.template_global("icon")
def icon(name, cls=""):
    """Inline SVG icon from the sprite in Web/_sprite.html, e.g. {{ icon('bank', 'sm') }}"""
    return Markup(f'<svg class="icon {escape(cls)}" aria-hidden="true"><use href="#i-{escape(name)}"/></svg>')


@app.template_filter("peso")
def peso(v):
    return f"₱{v:,.2f}"


@app.template_filter("dt")
def fmt_dt(v):
    """'2026-12-07 20:58:13' -> 'December 7, 2026 20:58'"""
    try:
        d = v if isinstance(v, datetime) else datetime.strptime(str(v or "")[:19], "%Y-%m-%d %H:%M:%S")
        return f"{d:%B} {d.day}, {d.year} {d:%H:%M}"
    except ValueError:
        return v or ""


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if get_user() is None:
            session.clear()
            return redirect(url_for("index"))
        return f(*a, **kw)
    return wrapper


def clean(v):
    return (v or "").strip()[:50]


def norm(v):
    return (v or "").strip().lower()


def valid_email(v):
    return len(v) <= 254 and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v) is not None


def parse_amount(raw):
    try:
        v = round(float(raw), 2)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def signed(kind, amount):
    return amount if kind == "deposit" else -amount


_SUM = "COALESCE(SUM(CASE WHEN kind='deposit' THEN amount ELSE -amount END),0)"


def total_balance(uid):
    return round(db().execute(f"SELECT {_SUM} FROM transactions WHERE user_id=?", (uid,)).fetchone()[0], 2)


def account_balance(aid, exclude_tx=None):
    return round(db().execute(f"SELECT {_SUM} FROM transactions WHERE account_id=? AND id IS NOT ?",
                              (aid, exclude_tx)).fetchone()[0], 2)


def category_net(uid, cat):
    return round(db().execute(f"SELECT {_SUM} FROM transactions WHERE user_id=? AND category=?",
                              (uid, cat)).fetchone()[0], 2)


def get_owned(table, item_id):
    return db().execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?",
                        (item_id, session["user_id"])).fetchone()


def user_accounts(uid):
    return db().execute(
        "SELECT * FROM accounts WHERE user_id=? ORDER BY CASE type WHEN 'bank' THEN 1 "
        "WHEN 'digital' THEN 2 ELSE 3 END, name COLLATE NOCASE", (uid,)).fetchall()


def goal_parts(gid):
    return [dict(r) for r in db().execute(
        "SELECT a.name AS name, a.type AS type, t.amount AS amount FROM transactions t "
        "LEFT JOIN accounts a ON a.id=t.account_id WHERE t.goal_id=? ORDER BY t.id", (gid,))]


def unachieve(gid):
    """Undo an achieved goal: the money goes back to the accounts it came from."""
    db().execute("DELETE FROM transactions WHERE goal_id=?", (gid,))
    db().execute("UPDATE goals SET achieved=0, achieved_at=NULL WHERE id=?", (gid,))


def mission(title, icon, value):
    stars = [{"label": lbl, "reached": value >= amt} for amt, lbl in TIERS]
    nxt = next(((amt, lbl) for amt, lbl in TIERS if value < amt), None)
    return {"title": title, "icon": icon, "value": value, "stars": stars,
            "earned": sum(s["reached"] for s in stars),
            "next_label": nxt[1] if nxt else None,
            "pct": 100 if not nxt else max(0, min(100, round(value / nxt[0] * 100)))}


# ---------- auth ----------
@app.route("/")
def index():
    if get_user():
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if get_user():
        return redirect(url_for("dashboard"))

    def page():
        return render_template("signup.html", questions=SECURITY_QUESTIONS, form=request.form)

    if request.method == "GET":
        return page()
    f = request.form
    first, last = clean(f.get("first_name")), clean(f.get("last_name"))
    email, password = norm(f.get("email")), f.get("password", "")
    question, answer = f.get("security_question"), norm(f.get("security_answer"))
    if not (first and last and answer) or question not in SECURITY_QUESTIONS:
        flash("Please fill in every field.", "danger")
    elif not valid_email(email):
        flash("Enter a valid email address.", "danger")
    elif len(password) < 6:
        flash("Password must be at least 6 characters.", "danger")
    elif password != f.get("confirm_password"):
        flash("Passwords do not match.", "danger")
    else:
        try:
            cur = db().execute(
                "INSERT INTO users(email,password_hash,first_name,last_name,"
                "security_question,security_answer_hash) VALUES(?,?,?,?,?,?)",
                (email, generate_password_hash(password), first, last,
                 question, generate_password_hash(answer)))
            db().commit()
        except (sqlite3.IntegrityError, psycopg2.IntegrityError):
            flash("An account with that email already exists.", "danger")
            return page()
        session["user_id"] = cur.lastrowid
        flash("Account created! Add a bank, digital bank or cash to get started.", "success")
        return redirect(url_for("dashboard"))
    return page()


@app.route("/login", methods=["POST"])
def login():
    login_id = norm(request.form.get("email"))
    user = db().execute("SELECT * FROM users WHERE lower(email)=? OR lower(COALESCE(username,''))=?",
                        (login_id, login_id)).fetchone()
    if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
        session["user_id"] = user["id"]
        return redirect(url_for("dashboard"))
    flash("Invalid email or password.", "danger")
    return redirect(url_for("index"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "GET":
        return render_template("forgot.html", user=None)
    email = norm(request.form.get("email"))
    user = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not user or not user["security_answer_hash"]:
        flash("No recoverable account found for that email.", "danger")
        return render_template("forgot.html", user=None)
    if request.form.get("step") != "reset":
        return render_template("forgot.html", user=user)
    new, confirm = request.form.get("new_password", ""), request.form.get("confirm_password", "")
    if not check_password_hash(user["security_answer_hash"], norm(request.form.get("answer"))):
        flash("That answer is incorrect.", "danger")
    elif len(new) < 6:
        flash("New password must be at least 6 characters.", "danger")
    elif new != confirm:
        flash("Passwords do not match.", "danger")
    else:
        db().execute("UPDATE users SET password_hash=? WHERE id=?",
                     (generate_password_hash(new), user["id"]))
        db().commit()
        flash("Password reset! You can log in now.", "success")
        return redirect(url_for("index"))
    return render_template("forgot.html", user=user)


# ---------- account settings ----------
@app.route("/account")
@login_required
def account():
    return render_template("account.html", questions=SECURITY_QUESTIONS)


@app.route("/account/profile", methods=["POST"])
@login_required
def update_profile():
    first, last = clean(request.form.get("first_name")), clean(request.form.get("last_name"))
    email = norm(request.form.get("email"))
    if not (first and last):
        flash("First name and last name are required.", "danger")
    elif not valid_email(email):
        flash("Enter a valid email address.", "danger")
    else:
        try:
            db().execute("UPDATE users SET first_name=?, last_name=?, email=? WHERE id=?",
                         (first, last, email, session["user_id"]))
            db().commit()
            flash("Profile updated.", "success")
        except (sqlite3.IntegrityError, psycopg2.IntegrityError):
            flash("That email is already used by another account.", "danger")
    return redirect(url_for("account"))


@app.route("/account/password", methods=["POST"])
@login_required
def change_password():
    f, user = request.form, get_user()
    if not check_password_hash(user["password_hash"], f.get("current_password", "")):
        flash("Current password is incorrect.", "danger")
    elif len(f.get("new_password", "")) < 6:
        flash("New password must be at least 6 characters.", "danger")
    elif f.get("new_password") != f.get("confirm_password"):
        flash("New passwords do not match.", "danger")
    else:
        db().execute("UPDATE users SET password_hash=? WHERE id=?",
                     (generate_password_hash(f["new_password"]), user["id"]))
        db().commit()
        flash("Password changed.", "success")
    return redirect(url_for("account"))


@app.route("/account/security", methods=["POST"])
@login_required
def update_security():
    f, user = request.form, get_user()
    answer = norm(f.get("security_answer"))
    if not check_password_hash(user["password_hash"], f.get("current_password", "")):
        flash("Current password is incorrect.", "danger")
    elif f.get("security_question") not in SECURITY_QUESTIONS or not answer:
        flash("Choose a question and enter an answer.", "danger")
    else:
        db().execute("UPDATE users SET security_question=?, security_answer_hash=? WHERE id=?",
                     (f["security_question"], generate_password_hash(answer), user["id"]))
        db().commit()
        flash("Recovery question updated.", "success")
    return redirect(url_for("account"))


# ---------- dashboard ----------
@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    total = total_balance(uid)
    accounts = [{**dict(a), "balance": account_balance(a["id"])} for a in user_accounts(uid)]
    txs = db().execute(
        "SELECT t.*, a.name AS account_name, a.type AS account_type, g.name AS goal_name "
        "FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id "
        "LEFT JOIN goals g ON g.id=t.goal_id WHERE t.user_id=? "
        "ORDER BY t.created_at DESC, t.id DESC", (uid,)).fetchall()
    goals, achieved = [], []
    for gl in db().execute("SELECT * FROM goals WHERE user_id=? ORDER BY id", (uid,)):
        if gl["achieved"]:
            parts = goal_parts(gl["id"])
            achieved.append({**dict(gl), "parts": parts, "spent": round(sum(p["amount"] for p in parts), 2)})
        else:
            pct = max(0, min(100, total / gl["target"] * 100))
            goals.append({**dict(gl), "pct": round(pct), "left": round(gl["target"] - total, 2)})
    achieved.sort(key=lambda x: x["achieved_at"] or "", reverse=True)
    missions = [mission("Savings", "bag", total),
                mission("Investment", "coins", category_net(uid, "investment")),
                mission("Emergency Fund", "wallet", category_net(uid, "emergency"))]
    return render_template("dashboard.html", balance=total, accounts=accounts, txs=txs,
                           goals=goals, achieved=achieved, missions=missions)


# ---------- bank / digital bank / cash accounts ----------
@app.route("/accounts/add", methods=["POST"])
@login_required
def add_account():
    kind, name = request.form.get("type"), clean(request.form.get("name"))[:40]
    if kind not in ACCOUNT_TYPES or not name:
        flash("Choose a type and enter a name.", "danger")
    else:
        db().execute("INSERT INTO accounts(user_id,name,type) VALUES(?,?,?)", (session["user_id"], name, kind))
        db().commit()
        flash(f"{ACCOUNT_TYPES[kind]} “{name}” added.", "success")
    return redirect(url_for("dashboard"))


@app.route("/accounts/<int:aid>/rename", methods=["POST"])
@login_required
def rename_account(aid):
    name = clean(request.form.get("name"))[:40]
    if get_owned("accounts", aid) and name:
        db().execute("UPDATE accounts SET name=? WHERE id=?", (name, aid))
        db().commit()
        flash("Account renamed.", "success")
    return redirect(url_for("dashboard"))


@app.route("/accounts/<int:aid>/delete", methods=["POST"])
@login_required
def delete_account(aid):
    if get_owned("accounts", aid):
        db().execute("DELETE FROM transactions WHERE account_id=?", (aid,))
        db().execute("DELETE FROM accounts WHERE id=?", (aid,))
        # a goal whose payments disappeared goes back to active
        db().execute("UPDATE goals SET achieved=0, achieved_at=NULL WHERE user_id=? AND achieved=1 AND id NOT IN "
                     "(SELECT goal_id FROM transactions WHERE goal_id IS NOT NULL)", (session["user_id"],))
        db().commit()
        flash("Account deleted.", "info")
    return redirect(url_for("dashboard"))


@app.route("/accounts/<int:aid>/transaction", methods=["POST"])
@login_required
def account_transaction(aid):
    acct = get_owned("accounts", aid)
    if not acct:
        return redirect(url_for("dashboard"))
    kind, category = request.form.get("kind"), request.form.get("category")
    amount = parse_amount(request.form.get("amount"))
    if kind not in ("deposit", "withdraw") or amount is None or category not in CATEGORIES:
        flash("Enter a valid amount and choose a category.", "danger")
    elif kind == "withdraw" and account_balance(aid) < amount:
        flash(f"{acct['name']} only has {peso(account_balance(aid))}.", "danger")
    else:
        db().execute("INSERT INTO transactions(user_id,account_id,kind,amount,note,category) VALUES(?,?,?,?,?,?)",
                     (session["user_id"], aid, kind, amount, request.form.get("note", "").strip(), category))
        db().commit()
        flash("Transaction saved.", "success")
    return redirect(url_for("dashboard"))


# ---------- history (edit / delete a transaction) ----------
@app.route("/transactions/<int:tid>/edit", methods=["GET", "POST"])
@login_required
def edit_transaction(tid):
    uid, tx = session["user_id"], get_owned("transactions", tid)
    if not tx or tx["goal_id"]:
        flash("Goal payments can't be edited. Use Undo in the Achieved section instead.", "info")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        kind, category = request.form.get("kind"), request.form.get("category")
        amount = parse_amount(request.form.get("amount"))
        raw = request.form.get("account_id", "")
        acct = get_owned("accounts", int(raw)) if raw.isdigit() else None
        if kind not in ("deposit", "withdraw") or amount is None or category not in CATEGORIES or not acct:
            flash("Enter a valid amount, account and category.", "danger")
        elif ((tx["account_id"] != acct["id"] and account_balance(tx["account_id"], tid) < 0)
              or account_balance(acct["id"], tid) + signed(kind, amount) < 0):
            flash("That change would make an account balance negative.", "danger")
        else:
            db().execute("UPDATE transactions SET account_id=?, kind=?, amount=?, note=?, category=? WHERE id=?",
                         (acct["id"], kind, amount, request.form.get("note", "").strip(), category, tid))
            db().commit()
            flash("Transaction updated.", "success")
            return redirect(url_for("dashboard"))
    return render_template("edit.html", item=tx, what="transaction", accounts=user_accounts(uid))


@app.route("/transactions/<int:tid>/delete", methods=["POST"])
@login_required
def delete_transaction(tid):
    tx = get_owned("transactions", tid)
    if tx and not tx["goal_id"]:
        if account_balance(tx["account_id"], tid) < 0:
            flash("Deleting this would make an account balance negative.", "danger")
        else:
            db().execute("DELETE FROM transactions WHERE id=?", (tid,))
            db().commit()
            flash("Transaction deleted.", "info")
    return redirect(url_for("dashboard"))


# ---------- goals ----------
@app.route("/goals/add", methods=["POST"])
@login_required
def add_goal():
    name = request.form.get("name", "").strip()
    target = parse_amount(request.form.get("target"))
    if not name or target is None:
        flash("Enter a goal name and a target amount greater than 0.", "danger")
    else:
        db().execute("INSERT INTO goals(user_id,name,target) VALUES(?,?,?)", (session["user_id"], name, target))
        db().commit()
        flash("Goal added.", "success")
    return redirect(url_for("dashboard"))


@app.route("/goals/<int:gid>/edit", methods=["GET", "POST"])
@login_required
def edit_goal(gid):
    goal = get_owned("goals", gid)
    if not goal:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        target = parse_amount(request.form.get("target"))
        if not name or target is None:
            flash("Enter a goal name and a target amount greater than 0.", "danger")
        else:
            db().execute("UPDATE goals SET name=?, target=? WHERE id=?", (name, target, gid))
            db().commit()
            flash("Goal updated.", "success")
            return redirect(url_for("dashboard"))
    return render_template("edit.html", item=goal, what="goal")


@app.route("/goals/<int:gid>/delete", methods=["POST"])
@login_required
def delete_goal(gid):
    if get_owned("goals", gid):
        db().execute("UPDATE transactions SET goal_id=NULL WHERE goal_id=?", (gid,))  # keep the history
        db().execute("DELETE FROM goals WHERE id=?", (gid,))
        db().commit()
        flash("Goal deleted.", "info")
    return redirect(url_for("dashboard"))


@app.route("/goals/<int:gid>/achieve", methods=["POST"])
@login_required
def achieve_goal(gid):
    goal = get_owned("goals", gid)
    if not goal or goal["achieved"]:
        return redirect(url_for("dashboard"))
    ids = list(dict.fromkeys(request.form.getlist("accounts")))
    alloc, error = [], None
    for raw in ids:
        acct = get_owned("accounts", int(raw)) if raw.isdigit() else None
        if not acct:
            error = "Choose a valid bank, digital bank or cash."
            break
        amt = parse_amount(request.form.get(f"amount_{raw}"))
        if amt is None and len(ids) == 1:
            amt = goal["target"]
        if amt is None:
            error = f"Enter an amount for {acct['name']}."
            break
        if amt > account_balance(acct["id"]) + 0.001:
            error = f"{acct['name']} only has {peso(account_balance(acct['id']))}."
            break
        alloc.append((acct["id"], amt))
    if not error and not alloc:
        error = "Choose at least one bank, digital bank or cash."
    if not error and abs(sum(a for _, a in alloc) - goal["target"]) > 0.01:
        error = f"The amounts must add up to the goal price, {peso(goal['target'])}."
    if error:
        flash(error, "danger")
        return redirect(url_for("dashboard"))
    for aid, amt in alloc:
        db().execute("INSERT INTO transactions(user_id,account_id,kind,amount,note,category,goal_id) "
                     "VALUES(?,?,?,?,?,?,?)",
                     (session["user_id"], aid, "withdraw", amt, f"Goal achieved: {goal['name']}", "expense", gid))
    db().execute("UPDATE goals SET achieved=1, achieved_at=datetime('now','localtime') WHERE id=?", (gid,))
    db().commit()
    flash(f"🎉 Goal achieved: {goal['name']}!", "success")
    return redirect(url_for("dashboard"))


@app.route("/goals/<int:gid>/unachieve", methods=["POST"])
@login_required
def unachieve_goal(gid):
    if get_owned("goals", gid):
        unachieve(gid)
        db().commit()
        flash("Goal moved back to your active goals and the money was returned.", "info")
    return redirect(url_for("dashboard"))


# ---------- analytics / summary ----------
def bucket_of(d, gran):
    if gran == "day":
        return d
    if gran == "week":
        return d - timedelta(days=d.weekday())
    if gran == "month":
        return d.replace(day=1)
    if gran == "quarter":
        return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)
    return date(d.year, 1, 1)


def bucket_label(b, gran):
    if gran == "day":
        return f"{b:%b} {b.day}"
    if gran == "week":
        return f"Wk {b:%b} {b.day}"
    if gran == "month":
        return f"{b:%b %Y}"
    if gran == "quarter":
        return f"Q{(b.month - 1) // 3 + 1} {b.year}"
    return str(b.year)


@app.route("/analytics")
@login_required
def analytics():
    uid = session["user_id"]
    key = request.args.get("period", "month")
    if key not in PERIODS:
        key = "month"
    label, days, gran = PERIODS[key]
    today = date.today()
    start = today - timedelta(days=days - 1)

    buckets, seen, d = [], set(), start
    while d <= today:
        b = bucket_of(d, gran)
        if b not in seen:
            seen.add(b)
            buckets.append(b)
        d += timedelta(days=1)
    idx = {b: i for i, b in enumerate(buckets)}
    series = {c: [0.0] * len(buckets) for c in CATEGORIES}

    goal_spent, expense_notes, biggest = 0.0, {}, None
    rows = db().execute("SELECT kind, amount, category, note, created_at, goal_id FROM transactions "
                        "WHERE user_id=? AND date(created_at) >= ?", (uid, start.isoformat())).fetchall()
    for r in rows:
        day = (r["created_at"].date() if isinstance(r["created_at"], datetime) else datetime.strptime(str(r["created_at"])[:10], "%Y-%m-%d").date())
        if day > today:
            continue
        cat, inflow = r["category"], r["kind"] == "deposit"
        if r["goal_id"]:
            goal_spent += r["amount"] if not inflow else -r["amount"]   # also counted as an expense below
        if cat not in series:
            continue
        val = r["amount"] if (inflow != (cat == "expense")) else -r["amount"]
        series[cat][idx[bucket_of(day, gran)]] += val
        if cat == "expense" and not inflow:
            k = (r["note"] or "").strip() or "(no note)"
            expense_notes[k] = expense_notes.get(k, 0) + r["amount"]
            if biggest is None or r["amount"] > biggest["amount"]:
                biggest = {"amount": r["amount"], "note": k, "date": r["created_at"]}
    series = {c: [round(v, 2) for v in vals] for c, vals in series.items()}
    totals = {c: round(sum(v), 2) for c, v in series.items()}
    income, expense = totals["income"], totals["expense"]

    chart = {"labels": [bucket_label(b, gran) for b in buckets],
             "datasets": [{"key": c, "label": CATEGORIES[c], "color": CHART_COLORS[c], "data": series[c]}
                          for c in CATEGORIES]}

    accounts = [{**dict(a), "balance": account_balance(a["id"])} for a in user_accounts(uid)]
    by_type = {t: round(sum(a["balance"] for a in accounts if a["type"] == t), 2) for t in ACCOUNT_TYPES}
    dist = {"labels": [a["name"] for a in accounts if a["balance"] > 0],
            "data": [a["balance"] for a in accounts if a["balance"] > 0]}

    achieved = []
    for gl in db().execute("SELECT * FROM goals WHERE user_id=? AND achieved=1 AND date(achieved_at) >= ? "
                           "ORDER BY achieved_at DESC", (uid, start.isoformat())):
        parts = goal_parts(gl["id"])
        achieved.append({**dict(gl), "parts": parts, "spent": round(sum(p["amount"] for p in parts), 2)})

    summary = {
        "income": income, "expense": expense, "net": round(income - expense, 2),
        "rate": round((income - expense) / income * 100) if income > 0 else None,
        "avg_daily": round(expense / days, 2), "invested": totals["investment"],
        "saved": totals["savings"], "emergency": totals["emergency"],
        "goal_spent": round(goal_spent, 2), "goals_count": len(achieved),
        "top_expenses": sorted(expense_notes.items(), key=lambda kv: -kv[1])[:5],
        "biggest": biggest, "total": total_balance(uid),
    }
    return render_template("analytics.html", period=key, period_label=label,
                           periods=[(k, v[0]) for k, v in PERIODS.items()], chart=chart,
                           summary=summary, by_type=by_type, dist=dist, achieved=achieved,
                           accounts=accounts, colors=CHART_COLORS)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5001)), debug=False)
