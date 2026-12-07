import os
import sqlite3
import psycopg2
from psycopg2.extras import RealDictCursor
import secrets
import hashlib
from datetime import timedelta
from functools import wraps
from datetime import datetime
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g
)
from werkzeug.security import generate_password_hash, check_password_hash

# Flask looks for the HTML files in the Web folder.
app = Flask(__name__, template_folder="../Web", static_folder="../Web", static_url_path="/static")

# Production requires a SECRET_KEY environment variable.
app.secret_key = os.environ.get("SECRET_KEY") or "local-development-only-change-me"
DATABASE_URL = os.environ.get("DATABASE_URL")
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "savings.db")


class DatabaseConnection:
    """Small compatibility wrapper so the same app can use SQLite locally
    and PostgreSQL in production. Application queries use ? placeholders."""
    def __init__(self):
        self.is_postgres = bool(DATABASE_URL)
        if self.is_postgres:
            self.connection = psycopg2.connect(
                DATABASE_URL,
                sslmode="require",
                cursor_factory=RealDictCursor,
                connect_timeout=15
            )
        else:
            self.connection = sqlite3.connect(DB)
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA foreign_keys = ON")

    def execute(self, query, params=()):
        if self.is_postgres:
            cursor = self.connection.cursor()
            cursor.execute(query.replace("?", "%s"), params)
            return cursor
        return self.connection.execute(query, params)

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()


def db():
    if "db" not in g:
        g.db = DatabaseConnection()
    return g.db


def initialize_database():
    """Create the matching schema in PostgreSQL (hosted) or SQLite (local)."""
    if DATABASE_URL:
        if os.environ.get("RENDER") and not os.environ.get("SECRET_KEY"):
            raise RuntimeError("SECRET_KEY must be configured in the hosting environment.")
        connection = psycopg2.connect(DATABASE_URL, sslmode="require", connect_timeout=15)
        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id BIGSERIAL PRIMARY KEY,
                        username TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS goals (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        name TEXT NOT NULL,
                        target DOUBLE PRECISION NOT NULL CHECK(target > 0),
                        deadline TEXT DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS transactions (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        goal_id BIGINT REFERENCES goals(id) ON DELETE SET NULL,
                        kind TEXT NOT NULL CHECK(kind IN ('deposit', 'withdraw')),
                        amount DOUBLE PRECISION NOT NULL CHECK(amount > 0),
                        note TEXT DEFAULT '',
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE IF NOT EXISTS password_reset_tokens (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        token_hash TEXT NOT NULL UNIQUE,
                        expires_at TEXT NOT NULL,
                        used INTEGER NOT NULL DEFAULT 0
                    );
                """)
            connection.commit()
        finally:
            connection.close()
    else:
        with sqlite3.connect(DB) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS goals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    target REAL NOT NULL CHECK(target > 0),
                    deadline TEXT DEFAULT '',
                    FOREIGN KEY(user_id) REFERENCES users(id)
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    goal_id INTEGER,
                    kind TEXT NOT NULL CHECK(kind IN ('deposit', 'withdraw')),
                    amount REAL NOT NULL CHECK(amount > 0),
                    note TEXT DEFAULT '',
                    created_at TEXT DEFAULT (datetime('now', 'localtime')),
                    FOREIGN KEY(user_id) REFERENCES users(id),
                    FOREIGN KEY(goal_id) REFERENCES goals(id)
                );
                CREATE TABLE IF NOT EXISTS password_reset_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    expires_at TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                );
            """)
            goal_columns = [row[1] for row in connection.execute("PRAGMA table_info(goals)")]
            if "deadline" not in goal_columns:
                connection.execute("ALTER TABLE goals ADD COLUMN deadline TEXT DEFAULT ''")
            transaction_columns = [row[1] for row in connection.execute("PRAGMA table_info(transactions)")]
            if "goal_id" not in transaction_columns:
                connection.execute("ALTER TABLE transactions ADD COLUMN goal_id INTEGER")


@app.teardown_appcontext
def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def initialize_database():
    """Create tables and add new columns to older project databases."""
    with sqlite3.connect(DB) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)

        goal_columns = [row[1] for row in connection.execute("PRAGMA table_info(goals)")]
        if "deadline" not in goal_columns:
            connection.execute("ALTER TABLE goals ADD COLUMN deadline TEXT DEFAULT ''")

        transaction_columns = [
            row[1] for row in connection.execute("PRAGMA table_info(transactions)")
        ]
        if "goal_id" not in transaction_columns:
            connection.execute("ALTER TABLE transactions ADD COLUMN goal_id INTEGER")


initialize_database()


@app.template_filter("peso")
def peso(value):
    return f"₱{float(value or 0):,.2f}"


