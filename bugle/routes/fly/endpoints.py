"""Fly organization connection and read/control endpoints."""
import re
from urllib.parse import quote
import requests
from flask import Blueprint, current_app, g, jsonify, request
from config import PROM_METRIC
from bugle.services import (
    MACHINES_API,
    FLY_API,
    _app_cache,
    _machine_cache,
    _cache_lock,
    _apps_executor,
    app_belongs_to_user,
    clear_token_invalid,
    token_invalid,
    connected_org,
    error_json,
    fly_app_names,
    fly_get,
    fly_headers,
    fly_post,
    get_machines,
    requested_org,
)


from repositories import fly_connections as fly_repo
from repositories import observability
from models import App

bp = Blueprint("fly", __name__)
_slug_re = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")


def _organizations_for_token(token):
    """Return the organizations Fly exposes to this token, without persisting it."""
    try:
        response = requests.post(
            f"{FLY_API}/graphql",
            json={"query": "query { organizations { nodes { rawSlug name } } }"},
            headers={**fly_headers(token), "Content-Type": "application/json"},
            timeout=15,
        )
        payload = response.json()
    except requests.RequestException:
        return None, (jsonify({"error": "could not reach Fly organization API"}), 502)
    except ValueError:
        return None, (jsonify({"error": "Fly returned a non-JSON organization response"}), 502)

    if response.status_code in {401, 403}:
        return None, (jsonify({"error": "Fly rejected this token or it cannot list organizations"}), response.status_code)
    if response.status_code != 200:
        return None, (jsonify({"error": "Fly organization lookup failed"}), 502)
    data = payload.get("data") if isinstance(payload, dict) else None
    org_data = data.get("organizations") if isinstance(data, dict) else None
    nodes = org_data.get("nodes", []) if isinstance(org_data, dict) else []
    if not isinstance(nodes, list):
        return None, (jsonify({"error": "Fly returned an unexpected organizations response"}), 502)
    if isinstance(payload, dict) and payload.get("errors") and not nodes:
        return None, (jsonify({"error": "Fly could not list organizations for this token"}), 403)
    organizations = [
        {"slug": str(item.get("rawSlug", "")), "name": str(item.get("name", ""))}
        for item in nodes
        if isinstance(item, dict) and item.get("rawSlug")
    ]
    organizations.sort(key=lambda item: (item["name"].lower(), item["slug"].lower()))
    return organizations, None


@bp.get("/api/fly/connection")
def get_connection():
    org = connected_org(g.workspace_id)
    return jsonify({
        "connected": bool(org),
        "org": org,
        "needs_reconnect": bool(org and token_invalid(g.workspace_id, org)),
    })


@bp.get("/api/fly/organizations")
def saved_fly_organizations():
    if not g.workspace_id:
        return jsonify({"organizations": [], "active_org": None})
    organizations = fly_repo.list_workspace_organizations(g.workspace_id)
    for item in organizations:
        item["needs_reconnect"] = token_invalid(g.workspace_id, item["org"])
    return jsonify({
        "organizations": organizations,
        "active_org": next((item["org"] for item in organizations if item["active"]), None),
    })


@bp.post("/api/fly/organizations")
def list_fly_organizations():
    """List organizations visible to a supplied Fly token without saving it."""
    if g.workspace_role not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "body must be JSON"}), 400
    token = str(body.get("token", "")).strip()
    if not token or len(token) > 8192:
        return jsonify({"error": "Fly API token is required"}), 400
    organizations, error = _organizations_for_token(token)
    if error:
        return error
    return jsonify({"organizations": organizations})


