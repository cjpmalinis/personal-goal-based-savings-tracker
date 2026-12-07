import os
import sqlite3
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, g
from werkzeug.security import generate_password_hash, check_password_hash

try:
    import psycopg2
    from psycopg2.extras import DictCursor
except ImportError:
    psycopg2 = None
    DictCursor = None

app = Flask(__name__, template_folder="../Web", static_folder="../Web")
app.secret_key = os.environ.get("SECRET_KEY") or "local-development-only-change-me"
DATABASE_URL = os.environ.get("DATABASE_URL")
SQLITE_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "savings.db")

SECURITY_QUESTIONS = [
    "What was the name of your first pet?",
    "What is your mother's maiden name?",
    "What city were you born in?",
    "What was your first school's name?",
    "What is your favorite food?",
]


class DBConnection:
    """Use Neon PostgreSQL when DATABASE_URL is set; otherwise use SQLite locally."""
    def __init__(self):
        self.is_postgres = bool(DATABASE_URL)
        if self.is_postgres:
            if psycopg2 is None:
                raise RuntimeError("Install dependencies from requirements.txt first.")
            self.conn = psycopg2.connect(
                DATABASE_URL, sslmode="require", cursor_factory=DictCursor,
                connect_timeout=15
            )
        else:
            self.conn = sqlite3.connect(SQLITE_DB)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql, params=()):
        if self.is_postgres:
            cur = self.conn.cursor()
            cur.execute(sql.replace("?", "%s"), params)
            return cur
        return self.conn.execute(sql, params)

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


def db():
    if "db" not in g:
        g.db = DBConnection()
    return g.db


@app.teardown_appcontext
def close_db(_error):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def initialize_database():
    if DATABASE_URL:
        if os.environ.get("RENDER") and not os.environ.get("SECRET_KEY"):
            raise RuntimeError("Set SECRET_KEY in Render environment variables.")
        conn = psycopg2.connect(DATABASE_URL, sslmode="require", connect_timeout=15)
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id BIGSERIAL PRIMARY KEY,
                        username VARCHAR(50) UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        first_name VARCHAR(50) DEFAULT '',
                        last_name VARCHAR(50) DEFAULT '',
                        security_question TEXT DEFAULT '',
                        security_answer_hash TEXT DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS goals (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        name TEXT NOT NULL,
                        target DOUBLE PRECISION NOT NULL CHECK (target > 0)
                    );
                    CREATE TABLE IF NOT EXISTS transactions (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL REFERENCES users(id),
                        goal_id BIGINT REFERENCES goals(id) ON DELETE SET NULL,
                        kind TEXT NOT NULL CHECK (kind IN ('deposit','withdraw')),
                        amount DOUBLE PRECISION NOT NULL CHECK (amount > 0),
                        note TEXT DEFAULT '',
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name VARCHAR(50) DEFAULT '';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name VARCHAR(50) DEFAULT '';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS security_question TEXT DEFAULT '';
                    ALTER TABLE users ADD COLUMN IF NOT EXISTS security_answer_hash TEXT DEFAULT '';
                    ALTER TABLE transactions ADD COLUMN IF NOT EXISTS goal_id BIGINT REFERENCES goals(id) ON DELETE SET NULL;
                """)
            conn.commit()
        finally:
            conn.close()
    else:
        with sqlite3.connect(SQLITE_DB) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    first_name TEXT DEFAULT '',
                    last_name TEXT DEFAULT '',
                    security_question TEXT DEFAULT '',
                    security_answer_hash TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS goals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    target REAL NOT NULL CHECK(target > 0),
                    FOREIGN KEY(user_id) REFERENCES users(id)
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    goal_id INTEGER,
                    kind TEXT NOT NULL CHECK(kind IN ('deposit','withdraw')),
                    amount REAL NOT NULL CHECK(amount > 0),
                    note TEXT DEFAULT '',
                    created_at TEXT DEFAULT (datetime('now','localtime')),
                    FOREIGN KEY(user_id) REFERENCES users(id),
                    FOREIGN KEY(goal_id) REFERENCES goals(id) ON DELETE SET NULL
                );
            """)
            user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
            for col in ("first_name", "last_name", "security_question", "security_answer_hash"):
                if col not in user_cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT DEFAULT ''")
            tx_cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
            if "goal_id" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN goal_id INTEGER")


initialize_database()


def get_user():
    if "user" not in g:
        uid = session.get("user_id")
        g.user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    return g.user


@app.context_processor
def inject_user():
    return {"current_user": get_user()}


@app.template_filter("peso")
def peso(value):
    return f"₱{float(value or 0):,.2f}"


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if get_user() is None:
            session.clear()
            return redirect(url_for("index"))
        return func(*args, **kwargs)
    return wrapper


def clean(value, limit=50):
    return (value or "").strip()[:limit]


def norm(value):
    return (value or "").strip().lower()


def parse_amount(raw):
    try:
        amount = round(float(raw), 2)
        return amount if amount > 0 else None
    except (TypeError, ValueError):
        return None


