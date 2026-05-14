import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timedelta
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes,
)
from telegram.error import NetworkError, TimedOut
import database as db
import config

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

_pending: dict = {}

# ══════════════════════════════════════════════════
#              KEEP-ALIVE HTTP SERVER
# ══════════════════════════════════════════════════

class _Ping(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, *_): pass

def _start_ping_server():
    import socket
    for port in (8099, 9000, 6800, 8000):
        try:
            srv = HTTPServer(("0.0.0.0", port), _Ping)
            srv.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            logger.info("Keep-alive server on :%d", port)
            return
        except OSError:
            continue

# ══════════════════════════════════════════════════
#                    HELPERS
# ══════════════════════════════════════════════════

def _now() -> str:
    return datetime.now().strftime("%I:%M %p")

def _date() -> str:
    return datetime.now().strftime("%Y-%m-%d")

def _expiry(days: int) -> str:
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")

def _is_admin(uid: int) -> bool:
    return uid in config.ADMIN_IDS

def _status_icon(status: str) -> str:
    return {"approved": "✅", "pending": "⏳", "rejected": "❌", "banned": "🚫"}.get(status, "❓")

def _line(n: int = 24) -> str:
    return "━" * n

# ══════════════════════════════════════════════════
#                    UI TEXTS
# ══════════════════════════════════════════════════

def _main_text(balance: float) -> str:
    return (
        f"╔{'═'*22}╗\n"
        f"║  🌟  {config.BOT_NAME}  🌟  ║\n"
        f"╚{'═'*22}╝\n\n"
        f"💰  Balance   ›   {config.CURRENCY}{balance:.2f}\n"
        f"✅  Status    ›   Active\n"
        f"🕐  Time      ›   {_now()}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"   Choose an option below 👇"
    )

def _purchase_success_text(product: str, days: int, paid: float, key_value: str) -> str:
    return (
        f"✅  Purchase Successful!  🎉\n"
        f"{_line(26)}\n"
        f"📦  Product  :  {product}\n"
        f"⏱️  Plan     :  {days} Day{'s' if days > 1 else ''}\n"
        f"💵  Paid     :  {config.CURRENCY}{paid:.2f}\n"
        f"{_line(26)}\n\n"
        f"🔑  Your Key:\n"
        f"┌{'─'*24}┐\n"
        f"  {key_value}\n"
        f"└{'─'*24}┘\n\n"
        f"🗓️  Validity  :  {days} day{'s' if days > 1 else ''}\n"
        f"📅  Expires  :  {_expiry(days)}\n"
        f"{_line(26)}\n"
        f"💡  Tap the key above to copy"
    )

# ══════════════════════════════════════════════════
#                 USER KEYBOARDS
# ══════════════════════════════════════════════════

def kb_main():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🛒  Shop",      callback_data="products"),
            InlineKeyboardButton("💰  Balance",   callback_data="balance"),
        ],
        [
            InlineKeyboardButton("📋  History",   callback_data="history"),
            InlineKeyboardButton("🔑  My Keys",   callback_data="mykeys"),
        ],
        [
            InlineKeyboardButton("❓  Help",      callback_data="help"),
            InlineKeyboardButton("👤  Profile",   callback_data="profile"),
        ],
    ])

def kb_back(target: str):
    label = "🏠  Main Menu" if target == "main" else "◀️  Back"
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=target)]])

# ══════════════════════════════════════════════════
#               ADMIN KEYBOARDS
# ══════════════════════════════════════════════════

def kb_admin_main(pending: int = 0):
    p_label = f"⏳  Pending  ({pending})" if pending else "⏳  Pending"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥  Users",    callback_data="adm_users"),
            InlineKeyboardButton("📦  Products", callback_data="adm_products"),
        ],
        [
            InlineKeyboardButton(p_label,        callback_data="adm_pending"),
            InlineKeyboardButton("📊  Stats",    callback_data="adm_stats"),
        ],
        [InlineKeyboardButton("⚙️  Payment Settings", callback_data="adm_payment")],
    ])

