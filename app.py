import os
import secrets
from collections import defaultdict
from pathlib import Path

import pandas as pd
from cs50 import SQL
from flask import Flask, flash, redirect, render_template, request, session
from flask_session import Session
from werkzeug.security import check_password_hash, generate_password_hash

from helpers import apology, login_required, usd

SUPPORTED_BANKS = ("TD", "Scotiabank Credit", "Scotiabank Debit")

# Data directory: when packaged as a desktop app, FT_DATA_DIR points at
# %LOCALAPPDATA%\FinanceTracker. Falls back to the project folder for dev.
DATA_DIR = Path(os.environ.get("FT_DATA_DIR") or Path(__file__).resolve().parent)
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "FinanceTracker.db"
SESSION_DIR = DATA_DIR / "flask_session"
SESSION_DIR.mkdir(parents=True, exist_ok=True)
SECRET_KEY_PATH = DATA_DIR / "secret.key"

# Configure application
app = Flask(__name__)

# Persist a per-installation secret so sessions survive restarts.
if SECRET_KEY_PATH.exists():
    app.secret_key = SECRET_KEY_PATH.read_bytes()
else:
    app.secret_key = secrets.token_bytes(32)
    SECRET_KEY_PATH.write_bytes(app.secret_key)

# Custom filters
app.jinja_env.filters["usd"] = usd

from datetime import datetime

def format_date(value):
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").strftime("%B %d, %Y").replace(" 0", " ")
    except:
        return value

app.jinja_env.filters["format_date"] = format_date

# Configure session to use filesystem (instead of signed cookies)
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_TYPE"] = "filesystem"
app.config["SESSION_FILE_DIR"] = str(SESSION_DIR)
Session(app)

# Configure CS50 Library to use SQLite database
db = SQL(f"sqlite:///{DB_PATH.as_posix()}")


@app.after_request
def after_request(response):
    """Ensure responses aren't cached"""
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Expires"] = 0
    response.headers["Pragma"] = "no-cache"
    return response
 

@app.route("/")
@login_required
def index():
    """Show user transactions"""

    entries = db.execute("""
                SELECT id, transaction_name, category, value, type, date
                FROM transactions
                WHERE user_id = ?
                ORDER BY date DESC""", session["user_id"])

    userBalance = db.execute("SELECT balance FROM users WHERE id = ?", session["user_id"])[0]["balance"]

    categories = db.execute("""
        SELECT DISTINCT category FROM transactions
        WHERE user_id = ?
        ORDER BY category COLLATE NOCASE
    """, session["user_id"])
    category_list = [r["category"] for r in categories]

    return render_template("index.html", entries=entries, userBalance=userBalance, categories=category_list)
    
@app.route("/update_category", methods=["POST"])
@login_required
def update_category():
    """Update the category of a single transaction."""
    try:
        tx_id = int(request.form.get("transaction_id"))
    except (TypeError, ValueError):
        return apology("invalid transaction", 400)
    category = request.form.get("category", "").strip()
    if not category:
        return apology("category cannot be empty", 400)
    db.execute(
        "UPDATE transactions SET category = ? WHERE id = ? AND user_id = ?",
        category, tx_id, session["user_id"]
    )
    return ("", 204)


@app.route("/update_transaction_name", methods=["POST"])
@login_required
def update_transaction_name():
    """Update the name of a single transaction."""
    try:
        tx_id = int(request.form.get("transaction_id"))
    except (TypeError, ValueError):
        return apology("invalid transaction", 400)
    name = request.form.get("transaction_name", "").strip()
    if not name:
        return apology("name cannot be empty", 400)
    db.execute(
        "UPDATE transactions SET transaction_name = ? WHERE id = ? AND user_id = ?",
        name, tx_id, session["user_id"]
    )
    return ("", 204)