def signed(kind, amount):
    return amount if kind == "deposit" else -amount


def total_balance(uid, exclude_id=None):
    sql = ("SELECT COALESCE(SUM(CASE WHEN kind='deposit' THEN amount ELSE -amount END),0) AS total "
           "FROM transactions WHERE user_id=?")
    params = [uid]
    if exclude_id is not None:
        sql += " AND id <> ?"
        params.append(exclude_id)
    row = db().execute(sql, tuple(params)).fetchone()
    return round(float(row["total"] if row else 0), 2)


def goal_balance(uid, gid, exclude_id=None):
    sql = ("SELECT COALESCE(SUM(CASE WHEN kind='deposit' THEN amount ELSE -amount END),0) AS total "
           "FROM transactions WHERE user_id=? AND goal_id=?")
    params = [uid, gid]
    if exclude_id is not None:
        sql += " AND id <> ?"
        params.append(exclude_id)
    row = db().execute(sql, tuple(params)).fetchone()
    return round(float(row["total"] if row else 0), 2)


def get_owned(table, item_id):
    # table is only called with fixed internal names in route handlers.
    return db().execute(
        f"SELECT * FROM {table} WHERE id=? AND user_id=?",
        (item_id, session["user_id"])
    ).fetchone()


def get_owned_goal(gid):
    return db().execute(
        "SELECT * FROM goals WHERE id=? AND user_id=?",
        (gid, session["user_id"])
    ).fetchone()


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
    username, password = norm(f.get("username"))[:50], f.get("password", "")
    question, answer = f.get("security_question"), norm(f.get("security_answer"))
    if not (first and last and username and answer) or question not in SECURITY_QUESTIONS:
        flash("Please fill in every field.", "danger")
    elif len(password) < 8:
        flash("Password must be at least 8 characters.", "danger")
    elif password != f.get("confirm_password"):
        flash("Passwords do not match.", "danger")
    else:
        try:
            cur = db().execute(
                "INSERT INTO users(username,password_hash,first_name,last_name,security_question,security_answer_hash) "
                "VALUES(?,?,?,?,?,?) RETURNING id",
                (username, generate_password_hash(password), first, last, question, generate_password_hash(answer))
            )
            user_id = cur.fetchone()["id"]
            db().commit()
        except Exception as exc:
            db().conn.rollback()
            if "unique" in str(exc).lower():
                flash("That username is already taken.", "danger")
                return page()
            raise
        session.clear()
        session["user_id"] = user_id
        flash("Account created! Start by creating your first goal.", "success")
        return redirect(url_for("dashboard"))
    return page()


@app.route("/login", methods=["POST"])
def login():
    user = db().execute("SELECT * FROM users WHERE username=?", (norm(request.form.get("username")),)).fetchone()
    if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
        session.clear()
        session["user_id"] = user["id"]
        return redirect(url_for("dashboard"))
    flash("Invalid username or password.", "danger")
    return redirect(url_for("index"))


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "GET":
        return render_template("forgot.html", user=None)
    username = norm(request.form.get("username"))
    user = db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not user or not user["security_answer_hash"]:
        flash("No recoverable account found for that username.", "danger")
        return render_template("forgot.html", user=None)
    if request.form.get("step") != "reset":
        return render_template("forgot.html", user=user)
    new, confirm = request.form.get("new_password", ""), request.form.get("confirm_password", "")
    if not check_password_hash(user["security_answer_hash"], norm(request.form.get("answer"))):
        flash("That answer is incorrect.", "danger")
    elif len(new) < 8:
        flash("New password must be at least 8 characters.", "danger")
    elif new != confirm:
        flash("Passwords do not match.", "danger")
    else:
        db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), user["id"]))
        db().commit()
        flash("Password reset! You can log in now.", "success")
        return redirect(url_for("index"))
    return render_template("forgot.html", user=user)


@app.route("/account")
@login_required
def account():
    return render_template("account.html", questions=SECURITY_QUESTIONS)


@app.route("/account/profile", methods=["POST"])
@login_required
def update_profile():
    first, last = clean(request.form.get("first_name")), clean(request.form.get("last_name"))
    username = norm(request.form.get("username"))[:50]
    if not (first and last and username):
        flash("First name, last name and username are required.", "danger")
    else:
        try:
            db().execute("UPDATE users SET first_name=?, last_name=?, username=? WHERE id=?",
                         (first, last, username, session["user_id"]))
            db().commit()
            flash("Profile updated.", "success")
        except Exception as exc:
            db().conn.rollback()
            if "unique" in str(exc).lower():
                flash("That username is already taken.", "danger")
            else:
                raise
    return redirect(url_for("account"))


@app.route("/account/password", methods=["POST"])
@login_required
def change_password():
    f, user = request.form, get_user()
    if not check_password_hash(user["password_hash"], f.get("current_password", "")):
        flash("Current password is incorrect.", "danger")
    elif len(f.get("new_password", "")) < 8:
        flash("New password must be at least 8 characters.", "danger")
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


