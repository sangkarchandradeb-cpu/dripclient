import sqlite3
from datetime import datetime

import os
DB_PATH = os.environ.get("DB_PATH", "keygenbot.db")

def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = _conn()
    c = conn.cursor()
    c.executescript('''
        CREATE TABLE IF NOT EXISTS users (
            user_id   INTEGER PRIMARY KEY,
            username  TEXT,
            balance   REAL    DEFAULT 0,
            status    TEXT    DEFAULT 'pending',
            joined    TEXT    DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS products (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS keys (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            product_name  TEXT,
            key_value     TEXT,
            validity_days INTEGER,
            price         REAL,
            is_sold       INTEGER DEFAULT 0,
            sold_to       INTEGER DEFAULT NULL,
            sold_at       TEXT    DEFAULT NULL
        );
        CREATE TABLE IF NOT EXISTS transactions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER,
            type        TEXT,
            amount      REAL,
            description TEXT,
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS config (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
    ''')
    # Auto-migrate: pull product names from keys table into products table
    c.execute('''
        INSERT OR IGNORE INTO products (name)
        SELECT DISTINCT product_name FROM keys WHERE product_name IS NOT NULL
    ''')
    conn.commit()
    conn.close()

# ── Config ────────────────────────────────────────
def get_config(key, default=""):
    conn = _conn()
    row = conn.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default

def set_config(key, value):
    conn = _conn()
    conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?,?)", (key, value))
    conn.commit()
    conn.close()

# ── Users ─────────────────────────────────────────
def get_user(user_id):
    conn = _conn()
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return row

def create_user(user_id, username):
    conn = _conn()
    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, username, status) VALUES (?,?,?)",
        (user_id, username or "Unknown", "pending")
    )
    is_new = conn.execute("SELECT changes() as c").fetchone()["c"] > 0
    conn.commit()
    conn.close()
    return is_new

def get_status(user_id):
    conn = _conn()
    row = conn.execute("SELECT status FROM users WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return row["status"] if row else None

def set_status(user_id, status):
    conn = _conn()
    conn.execute("UPDATE users SET status=? WHERE user_id=?", (status, user_id))
    conn.commit()
    conn.close()

def approve_user(user_id): set_status(user_id, "approved")
def reject_user(user_id):  set_status(user_id, "rejected")
def ban_user(user_id):     set_status(user_id, "banned")

def get_balance(user_id):
    conn = _conn()
    row = conn.execute("SELECT balance FROM users WHERE user_id=?", (user_id,)).fetchone()
    conn.close()
    return row["balance"] if row else 0.0

def add_balance(user_id, amount, note="Manual deposit by admin"):
    conn = _conn()
    conn.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, user_id))
    conn.execute(
        "INSERT INTO transactions (user_id, type, amount, description) VALUES (?,?,?,?)",
        (user_id, 'deposit', amount, note)
    )
    conn.commit()
    conn.close()

def deduct_balance(user_id, amount, note="Manual deduction by admin"):
    conn = _conn()
    conn.execute("UPDATE users SET balance = balance - ? WHERE user_id=?", (amount, user_id))
    conn.execute(
        "INSERT INTO transactions (user_id, type, amount, description) VALUES (?,?,?,?)",
        (user_id, 'deduct', -amount, note)
    )
    conn.commit()
    conn.close()

def get_all_users(limit=50):
    conn = _conn()
    rows = conn.execute(
        "SELECT user_id, username, balance, status FROM users ORDER BY joined DESC LIMIT ?",
        (limit,)
    ).fetchall()
    conn.close()
    return [(r["user_id"], r["username"], r["balance"], r["status"]) for r in rows]

def get_pending_users():
    conn = _conn()
    rows = conn.execute(
        "SELECT user_id, username, joined FROM users WHERE status='pending' ORDER BY joined DESC"
    ).fetchall()
    conn.close()
    return [(r["user_id"], r["username"], r["joined"]) for r in rows]

# ── Products ──────────────────────────────────────
def create_product(name: str) -> bool:
    """Create a new product. Returns True if created, False if already exists."""
    conn = _conn()
    conn.execute("INSERT OR IGNORE INTO products (name) VALUES (?)", (name,))
    created = conn.execute("SELECT changes() as c").fetchone()["c"] > 0
    conn.commit()
    conn.close()
    return created

