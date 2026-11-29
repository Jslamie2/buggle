"""Link a Telegram chat to the active Fly organization workspace."""

import secrets
import hmac
import time

from flask import Blueprint, current_app, g, jsonify, request

from bugle.integrations.redis_rest import RedisUnavailable, redis
from bugle.integrations.telegram import TelegramBlocked, TelegramUnavailable, send_message
from bugle.schemas import (
    TELEGRAM_WEBHOOK_SCHEMA,
    TelegramLinkCodeResponseSchema,
    TelegramLinkStatusResponseSchema,
    load_json_body,
)
from config import TELEGRAM_BOT_USERNAME, TELEGRAM_WEBHOOK_SECRET
from database import db
from models import TelegramConnection, WorkspaceFlyOrganization

bp = Blueprint("telegram", __name__)
_LINK_CODE_TTL_SECONDS = 600
_LINK_CODE_PREFIX = "bugle:telegram:link:"


def _link_status(workspace_id, org):
    link = TelegramConnection.query.filter_by(
        workspace_id=workspace_id, org=org
    ).first()
    return link


@bp.post("/api/telegram/link")
def create_link_code():
    if not redis.available:
        return jsonify({"error": "Telegram linking is unavailable without Redis"}), 503
    if not TELEGRAM_BOT_USERNAME:
        return jsonify({"error": "Telegram bot username is not configured"}), 503

    for _attempt in range(3):
        code = secrets.token_urlsafe(9)
        key = _LINK_CODE_PREFIX + code
        value = {"workspace_id": g.workspace_id, "org": g.fly_org}
        try:
            if redis.set(key, value, ttl=_LINK_CODE_TTL_SECONDS, only_if_absent=True) == "OK":
                current_app.logger.info(
                    "Telegram link code created workspace=%s org=%s",
                    g.workspace_id,
                    g.fly_org,
                )
                return jsonify(TelegramLinkCodeResponseSchema().dump({
                    "code": code,
                    "deep_link": f"https://t.me/{TELEGRAM_BOT_USERNAME}?start={code}",
                    "expires_in": _LINK_CODE_TTL_SECONDS,
                }))
        except RedisUnavailable:
            current_app.logger.warning("Telegram link code storage is unavailable")
            return jsonify({"error": "Telegram linking is temporarily unavailable"}), 503
    return jsonify({"error": "could not create a unique Telegram link code"}), 503


@bp.get("/api/telegram/link")
def get_link_status():
    link = _link_status(g.workspace_id, g.fly_org)
    return jsonify(TelegramLinkStatusResponseSchema().dump({
        "connected": bool(link), "org": g.fly_org
    }))


@bp.delete("/api/telegram/link")
def disconnect_telegram():
    link = _link_status(g.workspace_id, g.fly_org)
    if link:
        db.session.delete(link)
        db.session.commit()
    return jsonify(TelegramLinkStatusResponseSchema().dump({
        "connected": False, "org": g.fly_org
    }))


@bp.post("/api/telegram/webhook")
def telegram_webhook():
    if not TELEGRAM_WEBHOOK_SECRET:
        return jsonify({"error": "Telegram webhook is not configured"}), 503
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(supplied, TELEGRAM_WEBHOOK_SECRET):
        return jsonify({"error": "unauthorized webhook"}), 401

    update, error = load_json_body(TELEGRAM_WEBHOOK_SCHEMA)
    if error:
        return jsonify({"ok": True})
    message = update.get("message")
    if not isinstance(message, dict):
        return jsonify({"ok": True})
    chat = message.get("chat")
    text = message.get("text", "")
    if not isinstance(chat, dict) or not isinstance(text, str):
        return jsonify({"ok": True})
    chat_id = chat.get("id")
    if not isinstance(chat_id, (int, str)) or not str(chat_id).strip():
        return jsonify({"ok": True})
    parts = text.strip().split()
    if len(parts) != 2 or parts[0].split("@", 1)[0] != "/start":
        return jsonify({"ok": True})

    try:
        link_target = redis.get_and_delete(_LINK_CODE_PREFIX + parts[1])
    except RedisUnavailable:
        return jsonify({"error": "link code service unavailable"}), 503
    if not isinstance(link_target, dict):
        try:
            send_message(chat.get("id"), "That Buggle link has expired. Please request a new link from the dashboard.")
        except TelegramUnavailable:
            pass
        return jsonify({"ok": True})

    workspace_id = link_target.get("workspace_id")
    org = link_target.get("org")
    mapping = WorkspaceFlyOrganization.query.filter_by(
        workspace_id=workspace_id, org=org
    ).first()
    if mapping is None:
        return jsonify({"error": "organization workspace no longer exists"}), 409

    connection = _link_status(workspace_id, org)
    if connection is None:
        connection = TelegramConnection(workspace_id=workspace_id, org=org)
        db.session.add(connection)
    connection.chat_id = str(chat_id)
    sender = message.get("from")
    sender = sender if isinstance(sender, dict) else {}
    connection.username = str(sender.get("username", ""))[:128] or None
    connection.linked_at = time.time()
    db.session.commit()
    current_app.logger.info("Telegram chat linked workspace=%s org=%s", workspace_id, org)

    try:
        send_message(connection.chat_id, "Your Telegram is connected to Buggle. You’ll receive updates for this Fly organization here.")
    except TelegramBlocked:
        db.session.delete(connection)
        db.session.commit()
    except TelegramUnavailable:
        current_app.logger.warning("Telegram link saved but confirmation delivery failed")
    return jsonify({"ok": True})