@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    total = total_balance(uid)
    goals = []
    for goal in db().execute("SELECT * FROM goals WHERE user_id=? ORDER BY id", (uid,)).fetchall():
        saved = goal_balance(uid, goal["id"])
        pct = max(0, min(100, saved / float(goal["target"]) * 100))
        goals.append({**dict(goal), "saved": saved, "pct": round(pct, 1)})
    txs = db().execute(
        "SELECT t.*, g.name AS goal_name FROM transactions t "
        "LEFT JOIN goals g ON g.id=t.goal_id WHERE t.user_id=? "
        "ORDER BY t.created_at DESC, t.id DESC",
        (uid,)
    ).fetchall()
    return render_template("dashboard.html", balance=total, txs=txs, goals=goals)


@app.route("/transactions/add", methods=["POST"])
@login_required
def add_transaction():
    uid = session["user_id"]
    kind = request.form.get("kind")
    amount = parse_amount(request.form.get("amount"))
    gid_raw = request.form.get("goal_id")
    goal = get_owned_goal(int(gid_raw)) if gid_raw and gid_raw.isdigit() else None
    if kind not in ("deposit", "withdraw") or amount is None:
        flash("Enter a valid amount greater than 0.", "danger")
    elif not goal:
        flash("Please select one of your savings goals.", "danger")
    elif goal_balance(uid, goal["id"]) + signed(kind, amount) < 0:
        flash("You cannot withdraw more than the savings in this goal.", "danger")
    else:
        db().execute(
            "INSERT INTO transactions(user_id,goal_id,kind,amount,note) VALUES(?,?,?,?,?)",
            (uid, goal["id"], kind, amount, clean(request.form.get("note"), 200))
        )
        db().commit()
        flash("Transaction added.", "success")
    return redirect(url_for("dashboard"))


@app.route("/transactions/<int:tid>/edit", methods=["GET", "POST"])
@login_required
def edit_transaction(tid):
    tx = get_owned("transactions", tid)
    if not tx:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        kind = request.form.get("kind")
        amount = parse_amount(request.form.get("amount"))
        gid_raw = request.form.get("goal_id")
        goal = get_owned_goal(int(gid_raw)) if gid_raw and gid_raw.isdigit() else None
        if kind not in ("deposit", "withdraw") or amount is None or not goal:
            flash("Enter valid transaction details and select a savings goal.", "danger")
        elif goal_balance(session["user_id"], goal["id"], tid) + signed(kind, amount) < 0:
            flash("That change would make this goal's savings negative.", "danger")
        else:
            db().execute("UPDATE transactions SET goal_id=?, kind=?, amount=?, note=? WHERE id=?",
                         (goal["id"], kind, amount, clean(request.form.get("note"), 200), tid))
            db().commit()
            flash("Transaction updated.", "success")
            return redirect(url_for("dashboard"))
    goals = db().execute("SELECT * FROM goals WHERE user_id=? ORDER BY id", (session["user_id"],)).fetchall()
    return render_template("edit.html", item=tx, what="transaction", goals=goals)


@app.route("/transactions/<int:tid>/delete", methods=["POST"])
@login_required
def delete_transaction(tid):
    tx = get_owned("transactions", tid)
    if tx:
        db().execute("DELETE FROM transactions WHERE id=?", (tid,))
        db().commit()
        flash("Transaction deleted.", "info")
    return redirect(url_for("dashboard"))


@app.route("/goals/add", methods=["POST"])
@login_required
def add_goal():
    name = clean(request.form.get("name"), 100)
    target = parse_amount(request.form.get("target"))
    if not name or target is None:
        flash("Enter a goal name and a target amount greater than 0.", "danger")
    else:
        db().execute("INSERT INTO goals(user_id,name,target) VALUES(?,?,?)",
                     (session["user_id"], name, target))
        db().commit()
        flash("Goal added.", "success")
    return redirect(url_for("dashboard"))


@app.route("/goals/<int:gid>/edit", methods=["GET", "POST"])
@login_required
def edit_goal(gid):
    goal = get_owned_goal(gid)
    if not goal:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        name = clean(request.form.get("name"), 100)
        target = parse_amount(request.form.get("target"))
        if not name or target is None:
            flash("Enter a goal name and a target amount greater than 0.", "danger")
        else:
            db().execute("UPDATE goals SET name=?, target=? WHERE id=?", (name, target, gid))
            db().commit()
            flash("Goal updated.", "success")
            return redirect(url_for("dashboard"))
    return render_template("edit.html", item=goal, what="goal", goals=[])


@app.route("/goals/<int:gid>/delete", methods=["POST"])
@login_required
def delete_goal(gid):
    goal = get_owned_goal(gid)
    if goal:
        count = db().execute("SELECT COUNT(*) AS n FROM transactions WHERE goal_id=?", (gid,)).fetchone()["n"]
        if count:
            flash("This goal has transactions. Delete or reassign its transactions before deleting the goal.", "warning")
        else:
            db().execute("DELETE FROM goals WHERE id=?", (gid,))
            db().commit()
            flash("Goal deleted.", "info")
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5001)), debug=False)