def list_all_products():
    """All products from the products table (with or without keys)."""
    conn = _conn()
    rows = conn.execute("SELECT name FROM products ORDER BY name").fetchall()
    conn.close()
    return [r["name"] for r in rows]

def delete_product_entry(name: str) -> int:
    """Delete product entry and all its unsold keys."""
    conn = _conn()
    conn.execute("DELETE FROM keys WHERE product_name=? AND is_sold=0", (name,))
    deleted_keys = conn.execute("SELECT changes() as c").fetchone()["c"]
    conn.execute("DELETE FROM products WHERE name=?", (name,))
    conn.commit()
    conn.close()
    return deleted_keys

def get_products():
    """Products with available stock (for user-facing shop)."""
    conn = _conn()
    rows = conn.execute(
        "SELECT DISTINCT product_name FROM keys WHERE is_sold=0 ORDER BY product_name"
    ).fetchall()
    conn.close()
    return [r["product_name"] for r in rows]

def get_key_options(product_name):
    conn = _conn()
    rows = conn.execute(
        """SELECT validity_days, price, COUNT(*) as cnt
           FROM keys WHERE product_name=? AND is_sold=0
           GROUP BY validity_days, price ORDER BY validity_days""",
        (product_name,)
    ).fetchall()
    conn.close()
    return [(r["validity_days"], r["price"], r["cnt"]) for r in rows]

def get_product_stock(product_name):
    conn = _conn()
    total = conn.execute("SELECT COUNT(*) FROM keys WHERE product_name=?", (product_name,)).fetchone()[0]
    sold  = conn.execute("SELECT COUNT(*) FROM keys WHERE product_name=? AND is_sold=1", (product_name,)).fetchone()[0]
    conn.close()
    return total, sold

def add_product_keys(product_name, keys_list, validity_days, price):
    conn = _conn()
    # Ensure product entry exists
    conn.execute("INSERT OR IGNORE INTO products (name) VALUES (?)", (product_name,))
    conn.executemany(
        "INSERT INTO keys (product_name, key_value, validity_days, price) VALUES (?,?,?,?)",
        [(product_name, k.strip(), validity_days, price) for k in keys_list if k.strip()]
    )
    conn.commit()
    count = conn.execute("SELECT changes() as c").fetchone()["c"]
    conn.close()
    return count

def buy_key(user_id, product_name, validity_days):
    conn = _conn()
    key = conn.execute(
        "SELECT id, key_value, price FROM keys WHERE product_name=? AND validity_days=? AND is_sold=0 LIMIT 1",
        (product_name, validity_days)
    ).fetchone()
    if not key:
        conn.close()
        return None
    key_id, key_value, price = key["id"], key["key_value"], key["price"]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE keys SET is_sold=1, sold_to=?, sold_at=? WHERE id=?", (user_id, now, key_id))
    conn.execute("UPDATE users SET balance = balance - ? WHERE user_id=?", (price, user_id))
    conn.execute(
        "INSERT INTO transactions (user_id, type, amount, description) VALUES (?,?,?,?)",
        (user_id, 'purchase', -price, f'{product_name} — {validity_days} days')
    )
    conn.commit()
    conn.close()
    return key_value, price

def get_transactions(user_id, limit=30):
    conn = _conn()
    rows = conn.execute(
        "SELECT type, amount, description, created_at FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT ?",
        (user_id, limit)
    ).fetchall()
    conn.close()
    return [(r["type"], r["amount"], r["description"], r["created_at"]) for r in rows]

def get_my_keys(user_id):
    conn = _conn()
    rows = conn.execute(
        "SELECT product_name, key_value, validity_days, sold_at FROM keys WHERE sold_to=? ORDER BY id DESC LIMIT 20",
        (user_id,)
    ).fetchall()
    conn.close()
    return [(r["product_name"], r["key_value"], r["validity_days"], r["sold_at"]) for r in rows]

def get_stats():
    conn = _conn()
    total_users   = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_keys    = conn.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
    sold_keys     = conn.execute("SELECT COUNT(*) FROM keys WHERE is_sold=1").fetchone()[0]
    total_revenue = conn.execute(
        "SELECT COALESCE(SUM(ABS(amount)),0) FROM transactions WHERE type='purchase'"
    ).fetchone()[0]
    pending_count = conn.execute("SELECT COUNT(*) FROM users WHERE status='pending'").fetchone()[0]
    conn.close()
    return total_users, total_keys, sold_keys, total_revenue, pending_count