@bp.post("/api/fly/connection")
def connect_fly():
    if g.workspace_role not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    body = request.get_json(silent=True) or {}
    org = str(body.get("org", "")).strip()
    token = str(body.get("token", "")).strip()
    if not token or len(token) > 8192:
        return jsonify({"error": "Fly API token is required"}), 400

    # Org-scoped Fly tokens commonly map to one organization. Resolve its slug
    # from Fly when the caller omits `org`, so the UI does not need a slug field.
    if not org:
        organizations, error = _organizations_for_token(token)
        if error:
            return error
        if len(organizations) == 0:
            return jsonify({"error": "Fly returned no organizations for this token"}), 403
        if len(organizations) > 1:
            return jsonify({
                "error": "token can access multiple organizations; select one",
                "organizations": organizations,
            }), 409
        org = organizations[0]["slug"]
    if not _slug_re.fullmatch(org):
        return jsonify({"error": "Fly returned an invalid organization slug"}), 502
    try:
        response = requests.get(
            f"{MACHINES_API}/v1/apps",
            params={"org_slug": org},
            headers=fly_headers(token),
            timeout=15,
        )
        data = response.json()
    except requests.RequestException as exc:
        return jsonify({"error": f"could not reach Fly API: {exc}"}), 502
    except ValueError:
        return jsonify({"error": "Fly API returned a non-JSON response"}), 502
    if response.status_code != 200:
        return (
            jsonify(
                {"error": "Fly rejected the token or organization", "details": data}
            ),
            response.status_code,
        )
    if not isinstance(data, dict) or not isinstance(data.get("apps", []), list):
        return jsonify({"error": "Fly returned an unexpected apps response"}), 502
    fly_repo.save_workspace_connection(g.workspace_id, org, token)
    clear_token_invalid(g.workspace_id, org)
    with _cache_lock:
        for key in [key for key in _app_cache if key[0] == g.workspace_id]:
            _app_cache.pop(key, None)
        for key in [key for key in _machine_cache if key[0] == g.workspace_id]:
            _machine_cache.pop(key, None)
    return jsonify({"org": org})


@bp.put("/api/fly/connection")
def select_fly_organization():
    if not g.workspace_role:
        return jsonify({"error": "workspace membership required"}), 403
    org = str((request.get_json(silent=True) or {}).get("org", "")).strip()
    if not _slug_re.fullmatch(org):
        return jsonify({"error": "valid Fly organization slug is required"}), 400
    if not fly_repo.set_active_workspace_org(g.workspace_id, org):
        return jsonify({"error": "organization is not connected to this workspace"}), 404
    with _cache_lock:
        for key in [key for key in _app_cache if key[0] == g.workspace_id]:
            _app_cache.pop(key, None)
        for key in [key for key in _machine_cache if key[0] == g.workspace_id]:
            _machine_cache.pop(key, None)
    return jsonify({"connected": True, "org": org})


@bp.delete("/api/fly/organizations/<org>")
def delete_fly_organization(org):
    if g.workspace_role not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    if not fly_repo.delete_workspace_organization(g.workspace_id, org):
        return jsonify({"error": "organization is not connected to this workspace"}), 404
    with _cache_lock:
        for key in [key for key in _app_cache if key[0] == g.workspace_id]:
            _app_cache.pop(key, None)
        for key in [key for key in _machine_cache if key[0] == g.workspace_id]:
            _machine_cache.pop(key, None)
    return jsonify({"deleted": True, "org": org, "active_org": connected_org(g.workspace_id)})


@bp.delete("/api/fly/connection")
def disconnect_fly():
    if g.workspace_role not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    fly_repo.delete_workspace_connection(g.workspace_id)
    with _cache_lock:
        for key in [key for key in _app_cache if key[0] == g.workspace_id]:
            _app_cache.pop(key, None)
        for key in [key for key in _machine_cache if key[0] == g.workspace_id]:
            _machine_cache.pop(key, None)
    return jsonify({"connected": False})


@bp.get("/api/apps")
def list_apps():
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    force_refresh = request.args.get("fresh") == "1"
    status, names, detail = fly_app_names(g.workspace_id, org, force=force_refresh)
    if status != 200:
        return error_json(detail, status)
    wid = g.workspace_id
    flask_app = current_app._get_current_object()

    def get_one(name):
        # Executor threads have no Flask context; fly_get reads the org token
        # through Flask-SQLAlchemy, so each worker needs its own app context.
        try:
            with flask_app.app_context():
                status, data = get_machines(wid, name, org=org, force=force_refresh)
        except Exception as exc:
            return {
                "app": name,
                "error": {"error": str(exc)},
                "status": 502,
                "machines": [],
            }
        if status != 200 or not isinstance(data, list):
            return {
                "app": name,
                "error": data
                if isinstance(data, dict)
                else {"error": "invalid machines response"},
                "status": status if status != 200 else 502,
                "machines": [],
            }
        machines = [
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "state": m.get("state"),
                "region": m.get("region"),
            }
            for m in data
            if isinstance(m, dict)
        ]
        return {"app": name, "machines": machines, "status": 200}

    futures = [_apps_executor.submit(get_one, name) for name in names]
    result = [future.result() for future in futures]
    observability.sync_apps_and_machines(
        wid,
        names,
        {item["app"]: item.get("machines", []) for item in result if item["status"] == 200},
    )
    return jsonify(result)