def kb_user_actions(uid: int, status: str):
    rows = [[
        InlineKeyboardButton("➕ Add Bal",    callback_data=f"adm_addbal_{uid}"),
        InlineKeyboardButton("➖ Deduct Bal", callback_data=f"adm_deduct_{uid}"),
    ]]
    if status == "pending":
        rows.append([
            InlineKeyboardButton("✅ Approve", callback_data=f"approve_{uid}"),
            InlineKeyboardButton("❌ Reject",  callback_data=f"reject_{uid}"),
        ])
    elif status == "approved":
        rows.append([InlineKeyboardButton("🚫 Ban", callback_data=f"adm_ban_{uid}")])
    elif status in ("banned", "rejected"):
        rows.append([InlineKeyboardButton("✅ Unban", callback_data=f"approve_{uid}")])
    rows.append([InlineKeyboardButton("◀️  Back", callback_data="adm_users")])
    return InlineKeyboardMarkup(rows)

def kb_product_admin(product: str):
    safe = product.replace(" ", "_")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑  Add Keys to this Product", callback_data=f"adm_addkeys_{safe}")],
        [InlineKeyboardButton("📊  View Stock",               callback_data=f"adm_stock_{safe}")],
        [InlineKeyboardButton("🗑️  Delete Product + Stock",   callback_data=f"adm_delprod_{safe}")],
        [InlineKeyboardButton("◀️  Back",                     callback_data="adm_products")],
    ])

def kb_approve(uid: int):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅  Approve", callback_data=f"approve_{uid}"),
        InlineKeyboardButton("❌  Reject",  callback_data=f"reject_{uid}"),
    ]])

def kb_payment():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳  Set Payment Method",    callback_data="adm_set_method")],
        [InlineKeyboardButton("📱  Set Account Number",    callback_data="adm_set_account")],
        [InlineKeyboardButton("🖼️  Set QR Code URL",       callback_data="adm_set_qr")],
        [InlineKeyboardButton("◀️  Back",                  callback_data="adm_main")],
    ])

# ══════════════════════════════════════════════════
#          ADMIN NOTIFICATION
# ══════════════════════════════════════════════════

async def _notify_admins(ctx, user):
    text = (
        f"🔔  New User Request\n"
        f"{_line()}\n"
        f"👤  Name     :  {user.full_name}\n"
        f"🆔  ID       :  {user.id}\n"
        f"📛  Username :  @{user.username or 'N/A'}\n\n"
        f"Approve or reject:"
    )
    for aid in config.ADMIN_IDS:
        try:
            await ctx.bot.send_message(aid, text, reply_markup=kb_approve(user.id))
        except Exception:
            pass

# ══════════════════════════════════════════════════
#              /start COMMAND
# ══════════════════════════════════════════════════

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if _is_admin(user.id):
        db.create_user(user.id, user.username)
        db.approve_user(user.id)
        await update.message.reply_text(_main_text(db.get_balance(user.id)), reply_markup=kb_main())
        return

    is_new = db.create_user(user.id, user.username)
    if is_new:
        await _notify_admins(ctx, user)
        await update.message.reply_text(
            f"👋  Welcome, {user.first_name}!\n\n"
            f"{_line()}\n"
            f"⏳  Your account is pending approval.\n\n"
            f"You will be notified once the admin approves you.\n"
            f"{_line()}"
        )
        return

    status = db.get_status(user.id)
    if status == "approved":
        await update.message.reply_text(_main_text(db.get_balance(user.id)), reply_markup=kb_main())
    elif status == "pending":
        await update.message.reply_text("⏳  Still waiting for admin approval. Please be patient.")
    else:
        await update.message.reply_text("🚫  Your access has been denied. Contact the admin.")

# ══════════════════════════════════════════════════
#     MESSAGE HANDLER  (multi-step admin input)
# ══════════════════════════════════════════════════