@app.route("/add", methods=["GET", "POST"])
@login_required
def add():
    """Add Transaction"""
    if request.method == "POST":

        transaction = request.form.get("transaction")
        category = request.form.get("category")
        value = request.form.get("value")
        transType = request.form.get("transType")
        date = request.form.get("date")

        db.execute("INSERT INTO transactions(transaction_name, category, value, type, date, user_id) VALUES(?,?,?,?,?,?)",
            transaction,
            category,
            value,
            transType,
            date,
            session["user_id"])
        
        if transType == "expense":
            transactionValue = -float(value)
        else:
            transactionValue = float(value)
        
        userBalance = db.execute("SELECT balance FROM users WHERE id = ?", session["user_id"])[0]["balance"]
        
        db.execute("UPDATE users SET balance = ? WHERE id = ?", userBalance + transactionValue, session["user_id"])
        return redirect("/")
    else:
        return render_template("add.html")



@app.route("/delete", methods=["POST"])
@login_required
def delete():
    """Delete selected transactions and adjust the user's balance."""
    ids = request.form.getlist("ids")
    if not ids:
        return redirect("/")

    try:
        ids = [int(i) for i in ids]
    except ValueError:
        return apology("invalid selection", 400)

    placeholders = ",".join("?" * len(ids))
    rows = db.execute(
        f"SELECT id, value, type FROM transactions WHERE user_id = ? AND id IN ({placeholders})",
        session["user_id"],
        *ids,
    )

    balance_delta = 0.0
    for r in rows:
        value = float(r["value"])
        if r["type"] == "expense":
            balance_delta += value
        else:
            balance_delta -= value

    if rows:
        db.execute(
            f"DELETE FROM transactions WHERE user_id = ? AND id IN ({placeholders})",
            session["user_id"],
            *ids,
        )
        user_balance = db.execute("SELECT balance FROM users WHERE id = ?", session["user_id"])[0]["balance"]
        db.execute("UPDATE users SET balance = ? WHERE id = ?", user_balance + balance_delta, session["user_id"])

    return redirect("/")


@app.route("/upload", methods=["POST"])
@login_required
def upload():
    """Import transactions from a bank statement file."""
    bank = request.form.get("bank")
    file = request.files.get("file")

    if bank not in SUPPORTED_BANKS:
        return apology("invalid bank selection", 400)

    if not file or file.filename == "":
        return apology("no file selected", 400)

    filename = file.filename.lower()
    try:
        if filename.endswith(".csv"):
            df = pd.read_csv(file, header=None)
        elif filename.endswith((".xls", ".xlsx")):
            df = pd.read_excel(file, header=None)
        else:
            return apology("file must be .csv, .xls, or .xlsx", 400)
    except Exception:
        return apology("failed to read file", 400)

    if bank == "TD":
        rows_added = _import_td(df, session["user_id"])
    elif bank == "Scotiabank Credit":
        rows_added = _import_scotia_credit(df, session["user_id"])
    elif bank == "Scotiabank Debit":
        rows_added = _import_scotia_debit(df, session["user_id"])
    else:
        return apology(f"{bank} format not yet supported", 400)

    flash(f"Imported {rows_added} transaction(s) from {bank}")
    return redirect("/")


def _import_td(df, user_id):
    """
    TD format (no header): A=date, B=name, C=expense, D=deposit, E=ignored.
    Inserts each row as an expense or deposit and adjusts the user's balance.
    """
    rows_added = 0
    balance_delta = 0.0

    for _, row in df.iterrows():
        raw_date = row.iloc[0]
        name = row.iloc[1]
        expense = row.iloc[2]
        deposit = row.iloc[3]

        if pd.isna(raw_date) or pd.isna(name):
            continue

        try:
            date_str = pd.to_datetime(raw_date).strftime("%Y-%m-%d")
        except Exception:
            continue

        if not pd.isna(expense) and float(expense) > 0:
            trans_type = "expense"
            value = float(expense)
            balance_delta -= value
        elif not pd.isna(deposit) and float(deposit) > 0:
            trans_type = "deposit"
            value = float(deposit)
            balance_delta += value
        else:
            continue

        db.execute(
            "INSERT INTO transactions(transaction_name, category, value, type, date, user_id) VALUES(?,?,?,?,?,?)",
            str(name).strip(),
            "Uncategorized",
            value,
            trans_type,
            date_str,
            user_id,
        )
        rows_added += 1

    user_balance = db.execute("SELECT balance FROM users WHERE id = ?", user_id)[0]["balance"]
    db.execute("UPDATE users SET balance = ? WHERE id = ?", user_balance + balance_delta, user_id)

    return rows_added