def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("index"))
        return function(*args, **kwargs)
    return wrapper


def parse_amount(raw_value):
    try:
        amount = round(float(raw_value), 2)
        if amount > 0:
            return amount
    except (TypeError, ValueError):
        pass
    return None


def get_owned(table, item_id):
    # The user_id condition prevents one account from accessing another
    # account's records by changing an ID in the URL.
    allowed_tables = {"goals", "transactions"}
    if table not in allowed_tables:
        return None

    return db().execute(
        f"SELECT * FROM {table} WHERE id = ? AND user_id = ?",
        (item_id, session["user_id"])
    ).fetchone()


def goal_balance(goal_id):
    row = db().execute(
        """
        SELECT COALESCE(SUM(
            CASE WHEN kind = 'deposit' THEN amount ELSE -amount END
        ), 0) AS total
        FROM transactions
        WHERE goal_id = ?
        """,
        (goal_id,)
    ).fetchone()
    return round(row["total"], 2)


def total_savings(user_id):
    row = db().execute(
        """
        SELECT COALESCE(SUM(
            CASE WHEN kind = 'deposit' THEN amount ELSE -amount END
        ), 0) AS total
        FROM transactions
        WHERE user_id = ?
        """,
        (user_id,)
    ).fetchone()
    return round(row["total"], 2)


def transaction_balance_after_excluding(transaction_id, goal_id):
    row = db().execute(
        """
        SELECT COALESCE(SUM(
            CASE WHEN kind = 'deposit' THEN amount ELSE -amount END
        ), 0) AS total
        FROM transactions
        WHERE goal_id = ? AND id != ?
        """,
        (goal_id, transaction_id)
    ).fetchone()
    return round(row["total"], 2)


def valid_deadline(value):
    value = (value or "").strip()
    if not value:
        return ""
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return value
    except ValueError:
        return None



