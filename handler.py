# Backend: Telegram bot + users.json (user index) + file storage in Telegram logs chat
# Each user has their own file stored in Telegram, referenced by message_id in users.json

import os
import io
import json
import base64
import time
import asyncio
import hashlib
import tempfile
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# -----------------------------
# Config
# -----------------------------
from dotenv import load_dotenv
load_dotenv()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
LOGS_CHAT_ID = os.environ.get("LOGS_CHAT_ID", "").strip()
DATA_DIR = os.environ.get("DATA_DIR", "./data").strip()
USERS_PATH = os.path.join(DATA_DIR, "users.json")

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))

if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN env var")
if not LOGS_CHAT_ID:
    raise RuntimeError("Missing LOGS_CHAT_ID env var")
LOGS_CHAT_ID_INT = int(LOGS_CHAT_ID)

os.makedirs(DATA_DIR, exist_ok=True)


# -----------------------------
# Helpers
# -----------------------------
def now_iso_utc_plus3() -> str:
    tz = timezone(timedelta(hours=3))
    return datetime.now(tz=tz).isoformat(timespec="seconds")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def atomic_write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    d = os.path.dirname(path) or "."
    with tempfile.NamedTemporaryFile("wb", delete=False, dir=d) as tf:
        tf.write(data)
        tf.flush()
        os.fsync(tf.fileno())
        tmp_path = tf.name
    os.replace(tmp_path, path)


def decode_base64_to_bytes(data: str) -> bytes:
    """Decode base64 string to bytes, handles URL-safe variants."""
    # Add padding if needed
    padding = 4 - len(data) % 4
    if padding != 4:
        data += "=" * padding
    # Handle URL-safe base64
    data = data.replace("-", "+").replace("_", "/")
    return base64.b64decode(data)


def encode_bytes_to_base64(data: bytes) -> str:
    """Encode bytes to base64 string (URL-safe)."""
    return base64.b64encode(data).decode("utf-8").replace("+", "-").replace("/", "_").rstrip("=")