def _import_scotia_credit(df, user_id):
    """
    Scotia Credit Card format with header row.
    Cols: Ref #, Transaction Date, Post Date, Details, Amount ($).
    Positive Amount = expense (charge), negative = deposit (payment/credit).
    """
    rows_added = 0
    balance_delta = 0.0

    for _, row in df.iterrows():
        raw_date = row.iloc[1]
        details = row.iloc[3]
        amount = row.iloc[4]

        if pd.isna(raw_date) or pd.isna(amount):
            continue

        try:
            amount_f = float(amount)
        except (TypeError, ValueError):
            continue

        try:
            date_str = pd.to_datetime(raw_date).strftime("%Y-%m-%d")
        except Exception:
            continue

        if amount_f > 0:
            trans_type = "expense"
            value = amount_f
            balance_delta -= value
        elif amount_f < 0:
            trans_type = "deposit"
            value = abs(amount_f)
            balance_delta += value
        else:
            continue

        name = str(details).strip() if not pd.isna(details) else ""
        if not name:
            name = "Scotia Credit"

        db.execute(
            "INSERT INTO transactions(transaction_name, category, value, type, date, user_id) VALUES(?,?,?,?,?,?)",
            name,
            "Uncategorized",
            value,
            trans_type,
            date_str,
            user_id,
        )
        rows_added += 1

    user_balance = db.execute("SELECT balance FROM users WHERE id = ?", user_id)[0]["balance"]
    db.execute("UPDATE users SET balance = ? WHERE id = ?", user_balance + balance_delta, user_id)

    return rows_added


def _import_scotia_debit(df, user_id):
    """
    Scotia Debit format with header row.
    Cols: Date, Transaction, Details, Withdrawal ($), Deposit ($).
    Date column lacks a year, so the current year is assumed.
    Skips the "Opening Balance" row.
    """
    rows_added = 0
    balance_delta = 0.0
    current_year = datetime.now().year

    for _, row in df.iterrows():
        raw_date = row.iloc[0]
        transaction_label = row.iloc[1]
        details = row.iloc[2]
        withdrawal = row.iloc[3]
        deposit = row.iloc[4]

        if pd.isna(raw_date):
            continue

        if not pd.isna(transaction_label) and "opening balance" in str(transaction_label).lower():
            continue

        try:
            date_str = pd.to_datetime(f"{raw_date} {current_year}").strftime("%Y-%m-%d")
        except Exception:
            continue

        try:
            wd = float(withdrawal) if not pd.isna(withdrawal) else 0.0
        except (TypeError, ValueError):
            wd = 0.0
        try:
            dp = float(deposit) if not pd.isna(deposit) else 0.0
        except (TypeError, ValueError):
            dp = 0.0

        if wd > 0:
            trans_type = "expense"
            value = wd
            balance_delta -= value
        elif dp > 0:
            trans_type = "deposit"
            value = dp
            balance_delta += value
        else:
            continue

        parts = []
        if not pd.isna(transaction_label):
            parts.append(str(transaction_label).strip())
        if not pd.isna(details):
            parts.append(str(details).strip())
        name = " - ".join(p for p in parts if p) or "Scotia Debit"

        db.execute(
            "INSERT INTO transactions(transaction_name, category, value, type, date, user_id) VALUES(?,?,?,?,?,?)",
            name,
            "Uncategorized",
            value,
            trans_type,
            date_str,
            user_id,
        )
        rows_added += 1

    user_balance = db.execute("SELECT balance FROM users WHERE id = ?", user_id)[0]["balance"]
    db.execute("UPDATE users SET balance = ? WHERE id = ?", user_balance + balance_delta, user_id)

    return rows_added