def hash_reset_token(token):
    """Store only a SHA-256 hash of the one-time reset token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# -----------------------------
# LOGIN AND REGISTRATION
# -----------------------------

@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/signup", methods=["POST"])
def signup():
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")

    if not username or len(username) < 3:
        flash("Username must contain at least 3 characters.", "danger")
        return redirect(url_for("index"))

    if len(password) < 8:
        flash("Password must contain at least 8 characters.", "danger")
        return redirect(url_for("index"))

    try:
        cursor = db().execute(
            "INSERT INTO users(username, password_hash) VALUES(?, ?) RETURNING id",
            (username, generate_password_hash(password))
        )
        new_user_id = cursor.fetchone()["id"]
        db().commit()
    except (sqlite3.IntegrityError, psycopg2.IntegrityError):
        flash("That username is already taken.", "danger")
        return redirect(url_for("index"))

    session.clear()
    session["user_id"] = new_user_id
    session["username"] = username
    flash("Account created! You can now add your savings goals.", "success")
    return redirect(url_for("dashboard"))


@app.route("/login", methods=["POST"])
def login():
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    user = db().execute(
        "SELECT * FROM users WHERE username = ?", (username,)
    ).fetchone()

    if user and check_password_hash(user["password_hash"], password):
        session.clear()
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        return redirect(url_for("dashboard"))

    flash("Invalid username or password.", "danger")
    return redirect(url_for("index"))


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("index"))


# -----------------------------
# PASSWORD MANAGEMENT
# -----------------------------

@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        user = db().execute(
            "SELECT * FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()

        if not user or not check_password_hash(user["password_hash"], current_password):
            flash("Your current password is incorrect.", "danger")
        elif len(new_password) < 8:
            flash("Your new password must contain at least 8 characters.", "danger")
        elif new_password != confirm_password:
            flash("The new passwords do not match.", "danger")
        elif check_password_hash(user["password_hash"], new_password):
            flash("Choose a password different from your current password.", "warning")
        else:
            db().execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (generate_password_hash(new_password), session["user_id"])
            )
            db().commit()
            flash("Your password has been changed successfully.", "success")
            return redirect(url_for("dashboard"))

    return render_template("change_password.html")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        user = db().execute(
            "SELECT id, username FROM users WHERE username = ?", (username,)
        ).fetchone()

        # Give the same on-screen response whether the account exists or not.
        flash(
            "If the account exists, a reset request has been prepared. "
            "For this classroom/local version, contact the project administrator.",
            "info"
        )

        if user:
            raw_token = secrets.token_urlsafe(32)
            token_hash = hash_reset_token(raw_token)
            expires_at = (datetime.now() + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")

            db().execute(
                "UPDATE password_reset_tokens SET used = 1 WHERE user_id = ? AND used = 0",
                (user["id"],)
            )
            db().execute(
                """
                INSERT INTO password_reset_tokens(user_id, token_hash, expires_at, used)
                VALUES(?, ?, ?, 0)
                """,
                (user["id"], token_hash, expires_at)
            )
            db().commit()

            # Local classroom workflow: the operator verifies the requester
            # and shares this one-time link. Do not expose it on the public page.
            reset_link = url_for("reset_password", token=raw_token, _external=True)
            print("\\n[ADMIN PASSWORD RESET REQUEST]")
            print(f"Account: {user['username']}")
            print("Verify the account owner's identity before sharing this link.")
            print(f"One-time reset link (expires in 15 minutes): {reset_link}\\n")

        return redirect(url_for("forgot_password"))

    return render_template("forgot_password.html")


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    token_hash = hash_reset_token(token)
    reset_record = db().execute(
        """
        SELECT * FROM password_reset_tokens
        WHERE token_hash = ? AND used = 0
        """,
        (token_hash,)
    ).fetchone()

    if not reset_record:
        flash("This password reset link is invalid or has already been used.", "danger")
        return redirect(url_for("index"))

    try:
        expiry = datetime.strptime(reset_record["expires_at"], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        expiry = datetime.min

    if datetime.now() > expiry:
        db().execute(
            "UPDATE password_reset_tokens SET used = 1 WHERE id = ?",
            (reset_record["id"],)
        )
        db().commit()
        flash("This password reset link has expired. Please request another one.", "warning")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(new_password) < 8:
            flash("Your new password must contain at least 8 characters.", "danger")
        elif new_password != confirm_password:
            flash("The new passwords do not match.", "danger")
        else:
            db().execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (generate_password_hash(new_password), reset_record["user_id"])
            )
            db().execute(
                "UPDATE password_reset_tokens SET used = 1 WHERE id = ?",
                (reset_record["id"],)
            )
            db().commit()
            flash("Password reset successful. You can now log in.", "success")
            return redirect(url_for("index"))

    return render_template("reset_password.html")


# -----------------------------
# DASHBOARD
# -----------------------------

@app.route("/dashboard")
@login_required
def dashboard():
    user_id = session["user_id"]
    goal_rows = db().execute(
        "SELECT * FROM goals WHERE user_id = ? ORDER BY id DESC",
        (user_id,)
    ).fetchall()

    goals = []
    combined_target = 0

    for goal in goal_rows:
        saved = goal_balance(goal["id"])
        target = float(goal["target"])
        progress = min((saved / target) * 100, 100) if target else 0
        remaining = max(target - saved, 0)

        goals.append({
            **dict(goal),
            "saved": saved,
            "pct": round(progress, 1),
            "remaining": remaining
        })
        combined_target += target

    total = total_savings(user_id)
    overall_progress = min((total / combined_target) * 100, 100) if combined_target else 0

    transactions = db().execute(
        """
        SELECT transactions.*, goals.name AS goal_name
        FROM transactions
        LEFT JOIN goals ON transactions.goal_id = goals.id
        WHERE transactions.user_id = ?
        ORDER BY transactions.created_at DESC, transactions.id DESC
        """,
        (user_id,)
    ).fetchall()

    return render_template(
        "dashboard.html",
        balance=total,
        goals=goals,
        txs=transactions,
        combined_target=combined_target,
        overall_progress=round(overall_progress, 1)
    )


# -----------------------------
# SAVINGS GOALS
# -----------------------------

@app.route("/goals/add", methods=["POST"])
@login_required
def add_goal():
    name = request.form.get("name", "").strip()
    target = parse_amount(request.form.get("target"))
    deadline = valid_deadline(request.form.get("deadline"))

    if not name or target is None:
        flash("Enter a goal name and a target amount greater than zero.", "danger")
    elif deadline is None:
        flash("Use YYYY-MM-DD for the deadline, or leave it blank.", "danger")
    else:
        duplicate = db().execute(
            "SELECT id FROM goals WHERE user_id = ? AND lower(name) = lower(?)",
            (session["user_id"], name)
        ).fetchone()

        if duplicate:
            flash("You already have a goal with that name.", "danger")
        else:
            db().execute(
                "INSERT INTO goals(user_id, name, target, deadline) VALUES(?, ?, ?, ?)",
                (session["user_id"], name, target, deadline)
            )
            db().commit()
            flash("Savings goal created.", "success")

    return redirect(url_for("dashboard"))


@app.route("/goals/<int:goal_id>/edit", methods=["GET", "POST"])
@login_required
def edit_goal(goal_id):
    goal = get_owned("goals", goal_id)
    if not goal:
        flash("Savings goal not found.", "warning")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        target = parse_amount(request.form.get("target"))
        deadline = valid_deadline(request.form.get("deadline"))

        duplicate = db().execute(
            """
            SELECT id FROM goals
            WHERE user_id = ? AND lower(name) = lower(?) AND id != ?
            """,
            (session["user_id"], name, goal_id)
        ).fetchone()

        if not name or target is None:
            flash("Enter a goal name and a target amount greater than zero.", "danger")
        elif deadline is None:
            flash("Use YYYY-MM-DD for the deadline, or leave it blank.", "danger")
        elif duplicate:
            flash("Another goal already uses that name.", "danger")
        else:
            db().execute(
                "UPDATE goals SET name = ?, target = ?, deadline = ? WHERE id = ?",
                (name, target, deadline, goal_id)
            )
            db().commit()
            flash("Savings goal updated.", "success")
            return redirect(url_for("dashboard"))

    return render_template("edit.html", item=goal, what="goal")


@app.route("/goals/<int:goal_id>/delete", methods=["POST"])
@login_required
def delete_goal(goal_id):
    goal = get_owned("goals", goal_id)
    if goal:
        # Keep the transaction history, but detach it from the deleted goal.
        db().execute(
            "UPDATE transactions SET goal_id = NULL WHERE goal_id = ? AND user_id = ?",
            (goal_id, session["user_id"])
        )
        db().execute("DELETE FROM goals WHERE id = ?", (goal_id,))
        db().commit()
        flash("Goal deleted. Its transaction records remain in your history.", "info")
    return redirect(url_for("dashboard"))


# -----------------------------
# DEPOSITS AND WITHDRAWALS
# -----------------------------

@app.route("/transactions/add", methods=["POST"])
@login_required
def add_transaction():
    user_id = session["user_id"]
    goal_id = request.form.get("goal_id", type=int)
    kind = request.form.get("kind")
    amount = parse_amount(request.form.get("amount"))
    note = request.form.get("note", "").strip()

    goal = get_owned("goals", goal_id) if goal_id else None

    if not goal:
        flash("Please select one of your savings goals.", "danger")
    elif kind not in ("deposit", "withdraw") or amount is None:
        flash("Enter a valid transaction type and amount greater than zero.", "danger")
    elif kind == "withdraw" and amount > goal_balance(goal_id):
        flash("You cannot withdraw more than the savings in this goal.", "danger")
    else:
        db().execute(
            """
            INSERT INTO transactions(user_id, goal_id, kind, amount, note)
            VALUES(?, ?, ?, ?, ?)
            """,
            (user_id, goal_id, kind, amount, note)
        )
        db().commit()
        flash("Transaction saved to " + goal["name"] + ".", "success")

    return redirect(url_for("dashboard"))


@app.route("/transactions/<int:transaction_id>/edit", methods=["GET", "POST"])
@login_required
def edit_transaction(transaction_id):
    transaction = get_owned("transactions", transaction_id)
    if not transaction:
        flash("Transaction not found.", "warning")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        kind = request.form.get("kind")
        amount = parse_amount(request.form.get("amount"))
        note = request.form.get("note", "").strip()

        current_goal_id = transaction["goal_id"]
        if kind not in ("deposit", "withdraw") or amount is None:
            flash("Enter a valid transaction type and amount greater than zero.", "danger")
        elif current_goal_id is None:
            flash("This older transaction is not assigned to a goal. Keep it in history or delete it.", "warning")
        else:
            other_balance = transaction_balance_after_excluding(
                transaction_id, current_goal_id
            )
            new_balance = other_balance + (amount if kind == "deposit" else -amount)

            if new_balance < 0:
                flash("This change would make the goal's savings negative.", "danger")
            else:
                db().execute(
                    "UPDATE transactions SET kind = ?, amount = ?, note = ? WHERE id = ?",
                    (kind, amount, note, transaction_id)
                )
                db().commit()
                flash("Transaction updated.", "success")
                return redirect(url_for("dashboard"))

    return render_template("edit.html", item=transaction, what="transaction")


@app.route("/transactions/<int:transaction_id>/delete", methods=["POST"])
@login_required
def delete_transaction(transaction_id):
    transaction = get_owned("transactions", transaction_id)
    if transaction:
        if transaction["goal_id"] is not None:
            remaining_balance = transaction_balance_after_excluding(
                transaction_id, transaction["goal_id"]
            )
            if remaining_balance < 0:
                flash("This transaction cannot be deleted because it would make the goal balance negative.", "danger")
                return redirect(url_for("dashboard"))

        db().execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))
        db().commit()
        flash("Transaction deleted.", "info")

    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    # debug=False is safer for a final demonstration.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5001)), debug=False)