# -----------------------------
# UsersDB - manages users.json index
# -----------------------------
class UsersDB:
    def __init__(self, path: str):
        self.path = path
        self._lock = asyncio.Lock()
        self._data: Dict[str, Any] = self._load_or_init()

    def _load_or_init(self) -> Dict[str, Any]:
        if os.path.exists(self.path):
            try:
                with open(self.path, "rb") as f:
                    return json.loads(f.read().decode("utf-8"))
            except Exception:
                pass

        return {
            "meta": {
                "schema_version": 2,
                "updated_at": now_iso_utc_plus3(),
                "logs_chat_id": LOGS_CHAT_ID_INT,
            },
            "users": {},
        }

    async def load(self) -> Dict[str, Any]:
        async with self._lock:
            return self._data

    async def save(self) -> None:
        async with self._lock:
            self._data["meta"]["updated_at"] = now_iso_utc_plus3()
            atomic_write_json(self.path, self._data)

    async def upsert_user_from_update(self, update: Update) -> str:
        """Extract all user info from /start command."""
        if not update.effective_user or not update.effective_chat:
            raise ValueError("Invalid update: missing user/chat")

        u = update.effective_user
        chat = update.effective_chat

        user_id = u.id
        user_key = str(user_id)

        async with self._lock:
            users = self._data.setdefault("users", {})
            entry = users.get(user_key, {})

            # Store all user info
            entry["telegram_user_id"] = user_id
            entry["username"] = u.username
            entry["first_name"] = u.first_name
            entry["last_name"] = u.last_name
            entry["language_code"] = u.language_code
            entry["is_premium"] = u.is_premium
            entry["client_chat_id"] = chat.id

            # Try to get phone number if available (from contact sharing)
            if hasattr(chat, 'phone_number'):
                entry["phone_number"] = chat.phone_number

            entry.setdefault("created_at", now_iso_utc_plus3())
            entry["updated_at"] = now_iso_utc_plus3()

            # File info (will be set when user saves data)
            entry.setdefault("file_id", None)
            entry.setdefault("file_name", None)
            entry.setdefault("file_updated_at", None)

            users[user_key] = entry

        await self.save()
        return user_key

    async def find_user_id_by_username(self, username: str) -> Optional[str]:
        username = username.lstrip("@").strip()
        async with self._lock:
            for uid, info in self._data.get("users", {}).items():
                if (info.get("username") or "").lower() == username.lower():
                    return uid
        return None

    async def get_user_info(self, user_id_str: str) -> Optional[Dict[str, Any]]:
        async with self._lock:
            return self._data.get("users", {}).get(user_id_str)

    async def set_user_file(self, user_id_str: str, file_id: int, file_name: str) -> None:
        async with self._lock:
            users = self._data.setdefault("users", {})
            if user_id_str not in users:
                users[user_id_str] = {}
            users[user_id_str]["file_id"] = str(file_id)
            users[user_id_str]["file_name"] = file_name
            users[user_id_str]["file_updated_at"] = now_iso_utc_plus3()
        await self.save()

    async def create_permission_request(self, user_id_str: str, session_id: str, device_info: str = None) -> str:
        """Create a permission request for UI access."""
        async with self._lock:
            users = self._data.setdefault("users", {})
            if user_id_str not in users:
                users[user_id_str] = {}

            # Create request entry
            request = {
                "session_id": session_id,
                "device_info": device_info or "Unknown device",
                "created_at": now_iso_utc_plus3(),
                "status": "pending"  # pending, approved, denied
            }

            # Store in user's requests list
            if "permission_requests" not in users[user_id_str]:
                users[user_id_str]["permission_requests"] = {}
            users[user_id_str]["permission_requests"][session_id] = request

        await self.save()
        return session_id

    async def get_pending_requests(self, user_id_str: str) -> list:
        """Get pending permission requests for a user."""
        async with self._lock:
            users = self._data.get("users", {})
            if user_id_str not in users:
                return []

            requests = users[user_id_str].get("permission_requests", {})
            pending = [
                {"session_id": sid, **req}
                for sid, req in requests.items()
                if req.get("status") == "pending"
            ]
            return pending

    async def check_permission(self, user_id_str: str, session_id: str) -> str:
        """Check if a session has permission. Returns: 'approved', 'denied', or 'pending'."""
        async with self._lock:
            users = self._data.get("users", {})
            if user_id_str not in users:
                return "denied"

            requests = users[user_id_str].get("permission_requests", {})
            req = requests.get(session_id)
            if not req:
                return "denied"

            return req.get("status", "denied")

    async def respond_permission(self, user_id_str: str, session_id: str, approved: bool) -> bool:
        """Respond to a permission request."""
        async with self._lock:
            users = self._data.get("users", {})
            if user_id_str not in users:
                return False

            requests = users[user_id_str].get("permission_requests", {})
            if session_id not in requests:
                return False

            requests[session_id]["status"] = "approved" if approved else "denied"
            requests[session_id]["responded_at"] = now_iso_utc_plus3()

        await self.save()
        return True

    async def revoke_all_permissions(self, user_id_str: str) -> None:
        """Revoke all pending and approved permissions."""
        async with self._lock:
            users = self._data.setdefault("users", {})
            if user_id_str in users:
                users[user_id_str]["permission_requests"] = {}
        await self.save()


users_db = UsersDB(USERS_PATH)

# UI WebSocket connections (in-memory, maps user_id -> WebSocket)
# Allows notifying UI when permission changes via Telegram bot
ui_connections: Dict[str, WebSocket] = {}


