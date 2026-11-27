"""Telegram connection and notification deduplication persistence."""
import time
from database import db
from models import SentNotification, TelegramConnection
from .base import _commit, _fernet


def get_telegram_connection(workspace_id):
    row = db.session.get(TelegramConnection, workspace_id)
    if not row:
        return None
    return {
        "token": _fernet.decrypt(row.encrypted_token).decode(),
        "chat_id": row.chat_id,
        "bot_username": row.bot_username,
        "connected_at": row.connected_at,
    }


def save_telegram_connection(workspace_id, token, chat_id, bot_username):
    row = db.session.get(TelegramConnection, workspace_id)
    if row is None:
        row = TelegramConnection(workspace_id=workspace_id)
        db.session.add(row)
    row.encrypted_token = _fernet.encrypt(token.encode())
    row.chat_id = chat_id
    row.bot_username = bot_username
    row.connected_at = time.time()
    _commit()


def delete_telegram_connection(workspace_id):
    TelegramConnection.query.filter_by(workspace_id=workspace_id).delete(
        synchronize_session=False
    )
    _commit()


def notification_already_sent(workspace_id, fingerprint, since):
    row = (
        SentNotification.query.filter_by(
            workspace_id=workspace_id, fingerprint=fingerprint
        )
        .filter(SentNotification.sent_at >= since)
        .first()
    )
    return row.message_id if row else None


def record_notification(workspace_id, fingerprint, kind, message_id):
    row = SentNotification.query.filter_by(
        workspace_id=workspace_id, fingerprint=fingerprint
    ).first()
    if row is None:
        row = SentNotification(workspace_id=workspace_id, fingerprint=fingerprint)
        db.session.add(row)
    row.kind = kind
    row.message_id = str(message_id) if message_id is not None else None
    row.sent_at = time.time()
    _commit()
