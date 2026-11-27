"""Request event persistence and bounded history queries."""
from sqlalchemy import func
from database import db
from models import Hit, WorkspaceHit
from .base import _commit


def add_workspace_hit(workspace_id, event):
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    payload = {
        "workspace_id": workspace_id,
        "app": event["app"],
        "machine": event["machine"],
        "method": event["method"],
        "path": event["path"],
        "status": event["status"],
        "duration_ms": event["duration_ms"],
        "at": event["at"],
    }
    if model is Hit:
        payload["user_id"] = None
    db.session.add(model(**payload))
    _commit()
    query = model.query.filter_by(workspace_id=workspace_id).order_by(
        model.at.desc(), model.id.desc()
    )
    excess = query.offset(5000).all()
    for row in excess:
        db.session.delete(row)
    if excess:
        _commit()


def get_workspace_hits(workspace_id, since, apps=None):
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    counts_query = db.session.query(model.app, func.count(model.id)).filter(
        model.workspace_id == workspace_id, model.at >= since
    )
    recent_query = model.query.filter_by(workspace_id=workspace_id)
    if apps is not None:
        if not apps:
            return {}, []
        counts_query = counts_query.filter(model.app.in_(apps))
        recent_query = recent_query.filter(model.app.in_(apps))
    rows = counts_query.group_by(model.app).all()
    recent = recent_query.order_by(model.at.desc(), model.id.desc()).limit(50).all()
    hits = [
        {
            "app": r.app,
            "machine": r.machine,
            "method": r.method,
            "path": r.path,
            "status": r.status,
            "duration_ms": r.duration_ms,
            "at": r.at,
        }
        for r in recent
    ]
    return ({app: count for app, count in rows}, hits)


def add_hit(user_id, event):
    db.session.add(
        Hit(
            user_id=user_id,
            app=event["app"],
            machine=event["machine"],
            method=event["method"],
            path=event["path"],
            status=event["status"],
            duration_ms=event["duration_ms"],
            at=event["at"],
        )
    )
    _commit()


def get_hits(user_id, since):
    rows = (
        db.session.query(Hit.app, func.count(Hit.id))
        .filter(Hit.user_id == user_id, Hit.at >= since)
        .group_by(Hit.app)
        .all()
    )
    recent = (
        Hit.query.filter_by(user_id=user_id)
        .order_by(Hit.at.desc(), Hit.id.desc())
        .limit(50)
        .all()
    )
    return (
        {app: count for app, count in rows},
        [
            {
                "app": r.app,
                "machine": r.machine,
                "method": r.method,
                "path": r.path,
                "status": r.status,
                "duration_ms": r.duration_ms,
                "at": r.at,
            }
            for r in recent
        ],
    )


def hit_aggregates(workspace_id, app_name, since):
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    query = model.query.filter(model.workspace_id == workspace_id, model.app == app_name, model.at >= since)
    rows = query.order_by(model.at.asc()).all()
    statuses = {}
    durations = []
    for row in rows:
        code = str(row.status)
        statuses[code] = statuses.get(code, 0) + 1
        durations.append(int(row.duration_ms or 0))
    durations.sort()
    p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))] if durations else 0
    return {"count": len(rows), "by_status": statuses, "p95_duration_ms": p95}