async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid  = update.effective_user.id
    if uid not in _pending:
        return
    p      = _pending.pop(uid)
    text   = update.message.text.strip()
    action = p.get("action", "")

    async def _err(msg="❌  Invalid input. Try again or /cancel."):
        await update.message.reply_text(msg)
        _pending[uid] = p   # restore state

    try:
        # ── Balance management ───────────────────────
        if action == "add_balance":
            amount = float(text)
            assert amount > 0
            db.add_balance(p["target"], amount)
            bal = db.get_balance(p["target"])
            row = db.get_user(p["target"])
            await update.message.reply_text(
                f"✅  Balance Added\n{_line()}\n"
                f"👤  User     :  {p['target']} @{row['username'] if row else 'N/A'}\n"
                f"➕  Added    :  {config.CURRENCY}{amount:.2f}\n"
                f"💰  New Bal  :  {config.CURRENCY}{bal:.2f}"
            )
            try:
                await ctx.bot.send_message(
                    p["target"],
                    f"💰  Balance Added!\n{_line()}\n"
                    f"➕  Amount   :  {config.CURRENCY}{amount:.2f}\n"
                    f"💳  Balance  :  {config.CURRENCY}{bal:.2f}\n"
                    f"🕐  Time     :  {_now()}"
                )
            except Exception: pass

        elif action == "deduct_balance":
            amount = float(text)
            assert amount > 0
            db.deduct_balance(p["target"], amount)
            bal = db.get_balance(p["target"])
            row = db.get_user(p["target"])
            await update.message.reply_text(
                f"✅  Balance Deducted\n{_line()}\n"
                f"👤  User     :  {p['target']} @{row['username'] if row else 'N/A'}\n"
                f"➖  Removed  :  {config.CURRENCY}{amount:.2f}\n"
                f"💰  New Bal  :  {config.CURRENCY}{bal:.2f}"
            )

        # ── Create new product (name only) ───────────
        elif action == "new_product_name":
            name = text.upper()
            created = db.create_product(name)
            if created:
                await update.message.reply_text(
                    f"✅  Product Created!\n{_line()}\n"
                    f"📦  Name : {name}\n\n"
                    f"Now go to Admin → Products → {name} → Add Keys\n"
                    f"to stock it with keys."
                )
            else:
                await update.message.reply_text(f"⚠️  Product '{name}' already exists.")

        # ── Add keys: days ───────────────────────────
        elif action == "addkeys_days":
            days = int(text)
            assert days > 0
            _pending[uid] = {**p, "action": "addkeys_price", "days": days}
            await update.message.reply_text(
                f"📦  {p['product']}\n"
                f"📅  Validity : {days} day(s)\n\n"
                f"Step 2 — Send the price:\n(e.g. 7.00)"
            )

        # ── Add keys: price ──────────────────────────
        elif action == "addkeys_price":
            price = float(text)
            assert price >= 0
            _pending[uid] = {**p, "action": "addkeys_list", "price": price}
            await update.message.reply_text(
                f"📦  {p['product']}\n"
                f"📅  Validity : {p['days']} day(s)  |  💵 Price : {config.CURRENCY}{price:.2f}\n\n"
                f"Step 3 — Paste your keys (one per line):"
            )

        # ── Add keys: key list ───────────────────────
        elif action == "addkeys_list":
            keys = [k.strip() for k in text.split("\n") if k.strip()]
            if not keys:
                await _err("❌  No keys found. Paste one key per line."); return
            count = db.add_product_keys(p["product"], keys, p["days"], p["price"])
            await update.message.reply_text(
                f"✅  {count} Key(s) Added!\n"
                f"{_line()}\n"
                f"📦  Product  :  {p['product']}\n"
                f"📅  Validity :  {p['days']} day(s)\n"
                f"💵  Price    :  {config.CURRENCY}{p['price']:.2f}\n"
                f"🔑  Added    :  {count} key(s)"
            )

        # ── Payment settings ─────────────────────────
        elif action == "set_payment_method":
            db.set_config("payment_method", text)
            await update.message.reply_text(f"✅  Payment method set to: {text}")

        elif action == "set_account_id":
            db.set_config("payment_account", text)
            await update.message.reply_text(f"✅  Account number set to: {text}")

        elif action == "set_qr_code":
            db.set_config("payment_qr", text)
            await update.message.reply_text("✅  QR code URL saved.")

    except (ValueError, AssertionError):
        await _err()
    except Exception:
        logger.exception("on_message error action=%s", action)
        await _err("❌  Something went wrong. Try again or /cancel.")

# ══════════════════════════════════════════════════
#              BUTTON HANDLER
# ══════════════════════════════════════════════════

async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q    = update.callback_query
    await q.answer()
    user = q.from_user
    data = q.data
    try:
        await _route(q, user, data, ctx)
    except Exception:
        logger.exception("Button error data=%s", data)
        try:
            await q.message.reply_text("❌  An error occurred. Please try again.")
        except Exception: pass

