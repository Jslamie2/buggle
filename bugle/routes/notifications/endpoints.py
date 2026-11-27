import hashlib
import time
import requests
from flask import Blueprint, g, jsonify, request

from config import TELEGRAM_API
from bugle.integrations.redis_rest import RedisUnavailable, redis


from repositories import notifications as notification_repo

bp = Blueprint("notifications", __name__)


@bp.route("/api/connectors/telegram", methods=["GET", "POST", "DELETE"])
def telegram_connector():
    if request.method in {"POST", "DELETE"} and g.workspace_role not in {
        "owner",
        "admin",
    }:
        return jsonify({"error": "workspace admin permission required"}), 403
    if request.method == "GET":
        conn = notification_repo.get_telegram_connection(g.workspace_id)
        return jsonify(
            {
                "connected": bool(conn),
                "chatId": conn["chat_id"] if conn else None,
                "botUsername": conn["bot_username"] if conn else None,
                "connectedAt": conn["connected_at"] if conn else None,
            }
        )
    if request.method == "DELETE":
        notification_repo.delete_telegram_connection(g.workspace_id)
        return jsonify({"connected": False})
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400
    token, chat_id = (
        str(body.get("botToken", "")).strip(),
        str(body.get("chatId", "")).strip(),
    )
    if not token or len(token) > 512 or not chat_id or len(chat_id) > 128:
        return jsonify({"error": "botToken and chatId are required"}), 400
    try:
        response = requests.get(f"{TELEGRAM_API}/bot{token}/getMe", timeout=10)
        result = response.json()
    except (requests.RequestException, ValueError):
        return jsonify({"error": "could not validate Telegram bot"}), 502
    if response.status_code != 200 or not result.get("ok"):
        return jsonify({"error": "Telegram rejected this bot token"}), 400
    username = str(result.get("result", {}).get("username", ""))[:128]
    notification_repo.save_telegram_connection(g.workspace_id, token, chat_id, username)
    return jsonify({"connected": True, "chatId": chat_id, "botUsername": username}), 201


@bp.post("/api/notify")
def notify():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400
    kind = str(body.get("kind", ""))
    if kind not in {"crash", "restart", "traffic"}:
        return jsonify({"error": "kind must be crash, restart, or traffic"}), 400
    title, message = (
        str(body.get("title", "")).strip()[:200],
        str(body.get("body", "")).strip()[:3500],
    )
    if not title or not message:
        return jsonify({"error": "title and body are required"}), 400
    connection = notification_repo.get_telegram_connection(g.workspace_id)
    if not connection:
        return jsonify({"error": "Telegram is not connected for this workspace"}), 409
    fingerprint = hashlib.sha256(f"{kind}\n{title}\n{message}".encode()).hexdigest()
    dedupe_window = 86400
    redis_key = f"bugle:telegram-dedup:{g.workspace_id}:{fingerprint}"
    try:
        if redis.get(redis_key):
            return jsonify({"sent": True, "deduplicated": True})
    except RedisUnavailable:
        pass
    previous = notification_repo.notification_already_sent(
        g.workspace_id, fingerprint, time.time() - dedupe_window
    )
    if previous:
        return jsonify({"sent": True, "deduplicated": True, "messageId": previous})
    token = connection["token"]
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    payload = {"chat_id": connection["chat_id"], "text": f"{title}\n\n{message}"}
    result = None
    for attempt in range(2):
        try:
            response = requests.post(url, json=payload, timeout=15)
            result = response.json()
            if response.status_code == 200 and result.get("ok"):
                break
        except (requests.RequestException, ValueError):
            result = None
        if attempt == 0:
            time.sleep(0.25)
    if not result or not result.get("ok"):
        return jsonify({"error": "Telegram could not deliver the notification"}), 502
    message_id = str(result.get("result", {}).get("message_id", ""))
    notification_repo.record_notification(g.workspace_id, fingerprint, kind, message_id)
    try:
        redis.set(redis_key, {"messageId": message_id}, ttl=86400)
    except RedisUnavailable:
        pass
    return jsonify({"sent": True, "messageId": message_id})
