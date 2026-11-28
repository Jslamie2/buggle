"""Request event persistence and bounded history queries."""
from sqlalchemy import String, and_, case, cast, func, or_
from database import db
from models import Hit, WorkspaceHit
from .base import _commit


def add_workspace_hit(workspace_id, event):
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    existing = model.query.filter_by(
        workspace_id=workspace_id,
        org=event.get("org"),
        app=event["app"],
        request_id=event["request_id"],
    ).first()
    if existing:
        return False
    payload = {
        "workspace_id": workspace_id,
        "org": event.get("org"),
        "app": event["app"],
        "machine": event["machine"],
        "method": event["method"],
        "path": event["path"],
        "endpoint": event["endpoint"],
        "request_id": event["request_id"],
        "user_fingerprint": event.get("user_fingerprint"),
        "fingerprint_scope": event["fingerprint_scope"],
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
    return True


def get_workspace_hits(workspace_id, since, apps=None, org=None):
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    request_key = case(
        (and_(model.request_id.isnot(None), model.request_id != ""), model.request_id),
        else_=cast(model.id, String),
    )
    counts_query = db.session.query(
        model.app, func.count(func.distinct(request_key))
    ).filter(
        model.workspace_id == workspace_id, model.at >= since
    )
    recent_query = model.query.filter_by(workspace_id=workspace_id)
    if org is not None:
        counts_query = counts_query.filter(model.org == org)
        recent_query = recent_query.filter(model.org == org)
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
            "endpoint": r.endpoint,
            "request_id": r.request_id,
            "user_fingerprint": r.user_fingerprint,
            "fingerprint_scope": r.fingerprint_scope,
            "status": r.status,
            "duration_ms": r.duration_ms,
            "at": r.at,
        }
        for r in recent
    ]
    return ({app: count for app, count in rows}, hits)


def get_workspace_request_rates(workspace_id, since, apps=None, org=None):
    """Return organic fingerprint counts, internal browser calls, and total hits."""
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    if apps is not None and not apps:
        return {"apps": {}, "machines": {}}

    # Classify safe-method calls to known internal dashboard read APIs as
    # browser traffic. Mutating/click-triggered requests remain organic, even
    # when they share a path prefix with polling endpoints. Unknown paths are
    # organic by default.
    internal_routes = (
        "/api/apps",
        "/api/hits",
        "/api/health",
        "/api/summary",
        "/api/summary/<path_app>",
        "/api/summary/history",
        "/api/logs/<app_name>",
        "/api/chat/<job_id>",
        "/api/blogger/drafts",
    )
    browser_poll = or_(
        model.path.in_(internal_routes),
        model.path.like("/api/logs/%"),
        model.path.like("/api/summary/%"),
        model.path.like("/api/chat/%"),
        model.endpoint.in_(internal_routes),
    )
    browser_poll = browser_poll & model.method.in_(("GET", "HEAD"))
    request_key = case(
        (and_(model.request_id.isnot(None), model.request_id != ""), model.request_id),
        else_=cast(model.id, String),
    )
    fingerprint_key = case(
        (
            and_(model.user_fingerprint.isnot(None), model.user_fingerprint != ""),
            model.user_fingerprint,
        ),
        else_=cast(model.id, String),
    )

    def counts_for(group_columns):
        query = db.session.query(
            *group_columns,
            func.count(func.distinct(case((~browser_poll, fingerprint_key), else_=None))),
            func.count(func.distinct(case((browser_poll, request_key), else_=None))),
            func.count(func.distinct(request_key)),
        ).filter(model.workspace_id == workspace_id, model.at >= since)
        if org is not None:
            query = query.filter(model.org == org)
        if apps is not None:
            query = query.filter(model.app.in_(apps))
        return query.group_by(*group_columns).all()

    app_rates = {
        app: {"user": int(user), "browser": int(browser), "total": int(total)}
        for app, user, browser, total in counts_for([model.app])
    }
    machine_rates = {}
    for app, machine, user, browser, total in counts_for([model.app, model.machine]):
        machine_rates.setdefault(app, {})[machine] = {
            "user": int(user),
            "browser": int(browser),
            "total": int(total),
        }
    return {"apps": app_rates, "machines": machine_rates}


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
                "endpoint": r.endpoint,
                "request_id": r.request_id,
                "user_fingerprint": r.user_fingerprint,
                "fingerprint_scope": r.fingerprint_scope,
                "status": r.status,
                "duration_ms": r.duration_ms,
                "at": r.at,
            }
            for r in recent
        ],
    )


def hit_aggregates(workspace_id, app_name, since, org=None):
    model = Hit if db.engine.dialect.name == "postgresql" else WorkspaceHit
    query = model.query.filter(model.workspace_id == workspace_id, model.app == app_name, model.at >= since)
    if org is not None:
        query = query.filter(model.org == org)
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