@bp.put("/api/apps/<app_name>/repo")
def configure_app_repo(app_name):
    if g.workspace_role not in {"owner", "admin"}:
        return jsonify({"error": "workspace admin permission required"}), 403
    body = request.get_json(silent=True) or {}
    repo = str(body.get("repo", "")).strip()
    branch = str(body.get("defaultBranch", "main")).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return jsonify({"error": "repo must use owner/repository format"}), 400
    if not re.fullmatch(r"[A-Za-z0-9_./-]{1,255}", branch):
        return jsonify({"error": "invalid default branch"}), 400
    row = App.query.filter_by(workspace_id=g.workspace_id, name=app_name).first()
    if not row:
        return jsonify({"error": "app not found"}), 404
    row.repo_full_name = repo
    row.default_branch = branch
    from database import db
    db.session.commit()
    return jsonify({"app": app_name, "repo": repo, "defaultBranch": branch})


@bp.get("/api/traffic")
def traffic():
    try:
        minutes = max(1, min(int(request.args.get("minutes", "5")), 1440))
    except ValueError:
        return jsonify({"error": "minutes must be an integer"}), 400
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    query = f"sum by (app, status) (increase({PROM_METRIC}[{minutes}m]))"
    status, data = fly_get(
        g.workspace_id,
        FLY_API,
        f"/prometheus/{quote(org,safe='')}/api/v1/query",
        {"query": query},
        scheme="FlyV1",
    )
    if status != 200 or not isinstance(data, dict) or data.get("status") != "success":
        return jsonify({"error": data}), status if status != 200 else 502
    apps = {}
    for series in data["data"]["result"]:
        labels = series["metric"]
        value = round(float(series["value"][1]))
        item = apps.setdefault(
            labels.get("app", "unknown"), {"total": 0, "by_status": {}}
        )
        item["total"] += value
        item["by_status"][labels.get("status", "?")] = value
    return jsonify({"minutes": minutes, "apps": apps})


@bp.get("/api/traffic/<app_name>")
def traffic_series(app_name):
    try:
        minutes = max(5, min(int(request.args.get("minutes", "60")), 1440))
    except ValueError:
        return jsonify({"error": "minutes must be an integer"}), 400
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, belongs, detail = app_belongs_to_user(g.workspace_id, app_name, org)
    if status != 200:
        return error_json(detail, status)
    if not belongs:
        return jsonify({"error": "app not found for this account"}), 404
    import time

    end = int(time.time())
    query = f'sum by (status) (rate({PROM_METRIC}{{app="{app_name}"}}[1m])) * 60'
    status, data = fly_get(
        g.workspace_id,
        FLY_API,
        f"/prometheus/{quote(org,safe='')}/api/v1/query_range",
        {
            "query": query,
            "start": end - minutes * 60,
            "end": end,
            "step": max(15, minutes * 60 // 120),
        },
        scheme="FlyV1",
    )
    if status != 200 or not isinstance(data, dict) or data.get("status") != "success":
        return jsonify({"error": data}), status if status != 200 else 502
    series = {
        item["metric"].get("status", "?"): [
            [int(t), float(v)] for t, v in item["values"]
        ]
        for item in data["data"]["result"]
    }
    return jsonify({"app": app_name, "minutes": minutes, "series": series})


@bp.get("/api/logs/<app_name>")
def logs(app_name):
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, belongs, detail = app_belongs_to_user(g.workspace_id, app_name, org)
    if status != 200:
        return error_json(detail, status)
    if not belongs:
        return jsonify({"error": "unknown app"}), 404
    status, payload = fly_get(
        g.workspace_id,
        FLY_API,
        f"/api/v1/apps/{quote(app_name, safe='')}/logs",
        {
            "limit": 300,
            **(
                {"instance": request.args["instance"].strip()}
                if request.args.get("instance", "").strip()
                else {}
            ),
        },
        scheme="FlyV1",
        timeout=10,
        org=org,
    )
    if status != 200:
        return error_json(payload, status)
    lines = payload.get("data", payload.get("logs", [])) if isinstance(payload, dict) else []
    return jsonify({"data": lines if isinstance(lines, list) else [], "next_token": None})


@bp.post("/api/restart/<app_name>/<machine_id>")
def restart(app_name, machine_id):
    if g.workspace_role == "member":
        return (
            jsonify(
                {"error": "workspace admin permission required to restart machines"}
            ),
            403,
        )
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, belongs, detail = app_belongs_to_user(g.workspace_id, app_name, org)
    if status != 200:
        return error_json(detail, status)
    if not belongs:
        return jsonify({"error": "app not found for this account"}), 404
    status, data = fly_post(
        g.workspace_id,
        MACHINES_API,
        f"/v1/apps/{quote(app_name,safe='')}/machines/{quote(machine_id,safe='')}/restart",
    )
    return jsonify(data), status