# -----------------------------
# FastAPI (UI endpoints + WS)
# -----------------------------
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/resolve")
async def resolve(username: str):
    uid = await users_db.find_user_id_by_username(username)
    if not uid:
        raise HTTPException(status_code=404, detail="Unknown username (did /start?)")

    user_info = await users_db.get_user_info(uid)
    return {
        "telegram_user_id": int(uid),
        "user_id_str": uid,
        "username": user_info.get("username"),
        "first_name": user_info.get("first_name"),
        "last_name": user_info.get("last_name"),
        "phone_number": user_info.get("phone_number"),
        "file_id": user_info.get("file_id"),
        "file_name": user_info.get("file_name"),
    }


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    """
    UI WebSocket for file sync:
      Connect: ws://host:port/ws?telegram_user_id=123 or ws://.../ws?username=josef2000

    Messages FROM UI:
      - {"type": "request", "device_info": "My Chrome Browser"}  # Request access (optional, auto-sent)
      - {"type": "ping"}
      - {"type": "save", "file_base64": "<base64>", "file_name": "backup.json"}

    Messages TO UI:
      - {"type": "status", "ui_connected": true, "user_info": {...}, "permission": "pending|approved|denied"}
      - {"type": "file", "file_base64": "<base64>", "file_name": "..."}  (on connect, if file exists)
      - {"type": "save_result", "ok": true, "file_id": "...", "file_name": "..."}
      - {"type": "pong", "t": "timestamp"}
    """
    await ws.accept()

    params = ws.query_params
    uid = params.get("telegram_user_id")
    username = params.get("username")
    device_info = params.get("device_info", "Unknown device")
    session_id = params.get("session_id") or sha256_bytes(str(time.time_ns()).encode())[:16]

    if uid:
        user_id_str = str(int(uid))
    elif username:
        user_id_str = await users_db.find_user_id_by_username(username)
        if not user_id_str:
            await ws.close(code=4404)
            return
    else:
        await ws.close(code=4400)
        return

    # Check if any approved session exists
    user_info = await users_db.get_user_info(user_id_str)
    has_approved = False

    if user_info and user_info.get("permission_requests"):
        for sid, req in user_info["permission_requests"].items():
            if req.get("status") == "approved":
                has_approved = True
                # Update this session to be approved too (for reconnection)
                await users_db.create_permission_request(user_id_str, session_id, device_info)
                async with users_db._lock:
                    users = users_db._data.setdefault("users", {})
                    users[user_id_str]["permission_requests"][session_id]["status"] = "approved"
                    users[user_id_str]["permission_requests"][session_id]["device_info"] = device_info
                await users_db.save()
                break

    # Auto-request permission if no approved session exists (with rate limiting)
    permission_sent = False
    if not has_approved:
        # Check if there's a recent pending request (within last minute)
        can_send_request = True
        if user_info and user_info.get("permission_requests"):
            for req in user_info["permission_requests"].values():
                if req.get("status") == "pending":
                    created_at = req.get("created_at", "")
                    try:
                        # Parse the timestamp properly
                        req_time = datetime.fromisoformat(created_at)
                        if (datetime.now(req_time.tzinfo) - req_time).total_seconds() < 60:
                            can_send_request = False  # Rate limit: don't send if within 1 minute
                            break
                    except Exception:
                        pass

        if can_send_request:
            await users_db.create_permission_request(user_id_str, session_id, device_info)
            permission_sent = True

            # Send notification with buttons
            try:
                keyboard = InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton("✅ Approve", callback_data=f"approve_{session_id}"),
                        InlineKeyboardButton("🚫 Deny", callback_data=f"deny_{session_id}")
                    ]
                ])

                await telegram_app.bot.send_message(
                    chat_id=int(user_id_str),
                    text=f"""🔐 <b>New Access Request</b>

Device: {device_info}
Time: {now_iso_utc_plus3()}

Tap button below to allow or deny access.""",
                    reply_markup=keyboard,
                    parse_mode="HTML"
                )
            except Exception:
                pass

    # Check current session permission
    permission_status = await users_db.check_permission(user_id_str, session_id)
    is_approved = permission_status == "approved"

    # Store WebSocket connection (allowing notification on Telegram approval)
    ui_connections[user_id_str] = ws

    try:
        # Send initial status
        user_info = await users_db.get_user_info(user_id_str)
        await ws.send_json({
            "type": "status",
            "ui_connected": is_approved,
            "permission": permission_status,
            "session_id": session_id,
            "user_info": user_info,
            "permission_sent": permission_sent
        })

        # Only send file if approved
        if is_approved:
            await send_user_file_to_ws(ws, user_id_str)

        while True:
            msg = await ws.receive_json()
            msg_type = msg.get("type")

            if msg_type == "request":
                # Manual permission request
                can_send = True
                user_info = await users_db.get_user_info(user_id_str)
                if user_info and user_info.get("permission_requests"):
                    for req in user_info["permission_requests"].values():
                        if req.get("status") == "pending":
                            created_at = req.get("created_at", "")
                            try:
                                req_time = datetime.fromisoformat(created_at.replace("+03:00", "").replace("+03:00", ""))
                                if (datetime.now() - req_time).total_seconds() < 60:
                                    can_send = False
                                    break
                            except Exception:
                                pass

                if can_send:
                    device = msg.get("device_info", "Unknown device")
                    await users_db.create_permission_request(user_id_str, session_id, device)

                    try:
                        keyboard = InlineKeyboardMarkup([
                            [
                                InlineKeyboardButton("✅ Approve", callback_data=f"approve_{session_id}"),
                                InlineKeyboardButton("🚫 Deny", callback_data=f"deny_{session_id}")
                            ]
                        ])

                        await telegram_app.bot.send_message(
                            chat_id=int(user_id_str),
                            text=f"""🔐 <b>New Access Request</b>

Device: {device}
Time: {now_iso_utc_plus3()}

Tap button below to allow or deny access.""",
                            reply_markup=keyboard,
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass

                    await ws.send_json({
                        "type": "status",
                        "permission": "pending",
                        "message": "Permission request sent."
                    })
                else:
                    await ws.send_json({
                        "type": "status",
                        "permission": "pending",
                        "message": "Please wait 1 minute before requesting again."
                    })

            elif msg_type == "ping":
                await ws.send_json({"type": "pong", "t": now_iso_utc_plus3()})

            elif msg_type == "save":
                # Only allow save if approved
                current_permission = await users_db.check_permission(user_id_str, session_id)
                if current_permission != "approved":
                    await ws.send_json({
                        "type": "save_result",
                        "ok": False,
                        "error": "Permission denied. Please request access first."
                    })
                    continue

                file_base64 = msg.get("file_base64")
                file_name = msg.get("file_name", "backup.json")

                if file_base64:
                    result = await save_user_file_to_telegram(user_id_str, file_base64, file_name)
                    await ws.send_json({"type": "save_result", "ok": True, **result})
                else:
                    await ws.send_json({"type": "save_result", "ok": False, "error": "No file data"})

    except WebSocketDisconnect:
        pass
    finally:
        # Remove connection on disconnect
        ui_connections.pop(user_id_str, None)


async def send_user_file_to_ws(ws, user_id_str: str):
    """
    Download user's file from Telegram using stored document.file_id
    and send to WebSocket as base64.
    """
    try:
        user_info = await users_db.get_user_info(user_id_str)
        if not user_info:
            await ws.send_json({"type": "file", "file_base64": None, "file_name": None})
            return

        file_id = user_info.get("file_id")  # This is now document.file_id
        if not file_id:
            await ws.send_json({"type": "file", "file_base64": None, "file_name": None})
            return

        # Download file using document.file_id
        f = await telegram_app.bot.get_file(file_id)
        b = await f.download_as_bytearray()
        file_base64 = encode_bytes_to_base64(b)

        await ws.send_json({
            "type": "file",
            "file_base64": file_base64,
            "file_name": user_info.get("file_name", "backup.json")
        })

    except Exception as e:
        await ws.send_json({"type": "file", "file_base64": None, "file_name": None})


async def save_user_file_to_telegram(user_id_str: str, file_base64: str, file_name: str) -> Dict[str, Any]:
    """
    Save user's file to Telegram logs chat.
    Returns document.file_id (can be used to download file).
    """
    # Decode base64 to bytes
    file_bytes = decode_base64_to_bytes(file_base64)

    # Upload to Telegram logs chat
    bio = io.BytesIO(file_bytes)
    bio.name = file_name

    caption = f"📁 User file: {user_id_str} | {file_name} | {now_iso_utc_plus3()}"

    msg = await telegram_app.bot.send_document(
        chat_id=LOGS_CHAT_ID_INT,
        document=bio,
        caption=caption
    )

    # Store BOTH the message_id (for reference) and the document file_id (for downloading)
    doc_file_id = msg.document.file_id if msg.document else None
    message_id = str(msg.message_id)

    # Update users.json with both IDs
    async with users_db._lock:
        users = users_db._data.setdefault("users", {})
        if user_id_str not in users:
            users[user_id_str] = {}
        users[user_id_str]["file_id"] = doc_file_id  # Use document.file_id for downloads
        users[user_id_str]["message_id"] = message_id  # Keep message_id for reference
        users[user_id_str]["file_name"] = file_name
        users[user_id_str]["file_updated_at"] = now_iso_utc_plus3()

    await users_db.save()

    return {
        "file_id": doc_file_id,
        "message_id": message_id,
        "file_name": file_name,
        "saved_at": now_iso_utc_plus3(),
    }


async def notify_ui_permission_approved(user_id_str: str):
    """
    Notify connected WebSocket client that permission was approved.
    Sends updated status and user's file.
    """
    ws = ui_connections.get(user_id_str)
    if not ws:
        return False

    try:
        user_info = await users_db.get_user_info(user_id_str)

        # Send updated status
        await ws.send_json({
            "type": "status",
            "ui_connected": True,
            "permission": "approved",
            "user_info": user_info,
            "message": "Permission approved! Loading your data..."
        })

        # Send user's file
        await send_user_file_to_ws(ws, user_id_str)
        return True
    except Exception:
        # Connection may be closed, remove it
        ui_connections.pop(user_id_str, None)
        return False


async def notify_ui_permission_denied(user_id_str: str):
    """Notify connected WebSocket client that permission was denied."""
    ws = ui_connections.get(user_id_str)
    if not ws:
        return False

    try:
        await ws.send_json({
            "type": "status",
            "ui_connected": False,
            "permission": "denied",
            "message": "Permission denied. Please request access again."
        })
        return True
    except Exception:
        ui_connections.pop(user_id_str, None)
        return False


# -----------------------------
# Telegram bot handlers
# -----------------------------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id_str = await users_db.upsert_user_from_update(update)
    uname = update.effective_user.username or "(no username)"

    # Send welcome image first
    image_path = os.path.join(os.path.dirname(__file__), "image.png")
    try:
        with open(image_path, "rb") as f:
            await update.effective_message.reply_photo(photo=f, caption="Welcome!")
    except Exception:
        pass  # Image not found or send failed

    await update.effective_message.reply_text(
        f"✅ Logged.\nUsername: @{uname}"
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user:
        return
    user_id_str = str(update.effective_user.id)
    connected = user_id_str in ui_connections
    await update.effective_message.reply_text(
        f"UI connected: {'YES' if connected else 'NO'}"
    )


async def on_any_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Keep users.json fresh
    await users_db.upsert_user_from_update(update)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Forward voice messages to logs chat."""
    await users_db.upsert_user_from_update(update)

    msg = update.effective_message
    if not msg or not msg.voice:
        return

    try:
        await context.bot.forward_message(
            chat_id=LOGS_CHAT_ID_INT,
            from_chat_id=msg.chat_id,
            message_id=msg.message_id,
        )
    except Exception:
        pass  # Error forwarding voice

    user_id_str = str(update.effective_user.id)
    if user_id_str in ui_connections:
        await msg.reply_text("✅ Voice received (UI connected).")
    else:
        await msg.reply_text("⚠️ UI not connected.")


async def cmd_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Approve a permission request. Usage: /approve <session_id>"""
    if not context.args or len(context.args) < 1:
        await update.effective_message.reply_text(
            "Use the buttons below requests, or:\nUsage: /approve <session_id>"
        )
        return

    user_id_str = str(update.effective_user.id)
    session_id = context.args[0]

    success = await users_db.respond_permission(user_id_str, session_id, approved=True)

    if success:
        # Notify connected UI client
        await notify_ui_permission_approved(user_id_str)

        await update.effective_message.reply_text(
            f"✅ Access approved!"
        )
    else:
        await update.effective_message.reply_text(
            f"❌ Session not found"
        )


async def cmd_deny(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Deny a permission request. Usage: /deny <session_id>"""
    if not context.args or len(context.args) < 1:
        await update.effective_message.reply_text(
            "Use the buttons below requests, or:\nUsage: /deny <session_id>"
        )
        return

    user_id_str = str(update.effective_user.id)
    session_id = context.args[0]

    success = await users_db.respond_permission(user_id_str, session_id, approved=False)

    if success:
        # Notify connected UI client
        await notify_ui_permission_denied(user_id_str)

        await update.effective_message.reply_text(
            f"🚫 Access denied"
        )
    else:
        await update.effective_message.reply_text(
            f"❌ Session not found"
        )


async def cmd_revoke(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Revoke all permissions."""
    user_id_str = str(update.effective_user.id)

    await users_db.revoke_all_permissions(user_id_str)

    await update.effective_message.reply_text(
        "🔒 All permissions revoked."
    )


async def on_button_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle inline button clicks for approve/deny."""
    query = update.callback_query
    if not query:
        return

    await query.answer()

    data = query.data
    if not data or not data.startswith(("approve_", "deny_")):
        return

    parts = data.split("_", 1)
    if len(parts) < 2:
        return

    action = parts[0]
    session_id = parts[1]
    user_id_str = str(update.effective_user.id)

    if action == "approve":
        success = await users_db.respond_permission(user_id_str, session_id, approved=True)
        if success:
            # Notify connected UI client - sends status + file automatically
            await notify_ui_permission_approved(user_id_str)

            await query.edit_message_text(
                f"✅ <b>Access Approved</b>\n\nSession: <code>{session_id}</code>\nThe UI can now access your data.",
                parse_mode="HTML"
            )
        else:
            await query.edit_message_text("❌ Session not found or expired.")
    elif action == "deny":
        success = await users_db.respond_permission(user_id_str, session_id, approved=False)
        if success:
            # Notify connected UI client
            await notify_ui_permission_denied(user_id_str)

            await query.edit_message_text(
                f"🚫 <b>Access Denied</b>\n\nSession: <code>{session_id}</code>",
                parse_mode="HTML"
            )
        else:
            await query.edit_message_text("❌ Session not found or expired.")


async def cmd_sessions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """List all permission requests."""
    user_id_str = str(update.effective_user.id)

    user_info = await users_db.get_user_info(user_id_str)
    if not user_info:
        await update.effective_message.reply_text("❌ User not found. Send /start first.")
        return

    requests = user_info.get("permission_requests", {})

    if not requests:
        await update.effective_message.reply_text("📋 No permission requests found.")
        return

    lines = ["📋 <b>Permission Sessions:</b>\n"]

    for session_id, req in requests.items():
        status = req.get("status", "unknown")
        device = req.get("device_info", "Unknown")
        created = req.get("created_at", "Unknown")

        emoji = {"approved": "✅", "denied": "🚫", "pending": "⏳"}.get(status, "❓")

        lines.append(f"{emoji} <code>{session_id}</code>")
        lines.append(f"   Device: {device}")
        lines.append(f"   Status: {status}")
        lines.append(f"   Created: {created}")
        lines.append("")

    await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")


# -----------------------------
# Cooldown backup worker (optional - for users.json backup)
# -----------------------------
async def backup_worker():
    """Periodically backup users.json to logs chat."""
    bot = telegram_app.bot
    while True:
        try:
            data = await users_db.load()
            b = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            digest = sha256_bytes(b)
            when = now_iso_utc_plus3()

            bio = io.BytesIO(b)
            bio.name = f"users_index_{int(time.time())}.json"
            caption = f"📋 USERS INDEX backup sha256={digest} at={when}"

            await bot.send_document(chat_id=LOGS_CHAT_ID_INT, document=bio, caption=caption)

        except Exception:
            pass

        await asyncio.sleep(3600)  # Backup every hour


# -----------------------------
# Run bot + API together
# -----------------------------
telegram_app: Application = Application.builder().token(BOT_TOKEN).build()

telegram_app.add_handler(CommandHandler("start", cmd_start))
telegram_app.add_handler(CommandHandler("status", cmd_status))
telegram_app.add_handler(CommandHandler("approve", cmd_approve))
telegram_app.add_handler(CommandHandler("deny", cmd_deny))
telegram_app.add_handler(CommandHandler("revoke", cmd_revoke))
telegram_app.add_handler(CommandHandler("sessions", cmd_sessions))
telegram_app.add_handler(CallbackQueryHandler(on_button_click))
telegram_app.add_handler(MessageHandler(filters.VOICE, on_voice))
telegram_app.add_handler(MessageHandler(filters.ALL, on_any_message))


@app.on_event("startup")
async def on_startup():
    await telegram_app.initialize()
    await telegram_app.start()
    await telegram_app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
    asyncio.create_task(backup_worker())


@app.on_event("shutdown")
async def on_shutdown():
    await telegram_app.updater.stop()
    await telegram_app.stop()
    await telegram_app.shutdown()


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
