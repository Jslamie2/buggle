"""Link a Telegram chat to the active Fly organization workspace."""

import secrets
import hmac
import time
import uuid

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
_CHAT_STATE_PREFIX = "bugle:telegram:chat-state:"
_CHAT_STATE_TTL_SECONDS = 1800


def _reply(chat_id, text):
    try:
        send_message(chat_id, text)
    except TelegramBlocked:
        current_app.logger.info("Telegram chat blocked Buggle chat_id=%s", chat_id)
    except TelegramUnavailable:
        current_app.logger.warning("Telegram reply could not be delivered chat_id=%s", chat_id)


def _handle_chat_message(update_id, chat_id, text):
    """Select a Sprite agent or forward the linked chat's message to its queue."""
    connections = TelegramConnection.query.filter_by(chat_id=str(chat_id)).all()
    if not connections:
        _reply(
            chat_id,
            "Connect Telegram from the Buggle dashboard first, then return here and press Start.",
        )
        return jsonify({"ok": True})

    message = text.strip()
    if not message:
        return jsonify({"ok": True})
    command = message.split(maxsplit=1)[0].split("@", 1)[0].lower()
    state_key = f"{_CHAT_STATE_PREFIX}{chat_id}"
    try:
        state = redis.get(state_key)
    except RedisUnavailable:
        current_app.logger.warning("Telegram chat state lookup unavailable")
        return jsonify({"error": "chat is temporarily unavailable; please try again"}), 503

    if command == "/org" or len(connections) > 1:
        parts = message.split(maxsplit=1)
        requested_org = parts[1].strip().lower() if command == "/org" and len(parts) == 2 else ""
        if command != "/org":
            # The bot may ask the user to reply with an organization name
            # instead of typing the explicit /org command.
            requested_org = next(
                (item.org.lower() for item in connections if item.org.lower() == message.lower()),
                "",
            )
        if command == "/org" and not requested_org:
            orgs = ", ".join(sorted({item.org for item in connections}))
            _reply(chat_id, f"Choose an organization with /org <slug>. Linked organizations: {orgs}")
            return jsonify({"ok": True})
        selected_connection = next(
            (item for item in connections if item.org.lower() == requested_org),
            None,
        )
        if requested_org and selected_connection is None:
            orgs = ", ".join(sorted({item.org for item in connections}))
            _reply(chat_id, f"That organization is not linked to this chat. Linked organizations: {orgs}")
            return jsonify({"ok": True})
        if selected_connection is not None:
            selected_agent = state.get("agent") if isinstance(state, dict) else None
            try:
                redis.set(
                    state_key,
                    {
                        "workspace_id": selected_connection.workspace_id,
                        "org": selected_connection.org,
                        "agent": selected_agent if selected_agent in {"diagnoser", "blogger"} else None,
                    },
                    ttl=_CHAT_STATE_TTL_SECONDS,
                )
            except RedisUnavailable:
                current_app.logger.warning("Telegram organization selection could not be stored")
                return jsonify({"error": "chat is temporarily unavailable; please try again"}), 503
            _reply(chat_id, f"Using organization {selected_connection.org}. Choose /diagnoser or /blogger to chat.")
            return jsonify({"ok": True})

    if len(connections) == 1:
        connection = connections[0]
    else:
        connection = next(
            (
                item
                for item in connections
                if isinstance(state, dict)
                and state.get("workspace_id") == item.workspace_id
                and state.get("org") == item.org
            ),
            None,
        )
        if connection is None:
            orgs = ", ".join(sorted({item.org for item in connections}))
            _reply(chat_id, f"This chat has multiple organizations linked. Choose one first with /org <slug>: {orgs}")
            return jsonify({"ok": True})

    if command in {"/diagnoser", "/blogger"}:
        agent = command[1:]
        try:
            redis.set(
                state_key,
                {"workspace_id": connection.workspace_id, "org": connection.org, "agent": agent},
                ttl=_CHAT_STATE_TTL_SECONDS,
            )
        except RedisUnavailable:
            current_app.logger.warning("Telegram chat state storage unavailable")
            return jsonify({"error": "chat is temporarily unavailable; please try again"}), 503
        _reply(
            chat_id,
            f"You’re chatting with the {agent.title()}. Send your question now. Include the app name so I can pass the right context. Use /diagnoser or /blogger to switch, or /cancel to stop.",
        )
        return jsonify({"ok": True})

    if command == "/cancel":
        try:
            redis.delete(state_key)
        except RedisUnavailable:
            current_app.logger.warning("Telegram chat state could not be cleared")
            return jsonify({"error": "chat is temporarily unavailable; please try again"}), 503
        _reply(chat_id, "Chat ended. Send /diagnoser or /blogger whenever you want to start again.")
        return jsonify({"ok": True})

    if command == "/help":
        _reply(chat_id, "Choose an organization with /org <slug> if needed. Choose /diagnoser or /blogger, then send a message. Send /cancel to end the chat.")
        return jsonify({"ok": True})

    if (
        not isinstance(state, dict)
        or state.get("workspace_id") != connection.workspace_id
        or state.get("org") != connection.org
        or state.get("agent") not in {"diagnoser", "blogger"}
    ):
        _reply(chat_id, "Start a chat by sending /diagnoser or /blogger.")
        return jsonify({"ok": True})

    text = message[:4096]
    dedupe_id = update_id
    if dedupe_id is None:
        telegram_message_id = request.get_json(silent=True) or {}
        telegram_message_id = telegram_message_id.get("message", {}).get("message_id")
        dedupe_id = f"{chat_id}:{telegram_message_id or uuid.uuid4().hex}"
    job = {
        "type": "telegram_message",
        "workspace_id": connection.workspace_id,
        "org": connection.org,
        "agent": state["agent"],
        "chat_id": str(chat_id),
        "text": text,
        "received_at": time.time(),
    }
    try:
        queued = redis.enqueue_telegram_message(dedupe_id, job)
    except RedisUnavailable:
        current_app.logger.warning(
            "Telegram message could not be queued workspace=%s org=%s agent=%s",
            connection.workspace_id,
            connection.org,
            state["agent"],
        )
        return jsonify({"error": "message could not be queued; please try again"}), 503
    if queued:
        current_app.logger.info(
            "Telegram message queued workspace=%s org=%s agent=%s",
            connection.workspace_id,
            connection.org,
            state["agent"],
        )
        _reply(chat_id, "Got it. I’m working on that now.")
    return jsonify({"ok": True})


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
    # Telegram only sends ASCII secret tokens. Strip accidental quote marks
    # copied into Fly secrets, then compare bytes so malformed Unicode config
    # cannot turn webhook requests into 500 responses.
    expected = TELEGRAM_WEBHOOK_SECRET.strip().strip("\"'“”‘’")
    try:
        supplied_bytes = supplied.encode("ascii")
        expected_bytes = expected.encode("ascii")
    except UnicodeEncodeError:
        current_app.logger.error("Telegram webhook secret must contain ASCII characters")
        return jsonify({"error": "Telegram webhook is not configured correctly"}), 503
    if not expected_bytes or not hmac.compare_digest(supplied_bytes, expected_bytes):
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
    update_id = update.get("update_id")
    parts = text.strip().split(maxsplit=1)
    command = parts[0].split("@", 1)[0].lower() if parts else ""
    if command != "/start":
        return _handle_chat_message(update_id, chat_id, text)

    if len(parts) == 1:
        linked = TelegramConnection.query.filter_by(chat_id=str(chat_id)).all()
        if linked:
            orgs = sorted({connection.org for connection in linked})
            org_prompt = f" First choose an organization with /org <slug>: {', '.join(orgs)}." if len(orgs) > 1 else ""
            _reply(chat_id, f"Welcome back! Choose /diagnoser or /blogger to start a chat, or /help for commands.{org_prompt}")
        else:
            _reply(chat_id, "To connect, create a Telegram link in the Buggle dashboard, open it here, and press Start.")
        return jsonify({"ok": True})

    code = parts[1].strip()
    if not code or len(code.split()) != 1:
        return jsonify({"ok": True})

    try:
        link_target = redis.get_and_delete(_LINK_CODE_PREFIX + code)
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
        send_message(
            connection.chat_id,
            "Your Telegram is connected to Buggle for this Fly organization. To chat, send /diagnoser or /blogger, then send your message. Use /cancel to stop.",
        )
    except TelegramBlocked:
        db.session.delete(connection)
        db.session.commit()
    except TelegramUnavailable:
        current_app.logger.warning("Telegram link saved but confirmation delivery failed")
    return jsonify({"ok": True})