async def _route(q, user, data: str, ctx):

    # ── Approve / Reject ──────────────────────────
    if data.startswith("approve_"):
        if not _is_admin(user.id):
            await q.answer("❌  Unauthorized!", show_alert=True); return
        target = int(data.split("_")[1])
        db.approve_user(target)
        row = db.get_user(target)
        await q.edit_message_text(
            f"✅  User Approved\n{_line()}\n"
            f"🆔  {target}  @{row['username'] if row else 'N/A'}"
        )
        try:
            await ctx.bot.send_message(
                target,
                f"🎉  Access Granted!\n{_line()}\n"
                f"Your account has been approved.\n"
                f"Type /start to begin using the bot."
            )
        except Exception: pass
        return

    if data.startswith("reject_"):
        if not _is_admin(user.id):
            await q.answer("❌  Unauthorized!", show_alert=True); return
        target = int(data.split("_")[1])
        db.reject_user(target)
        row = db.get_user(target)
        await q.edit_message_text(
            f"🚫  User Rejected\n{_line()}\n"
            f"🆔  {target}  @{row['username'] if row else 'N/A'}"
        )
        try:
            await ctx.bot.send_message(target, "🚫  Your access request has been rejected by the admin.")
        except Exception: pass
        return

    # ── Approval guard ────────────────────────────
    if not _is_admin(user.id):
        if db.get_status(user.id) != "approved":
            await q.answer("⏳  Access not granted yet!", show_alert=True); return

    # ══════════════════════════════════════════════
    #              ADMIN PANEL
    # ══════════════════════════════════════════════

    if data == "adm_main":
        _, _, _, _, pending = db.get_stats()
        await q.edit_message_text(
            f"🔧  Admin Panel\n{_line()}\n{config.BOT_NAME}",
            reply_markup=kb_admin_main(pending)
        )

    elif data == "adm_stats":
        tu, tk, sk, rev, pending = db.get_stats()
        await q.edit_message_text(
            f"📊  Statistics\n"
            f"{_line()}\n"
            f"👥  Total Users   :  {tu}\n"
            f"⏳  Pending       :  {pending}\n"
            f"🔑  Total Keys    :  {tk}\n"
            f"✅  Keys Sold     :  {sk}\n"
            f"📦  Available     :  {tk - sk}\n"
            f"💵  Revenue       :  {config.CURRENCY}{rev:.2f}\n"
            f"{_line()}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("◀️  Back", callback_data="adm_main")
            ]])
        )

    # ── Users ─────────────────────────────────────
    elif data == "adm_users":
        users = db.get_all_users()
        if not users:
            await q.edit_message_text("👥  No users yet.", reply_markup=kb_back("adm_main")); return
        btns = []
        for uid, uname, bal, status in users[:20]:
            icon = _status_icon(status)
            btns.append([InlineKeyboardButton(
                f"{icon}  @{uname or uid}   {config.CURRENCY}{bal:.2f}",
                callback_data=f"adm_user_{uid}"
            )])
        btns.append([InlineKeyboardButton("◀️  Back", callback_data="adm_main")])
        await q.edit_message_text(
            f"👥  All Users  ({len(users)})\n"
            f"✅ approved  ⏳ pending  🚫 banned",
            reply_markup=InlineKeyboardMarkup(btns)
        )

    elif data.startswith("adm_user_"):
        target = int(data.split("_")[2])
        row    = db.get_user(target)
        bal    = db.get_balance(target)
        status = row["status"] if row else "unknown"
        await q.edit_message_text(
            f"👤  User Detail\n"
            f"{_line()}\n"
            f"🆔  ID       :  {target}\n"
            f"📛  Username :  @{row['username'] if row else 'N/A'}\n"
            f"💰  Balance  :  {config.CURRENCY}{bal:.2f}\n"
            f"📋  Status   :  {_status_icon(status)} {status.capitalize()}\n"
            f"📅  Joined   :  {row['joined'][:10] if row else 'N/A'}",
            reply_markup=kb_user_actions(target, status)
        )

    elif data.startswith("adm_addbal_"):
        if not _is_admin(user.id): return
        target = int(data.split("_")[2])
        _pending[user.id] = {"action": "add_balance", "target": target}
        row = db.get_user(target)
        await q.edit_message_text(
            f"➕  Add Balance\n{_line()}\n"
            f"User     :  {target}  @{row['username'] if row else 'N/A'}\n"
            f"Current  :  {config.CURRENCY}{db.get_balance(target):.2f}\n\n"
            f"Type the amount to add:"
        )

    elif data.startswith("adm_deduct_"):
        if not _is_admin(user.id): return
        target = int(data.split("_")[2])
        _pending[user.id] = {"action": "deduct_balance", "target": target}
        row = db.get_user(target)
        await q.edit_message_text(
            f"➖  Deduct Balance\n{_line()}\n"
            f"User     :  {target}  @{row['username'] if row else 'N/A'}\n"
            f"Current  :  {config.CURRENCY}{db.get_balance(target):.2f}\n\n"
            f"Type the amount to deduct:"
        )

    elif data.startswith("adm_ban_"):
        if not _is_admin(user.id): return
        target = int(data.split("_")[2])
        db.ban_user(target)
        row = db.get_user(target)
        await q.edit_message_text(
            f"🚫  User Banned\n{_line()}\n"
            f"🆔  {target}  @{row['username'] if row else 'N/A'}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("◀️  Back", callback_data="adm_users")
            ]])
        )
        try:
            await ctx.bot.send_message(target, "🚫  Your account has been banned.")
        except Exception: pass

    elif data == "adm_pending":
        users = db.get_pending_users()
        if not users:
            await q.edit_message_text(
                "✅  No pending users.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("◀️  Back", callback_data="adm_main")
                ]])
            ); return
        btns = [[InlineKeyboardButton(
            f"⏳  @{uname or uid}  ({joined[:10]})",
            callback_data=f"adm_user_{uid}"
        )] for uid, uname, joined in users]
        btns.append([InlineKeyboardButton("◀️  Back", callback_data="adm_main")])
        await q.edit_message_text(
            f"⏳  Pending Approvals  ({len(users)})",
            reply_markup=InlineKeyboardMarkup(btns)
        )

    # ── Products ──────────────────────────────────
    elif data == "adm_products":
        products = db.list_all_products()
        btns = []
        for p in products:
            total, sold = db.get_product_stock(p)
            avail = total - sold
            stock_icon = "🟢" if avail > 0 else "🔴"
            btns.append([InlineKeyboardButton(
                f"{stock_icon}  {p}   ({avail} keys)",
                callback_data=f"adm_prod_{p.replace(' ', '_')}"
            )])
        btns.append([InlineKeyboardButton("➕  Create New Product", callback_data="adm_newproduct")])
        btns.append([InlineKeyboardButton("◀️  Back",              callback_data="adm_main")])
        await q.edit_message_text(
            f"📦  Products  ({len(products)})\n"
            f"🟢 = in stock   🔴 = out of stock\n"
            f"{_line()}\n"
            f"Select a product to manage or create a new one:",
            reply_markup=InlineKeyboardMarkup(btns)
        )

    elif data.startswith("adm_prod_"):
        safe    = data[9:]
        product = safe.replace("_", " ")
        total, sold = db.get_product_stock(product)
        opts = db.get_key_options(product)
        lines = [f"📦  {product}", _line()]
        lines.append(f"Total: {total}  |  Sold: {sold}  |  Available: {total - sold}\n")
        if opts:
            lines.append("Stock breakdown:")
            for days, price, cnt in opts:
                bar = "🟩" * min(cnt, 5) + ("+" if cnt > 5 else "")
                lines.append(f"  {days}d  —  {config.CURRENCY}{price:.2f}  —  {cnt} keys  {bar}")
        else:
            lines.append("  (No keys in stock)")
        await q.edit_message_text(
            "\n".join(lines),
            reply_markup=kb_product_admin(product)
        )

    elif data == "adm_newproduct":
        if not _is_admin(user.id): return
        _pending[user.id] = {"action": "new_product_name"}
        await q.edit_message_text(
            f"📦  Create New Product\n{_line()}\n\n"
            f"Send the product name:\n"
            f"(e.g. DRIP ANDROID, VPN PRO)\n\n"
            f"You can add keys to it afterwards."
        )

    elif data.startswith("adm_addkeys_"):
        if not _is_admin(user.id): return
        safe    = data[12:]
        product = safe.replace("_", " ")
        _pending[user.id] = {"action": "addkeys_days", "product": product}
        await q.edit_message_text(
            f"🔑  Add Keys to: {product}\n"
            f"{_line()}\n\n"
            f"Step 1 — Send validity (days):\n"
            f"(e.g. 1, 7, 30, 90)"
        )

    elif data.startswith("adm_stock_"):
        safe    = data[10:]
        product = safe.replace("_", " ")
        total, sold = db.get_product_stock(product)
        opts = db.get_key_options(product)
        lines = [f"📊  Stock Report: {product}", _line()]
        for days, price, cnt in opts:
            lines.append(f"  {days} day(s)  |  {config.CURRENCY}{price:.2f}  |  {cnt} available")
        lines.append(f"\n🔢  Total sold: {sold} / {total}")
        await q.edit_message_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("◀️  Back", callback_data=f"adm_prod_{safe}")
            ]])
        )

    elif data.startswith("adm_delprod_"):
        if not _is_admin(user.id): return
        safe    = data[12:]
        product = safe.replace("_", " ")
        deleted = db.delete_product_entry(product)
        await q.edit_message_text(
            f"🗑️  Product Deleted\n{_line()}\n"
            f"📦  {product}\n"
            f"🔑  {deleted} unsold key(s) removed.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("◀️  Back", callback_data="adm_products")
            ]])
        )

    # ── Payment settings ──────────────────────────
    elif data == "adm_payment":
        method  = db.get_config("payment_method", "Not set")
        account = db.get_config("payment_account", "Not set")
        qr      = db.get_config("payment_qr", "Not set")
        short   = (qr[:40] + "…") if len(qr) > 40 else qr
        await q.edit_message_text(
            f"⚙️  Payment Settings\n"
            f"{_line()}\n"
            f"💳  Method   :  {method}\n"
            f"📱  Account  :  {account}\n"
            f"🖼️  QR URL   :  {short}\n\n"
            f"Tap to update:",
            reply_markup=kb_payment()
        )

    elif data == "adm_set_method":
        if not _is_admin(user.id): return
        _pending[user.id] = {"action": "set_payment_method"}
        await q.edit_message_text(
            "💳  Send the payment method name:\n(e.g. bKash, Nagad, Rocket, USDT)"
        )

    elif data == "adm_set_account":
        if not _is_admin(user.id): return
        _pending[user.id] = {"action": "set_account_id"}
        await q.edit_message_text("📱  Send the account number:\n(e.g. 01XXXXXXXXX)")

    elif data == "adm_set_qr":
        if not _is_admin(user.id): return
        _pending[user.id] = {"action": "set_qr_code"}
        await q.edit_message_text("🖼️  Send the QR code image URL:\n(e.g. https://...)")

    # ══════════════════════════════════════════════
    #               USER PANEL
    # ══════════════════════════════════════════════

    elif data == "main":
        await q.edit_message_text(
            _main_text(db.get_balance(user.id)), reply_markup=kb_main()
        )

    elif data == "products":
        products = db.list_all_products()
        if not products:
            await q.edit_message_text(
                f"📦  No products available yet.\n\nCheck back later!",
                reply_markup=kb_back("main")
            ); return
        lines = [f"🛒  Product List\n{_line(26)}\n"]
        for p in products:
            opts   = db.get_key_options(p)
            in_stk = bool(opts)
            if in_stk:
                lo = min(o[1] for o in opts)
                lines.append(f"✅  {p}\n     💵 From: {config.CURRENCY}{lo:.2f}\n")
            else:
                lines.append(f"🔴  {p}\n     ⛔ Out of Stock\n")
        lines.append(_line(26))
        lines.append("👇  Tap a product to buy:")
        btns = [[InlineKeyboardButton(f"🛒  {p}", callback_data=f"buy_{p}")] for p in products]
        btns.append([InlineKeyboardButton("🏠  Main Menu", callback_data="main")])
        await q.edit_message_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(btns)
        )

    elif data.startswith("buy_"):
        product = data[4:]
        balance = db.get_balance(user.id)
        opts    = db.get_key_options(product)
        if not opts:
            await q.edit_message_text(
                f"📦  {product}\n"
                f"{_line()}\n"
                f"⛔  Out of Stock\n\n"
                f"This product is currently unavailable.\n"
                f"Please check back later or contact the admin.",
                reply_markup=kb_back("products")
            ); return
        btns = [
            [InlineKeyboardButton(
                f"📅  {days} Day{'s' if days > 1 else ''}   —   {config.CURRENCY}{price:.2f}",
                callback_data=f"confirm_{product}_{days}"
            )]
            for days, price, count in opts
        ]
        btns.append([InlineKeyboardButton("◀️  Back", callback_data="products")])
        await q.edit_message_text(
            f"📦  {product}\n"
            f"{_line()}\n"
            f"💰  Your Balance :  {config.CURRENCY}{balance:.2f}\n\n"
            f"Select a plan:",
            reply_markup=InlineKeyboardMarkup(btns)
        )

    elif data.startswith("confirm_"):
        _, product, days_str = data.split("_", 2)
        days    = int(days_str)
        balance = db.get_balance(user.id)
        opts    = db.get_key_options(product)
        price   = next((o[1] for o in opts if o[0] == days), None)
        if price is None:
            await q.edit_message_text("❌  Option not found."); return
        after      = balance - price
        affordable = after >= 0
        await q.edit_message_text(
            f"🛒  Confirm Purchase\n"
            f"{_line()}\n"
            f"📦  Product  :  {product}\n"
            f"📅  Plan     :  {days} day{'s' if days > 1 else ''}\n"
            f"💵  Price    :  {config.CURRENCY}{price:.2f}\n"
            f"💰  Balance  :  {config.CURRENCY}{balance:.2f}\n"
            f"📊  After    :  {config.CURRENCY}{after:.2f}\n"
            f"{_line()}\n"
            f"{'✅  Tap Confirm to proceed.' if affordable else '❌  Insufficient balance!'}",
            reply_markup=InlineKeyboardMarkup(
                [[
                    InlineKeyboardButton("✅  Confirm", callback_data=f"dopurchase_{product}_{days}"),
                    InlineKeyboardButton("❌  Cancel",  callback_data="products"),
                ]] if affordable else [[
                    InlineKeyboardButton("◀️  Back", callback_data="products")
                ]]
            )
        )

    elif data.startswith("dopurchase_"):
        _, product, days_str = data.split("_", 2)
        days    = int(days_str)
        balance = db.get_balance(user.id)
        opts    = db.get_key_options(product)
        price   = next((o[1] for o in opts if o[0] == days), None)
        if price is None or balance < price:
            await q.edit_message_text("❌  Insufficient balance!", reply_markup=kb_back("main")); return
        result = db.buy_key(user.id, product, days)
        if not result:
            await q.edit_message_text("❌  No keys available right now!", reply_markup=kb_back("products")); return
        key_value, paid = result
        await q.edit_message_text(
            _purchase_success_text(product, days, paid, key_value),
            reply_markup=kb_back("main")
        )

    elif data == "balance":
        balance = db.get_balance(user.id)
        method  = db.get_config("payment_method", "")
        account = db.get_config("payment_account", "")
        btns = []
        if method and account:
            btns.append([InlineKeyboardButton("💳  Deposit", callback_data="deposit")])
        btns.append([InlineKeyboardButton("🏠  Main Menu", callback_data="main")])
        await q.edit_message_text(
            f"💰  Your Balance\n"
            f"{_line()}\n"
            f"💳  Current  :  {config.CURRENCY}{balance:.2f}\n"
            f"📅  Date     :  {_date()}\n"
            f"{_line()}",
            reply_markup=InlineKeyboardMarkup(btns)
        )

    elif data == "deposit":
        method  = db.get_config("payment_method", "N/A")
        account = db.get_config("payment_account", "N/A")
        qr_url  = db.get_config("payment_qr", "")
        text = (
            f"💳  Deposit Instructions\n"
            f"{_line()}\n"
            f"📲  Method   :  {method}\n"
            f"📱  Account  :  {account}\n"
            f"{_line()}\n\n"
            f"1️⃣  Send your amount to the account above\n"
            f"2️⃣  Send your Transaction ID to the admin\n"
            f"3️⃣  Admin will credit your account\n\n"
            f"⚠️  Contact admin after payment."
        )
        btns = [[InlineKeyboardButton("◀️  Back", callback_data="balance")]]
        if qr_url:
            try:
                await q.message.reply_photo(photo=qr_url, caption=text, reply_markup=InlineKeyboardMarkup(btns))
                await q.message.delete()
                return
            except Exception: pass
        await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(btns))

    elif data == "history":
        txns = db.get_transactions(user.id)
        if not txns:
            await q.edit_message_text("📋  No transactions yet.", reply_markup=kb_back("main")); return
        icons = {"purchase": "🛒", "deposit": "💰", "deduct": "➖"}
        labels = {"purchase": "Purchase", "deposit": "Deposit", "deduct": "Deduction"}
        lines = [f"📋  Transaction History\n{_line()}\n"]
        for ttype, amount, desc, created in txns:
            icon  = icons.get(ttype, "•")
            label = labels.get(ttype, ttype)
            lines.append(f"{icon}  {label}\n  {desc}\n  {config.CURRENCY}{abs(amount):.2f}  •  {created[:16]}\n")
        await q.edit_message_text("\n".join(lines), reply_markup=kb_back("main"))

    elif data == "mykeys":
        keys = db.get_my_keys(user.id)
        if not keys:
            await q.edit_message_text("🔑  No keys purchased yet.", reply_markup=kb_back("main")); return
        lines = [f"🔑  My Keys\n{_line()}\n"]
        for product, key_value, days, sold_at in keys:
            lines.append(
                f"📦  {product}  ({days}d)\n"
                f"🔑  {key_value}\n"
                f"📅  {sold_at[:16] if sold_at else 'N/A'}\n"
            )
        await q.edit_message_text("\n".join(lines), reply_markup=kb_back("main"))

    elif data == "help":
        await q.edit_message_text(
            f"❓  Help Center\n"
            f"{_line()}\n"
            f"🛒  Shop      —  Browse & buy keys\n"
            f"💰  Balance   —  View funds & deposit\n"
            f"📋  History   —  Past transactions\n"
            f"🔑  My Keys   —  Your purchased keys\n"
            f"👤  Profile   —  Your account info\n"
            f"{_line()}\n"
            f"For support, contact the admin.",
            reply_markup=kb_back("main")
        )

    elif data == "profile":
        row    = db.get_user(user.id)
        bal    = db.get_balance(user.id)
        joined = row["joined"][:10] if row else "N/A"
        await q.edit_message_text(
            f"👤  Profile\n"
            f"{_line()}\n"
            f"🆔  ID        :  {user.id}\n"
            f"👤  Username  :  @{user.username or 'N/A'}\n"
            f"💰  Balance   :  {config.CURRENCY}{bal:.2f}\n"
            f"✅  Status    :  Active\n"
            f"📅  Joined    :  {joined}\n"
            f"🕐  Time      :  {_now()}\n"
            f"{_line()}",
            reply_markup=kb_back("main")
        )