@app.route("/analyze", methods=["GET", "POST"])
@login_required
def analyze():
    """Project the long-term savings of cutting a selected expense."""

    expenses = db.execute("""
        SELECT id, transaction_name, category, value, date
        FROM transactions
        WHERE user_id = ? AND type = 'expense'
        ORDER BY date DESC""", session["user_id"])

    result = None

    if request.method == "POST":
        ids_raw = request.form.get("transaction_ids", "")
        try:
            tx_ids = [int(x) for x in ids_raw.split(",") if x.strip()]
        except ValueError:
            return apology("invalid selection", 400)
        if not tx_ids:
            return apology("select at least one transaction to analyze", 400)

        frequency = request.form.get("frequency", "monthly")
        if frequency not in ("onetime", "weekly", "monthly", "yearly"):
            return apology("invalid frequency", 400)

        try:
            rate = float(request.form.get("rate", 7)) / 100.0
        except (TypeError, ValueError):
            rate = 0.07

        placeholders = ",".join("?" * len(tx_ids))
        rows = db.execute(
            f"SELECT id, transaction_name, category, value, date FROM transactions WHERE id IN ({placeholders}) AND user_id = ? AND type = 'expense'",
            *tx_ids,
            session["user_id"],
        )
        if not rows:
            return apology("transaction(s) not found", 404)

        amount = sum(float(r["value"]) for r in rows)

        # Convert the combined expense into an equivalent monthly contribution,
        # then compute future value compounded monthly at the user's annual rate.
        monthly_equiv = {
            "weekly": amount * 52 / 12,
            "monthly": amount,
            "yearly": amount / 12,
        }

        months = list(range(0, 121))  # 0..120 inclusive => 10 years
        monthly_rate = rate / 12

        savings = []
        if frequency == "onetime":
            for m in months:
                savings.append(amount * ((1 + monthly_rate) ** m))
        else:
            per_month = monthly_equiv[frequency]
            for m in months:
                if monthly_rate == 0:
                    savings.append(per_month * m)
                else:
                    savings.append(per_month * (((1 + monthly_rate) ** m - 1) / monthly_rate))

        result = {
            "transactions": rows,
            "frequency": frequency,
            "rate_pct": round(rate * 100, 2),
            "amount": amount,
            "months": months,
            "savings": [round(s, 2) for s in savings],
            "one_year": round(savings[12], 2),
            "five_year": round(savings[60], 2),
            "ten_year": round(savings[120], 2),
            "selected_ids": [r["id"] for r in rows],
        }

    return render_template("analyze.html", expenses=expenses, result=result)


@app.route("/monthly")
@login_required
def monthly():
    """Show a stacked bar chart of monthly spending broken down by category."""
    rows = db.execute("""
        SELECT category, value, type, date
        FROM transactions
        WHERE user_id = ?
        ORDER BY date
    """, session["user_id"])

    aggregates = {}
    for r in rows:
        try:
            dt = datetime.strptime(str(r["date"])[:10], "%Y-%m-%d")
        except (ValueError, TypeError):
            continue
        key = (dt.year, dt.month)
        cat = (r["category"] or "Uncategorized").strip() or "Uncategorized"
        bucket = "expenses" if r["type"] == "expense" else "deposits"
        aggregates.setdefault(key, {"expenses": {}, "deposits": {}})
        aggregates[key][bucket][cat] = aggregates[key][bucket].get(cat, 0.0) + float(r["value"])

    monthly_data = []
    for (year, month) in sorted(aggregates.keys()):
        buckets = aggregates[(year, month)]
        monthly_data.append({
            "year": year,
            "month": month,
            "expenses": {k: round(v, 2) for k, v in buckets["expenses"].items()},
            "deposits": {k: round(v, 2) for k, v in buckets["deposits"].items()},
        })

    return render_template("monthly.html", monthly_data=monthly_data)


