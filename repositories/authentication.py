"""Authentication and account persistence operations."""
import hashlib
import time
import uuid
from sqlalchemy import func
from database import db
from models import AuthAttempt, AuthLoginFailure, AuthToken, User, UserSession
from .base import _commit
from .core import _ensure_personal_workspace


def create_auth_token(user_id, kind, raw_token, expires_at):
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    AuthToken.query.filter_by(user_id=user_id, kind=kind).delete(
        synchronize_session=False
    )
    db.session.add(
        AuthToken(
            id=str(uuid.uuid4()),
            user_id=user_id,
            kind=kind,
            token_hash=token_hash,
            expires_at=expires_at,
            created_at=time.time(),
        )
    )
    _commit()


def consume_auth_token(raw_token, kind):
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    token = (
        AuthToken.query.filter_by(token_hash=token_hash, kind=kind)
        .filter(AuthToken.expires_at > time.time())
        .first()
    )
    if not token:
        return None
    user_id = token.user_id
    db.session.delete(token)
    _commit()
    return user_id


def verify_email_token(raw_token):
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    token = (
        AuthToken.query.filter_by(token_hash=token_hash, kind="verify")
        .filter(AuthToken.expires_at > time.time())
        .first()
    )
    if not token:
        return None
    user_id = token.user_id
    user = db.session.get(User, user_id)
    user.email_verified = True
    AuthToken.query.filter_by(user_id=user_id, kind="verify").delete(
        synchronize_session=False
    )
    _commit()
    return user_id


def reset_password_token(raw_token, password_hash):
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    token = (
        AuthToken.query.filter_by(token_hash=token_hash, kind="reset")
        .filter(AuthToken.expires_at > time.time())
        .first()
    )
    if not token:
        return None
    user_id = token.user_id
    user = db.session.get(User, user_id)
    user.password_hash = password_hash
    user.session_version += 1
    AuthToken.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    _commit()
    return user_id


def mark_email_verified(user_id):
    user = db.session.get(User, user_id)
    if user:
        user.email_verified = True
        _commit()


def increment_session_version(user_id):
    user = db.session.get(User, user_id)
    if user:
        user.session_version += 1
        _commit()


def create_user(email, password_hash):
    user = User(
        id=str(uuid.uuid4()),
        email=email,
        password_hash=password_hash,
        created_at=time.time(),
        email_verified=False,
        session_version=0,
    )
    db.session.add(user)
    _commit()
    _ensure_personal_workspace(user.id, email)
    return db.session.get(User, user.id)


def get_user(user_id):
    return db.session.get(User, user_id)


def get_user_by_email(email):
    normalized_email = email.strip().lower()
    return User.query.filter(func.lower(User.email) == normalized_email).first()


def allow_auth_attempt(ip_hash, action, limit, window_seconds):
    cutoff = time.time() - window_seconds
    count = (
        AuthAttempt.query.filter_by(ip_hash=ip_hash, action=action)
        .filter(AuthAttempt.at >= cutoff)
        .count()
    )
    if count >= limit:
        return False
    db.session.add(AuthAttempt(ip_hash=ip_hash, action=action, at=time.time()))
    AuthAttempt.query.filter(AuthAttempt.at < time.time() - 86400).delete(
        synchronize_session=False
    )
    _commit()
    return True


def login_locked(email):
    return (
        AuthLoginFailure.query.filter_by(email=email)
        .filter(AuthLoginFailure.at >= time.time() - 900)
        .count()
        >= 5
    )


def record_login_failure(email):
    db.session.add(AuthLoginFailure(email=email, at=time.time()))
    AuthLoginFailure.query.filter(AuthLoginFailure.at < time.time() - 86400).delete(
        synchronize_session=False
    )
    _commit()


def clear_login_failures(email):
    AuthLoginFailure.query.filter_by(email=email).delete(synchronize_session=False)
    _commit()


def create_login_session(user_id, raw_session_id, expires_at):
    db.session.add(
        UserSession(
            id=hashlib.sha256(raw_session_id.encode()).hexdigest(),
            user_id=user_id,
            created_at=time.time(),
            expires_at=expires_at,
        )
    )
    _commit()


def valid_login_session(user_id, raw_session_id):
    if not raw_session_id:
        return False
    session_id = hashlib.sha256(raw_session_id.encode()).hexdigest()
    return (
        UserSession.query.filter_by(id=session_id, user_id=user_id, revoked_at=None)
        .filter(UserSession.expires_at > time.time())
        .first()
        is not None
    )


def revoke_login_session(user_id, raw_session_id):
    if not raw_session_id:
        return
    session_id = hashlib.sha256(raw_session_id.encode()).hexdigest()
    row = UserSession.query.filter_by(id=session_id, user_id=user_id).first()
    if row:
        row.revoked_at = time.time()
        _commit()
