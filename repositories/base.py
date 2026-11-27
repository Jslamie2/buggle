"""Shared transaction helpers and encrypted credential codec."""
from cryptography.fernet import Fernet
from config import ENCRYPTION_KEY
from database import db

_fernet = Fernet(ENCRYPTION_KEY.encode("ascii"))


def _commit():
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