@app.route("/recurring")
@login_required
def recurring():
    """Identify and display recurring transactions."""
    rows = db.execute("""
        SELECT transaction_name, value, type, date
        FROM transactions
        WHERE user_id = ?
        ORDER BY transaction_name COLLATE NOCASE, date
    """, session["user_id"])

    groups = defaultdict(list)
    for r in rows:
        key = (r["transaction_name"].strip().lower(), r["type"])
        groups[key].append(r)

    recurring_expenses = []
    for _, txns in groups.items():
        if len(txns) < 2:
            continue

        dates = sorted(
            datetime.strptime(t["date"][:10], "%Y-%m-%d") for t in txns
        )
        intervals = [(dates[i + 1] - dates[i]).days for i in range(len(dates) - 1)]
        avg_interval = sum(intervals) / len(intervals)

        if avg_interval <= 10:
            frequency = "Weekly"
        elif avg_interval <= 20:
            frequency = "Biweekly"
        elif avg_interval <= 45:
            frequency = "Monthly"
        elif avg_interval <= 120:
            frequency = "Quarterly"
        elif avg_interval <= 240:
            frequency = "Semi-annual"
        else:
            frequency = "Yearly"

        latest = max(txns, key=lambda t: t["date"])

        # Sum every instance into its calendar month, then fill the range
        # from the first to the last occurrence so empty months show as zero.
        month_totals = {}
        for t in txns:
            try:
                d = datetime.strptime(t["date"][:10], "%Y-%m-%d")
            except (ValueError, TypeError):
                continue
            mk = (d.year, d.month)
            month_totals[mk] = month_totals.get(mk, 0.0) + float(t["value"])

        history = []
        if month_totals:
            keys = sorted(month_totals.keys())
            cy, cm = keys[0]
            ey, em = keys[-1]
            while (cy, cm) <= (ey, em):
                history.append({
                    "year": cy,
                    "month": cm,
                    "value": round(month_totals.get((cy, cm), 0.0), 2),
                })
                cm += 1
                if cm > 12:
                    cm = 1
                    cy += 1

        recurring_expenses.append({
            "name": latest["transaction_name"],
            "type": latest["type"],
            "amount": float(latest["value"]),
            "occurrences": len(txns),
            "frequency": frequency,
            "last_date": latest["date"],
            "avg_interval_days": round(avg_interval),
            "history": history,
        })

    recurring_expenses.sort(key=lambda x: x["occurrences"], reverse=True)

    return render_template("recurring.html", recurring=recurring_expenses)


@app.route("/register", methods=["GET", "POST"])
def register():
    """Register user"""

    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        if not username or not password:
            return apology("provide a username and password", 403)
        db.execute("INSERT INTO users(username, hash) VALUES(?,?)", username, generate_password_hash(password))
        return redirect("/")
    else:
        return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    """Log user in"""

    # Forget any user_id
    session.clear()

    # User reached route via POST (as by submitting a form via POST)
    if request.method == "POST":
        # Ensure username was submitted
        if not request.form.get("username"):
            return apology("must provide username", 403)

        # Ensure password was submitted
        elif not request.form.get("password"):
            return apology("must provide password", 403)

        # Query database for username
        rows = db.execute(
            "SELECT * FROM users WHERE username = ?", request.form.get("username")
        )

        # Ensure username exists and password is correct
        if len(rows) != 1 or not check_password_hash(
            rows[0]["hash"], request.form.get("password")
        ):
            return apology("invalid username and/or password", 403)

        # Remember which user has logged in
        session["user_id"] = rows[0]["id"]

        # Redirect user to home page
        return redirect("/")

    # User reached route via GET (as by clicking a link or via redirect)
    else:
        return render_template("login.html")


@app.route("/logout")
def logout():
    """Log user out"""

    # Forget any user_id
    session.clear()

    # Redirect user to login form
    return redirect("/")