# ══════════════════════════════════════════════════
#             ADMIN COMMANDS
# ══════════════════════════════════════════════════

async def cmd_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        await update.message.reply_text("❌  Unauthorized."); return
    _, _, _, _, pending = db.get_stats()
    await update.message.reply_text(
        f"🔧  Admin Panel\n{_line()}\n{config.BOT_NAME}",
        reply_markup=kb_admin_main(pending)
    )

async def cmd_broadcast(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id): return
    msg = " ".join(ctx.args)
    if not msg:
        await update.message.reply_text("Usage: /broadcast <message>"); return
    users = db.get_all_users()
    sent  = 0
    for uid, *_ in users:
        try:
            await ctx.bot.send_message(uid, msg); sent += 1
        except Exception: pass
    await update.message.reply_text(f"✅  Sent to {sent}/{len(users)} users.")

async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    _pending.pop(update.effective_user.id, None)
    await update.message.reply_text("❌  Cancelled.")

async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    if isinstance(ctx.error, (NetworkError, TimedOut)):
        logger.warning("Network issue (auto-retrying): %s", ctx.error)
    else:
        logger.exception("Unhandled error", exc_info=ctx.error)

# ══════════════════════════════════════════════════
#                     MAIN
# ══════════════════════════════════════════════════

def main():
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set!")
    db.init_db()
    _start_ping_server()

    app = Application.builder().token(config.BOT_TOKEN).build()
    app.add_error_handler(on_error)
    app.add_handler(CommandHandler("start",     cmd_start))
    app.add_handler(CommandHandler("admin",     cmd_admin))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("cancel",    cmd_cancel))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    logger.info("✅  %s is running...", config.BOT_NAME)
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
