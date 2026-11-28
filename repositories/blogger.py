"""Persistence for private agent_blogger decisions and draft responses."""
import time
import uuid

from database import db
from models import BloggerDraft
from .base import _commit


def save_result(workspace_id, org, app_name, result):
    row = BloggerDraft(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        org=org,
        app_name=app_name,
        result=result,
        created_at=time.time(),
    )
    db.session.add(row)
    _commit()
    return {
        "id": row.id,
        "app": row.app_name,
        "createdAt": row.created_at,
        "result": row.result,
    }


def list_results(workspace_id, org, app_name, limit=50):
    rows = (
        BloggerDraft.query.filter_by(
            workspace_id=workspace_id, org=org, app_name=app_name
        )
        .order_by(BloggerDraft.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": row.id,
            "app": row.app_name,
            "createdAt": row.created_at,
            "result": row.result,
        }
        for row in rows
    ]
