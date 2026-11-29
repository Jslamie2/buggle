"""Fly organization discovery, app/machine listing, and machine logs."""
import re
from urllib.parse import quote

import requests
from flask import Blueprint, current_app, g, jsonify

from bugle.services import (
    FLY_API,
    _app_cache,
    _apps_executor,
    _cache_lock,
    _machine_cache,
    app_belongs_to_org,
    error_json,
    fly_app_names,
    fly_get,
    fly_headers,
    get_machines,
    requested_org,
    save_fly_token,
)
from repositories import core as core_repo
from repositories import observability
from models import WorkspaceFlyOrganization
from database import db
from bugle.schemas import (
    FlyAppResponseSchema,
    FlyConnectionRequestSchema,
    FlyConnectionResponseSchema,
    FlyOrganizationDiscoveryRequestSchema,
    FlyOrganizationSchema,
    AppListQuerySchema,
    LogsQuerySchema,
    LogResponseSchema,
    load_json_body,
    load_query,
)

bp = Blueprint("fly", __name__)
_slug_re = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")


def _organizations_for_token(token):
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
    organizations = []
    for item in nodes:
        if not isinstance(item, dict) or not item.get("rawSlug"):
            continue
        slug = str(item["rawSlug"])
        mapping = WorkspaceFlyOrganization.query.filter_by(org=slug.lower()).first()
        organizations.append({
            "slug": slug,
            "name": str(item.get("name", "")),
            "saved": bool(mapping and mapping.encrypted_token),
        })
    organizations.sort(key=lambda item: (item["name"].lower(), item["slug"].lower()))
    return FlyOrganizationSchema(many=True).dump(organizations), None


def _apps_for_token(token, org):
    try:
        response = requests.get(
            "https://api.machines.dev/v1/apps",
            params={"org_slug": org},
            headers=fly_headers(token),
            timeout=15,
        )
    except requests.RequestException:
        return None, (jsonify({"error": "could not reach Fly apps API"}), 502)
    if response.status_code in {401, 403}:
        return None, (
            jsonify({
                "error": "Fly rejected this token or it cannot access this organization",
                "code": "fly_token_required",
            }),
            response.status_code,
        )
    if response.status_code >= 400:
        status = response.status_code if response.status_code < 500 else 502
        return None, (
            jsonify({"error": "Fly app lookup failed", "upstream_status": response.status_code}),
            status,
        )
    try:
        payload = response.json()
    except ValueError:
        return None, (jsonify({"error": "Fly returned a non-JSON apps response"}), 502)
    values = payload.get("apps", []) if isinstance(payload, dict) else []
    return sorted(
        str(item["name"]) for item in values
        if isinstance(item, dict) and item.get("name")
    ), None


@bp.post("/api/fly/organizations")
def list_fly_organizations():
    body, error = load_json_body(FlyOrganizationDiscoveryRequestSchema())
    if error:
        return error
    organizations, error = _organizations_for_token(body["token"])
    return error if error else jsonify({"organizations": organizations})


@bp.get("/api/fly/organizations")
def saved_fly_organizations():
    """Return saved organizations in the active Fly-org workspace."""
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    mapping = WorkspaceFlyOrganization.query.filter_by(
        workspace_id=g.workspace_id, org=org
    ).first()
    saved = bool(mapping and mapping.encrypted_token)
    organizations = FlyOrganizationSchema(many=True).dump(
        [{"slug": org, "name": org, "saved": saved}] if saved else []
    )
    return jsonify({"organizations": organizations, "active_org": org if saved else None})


@bp.post("/api/fly/connection")
def connect_fly():
    body, error = load_json_body(FlyConnectionRequestSchema())
    if error:
        return error
    token = body["token"]
    org = body["org"].strip()
    if not org:
        organizations, error = _organizations_for_token(token)
        if error:
            return error
        if len(organizations) != 1:
            return jsonify({
                "error": "select one Fly organization",
                "organizations": organizations,
            }), 409
        org = organizations[0]["slug"]
    if not _slug_re.fullmatch(org):
        return jsonify({"error": "valid Fly organization slug is required"}), 400
    org = org.lower()
    # This request both validates token access to the selected org and supplies
    # the app list. Avoid a separate validation request before fetching apps.
    apps, error = _apps_for_token(token, org)
    if error:
        return error
    workspace_id = core_repo.ensure_fly_org_workspace(org)
    try:
        save_fly_token(workspace_id, org.lower(), token)
    except (RuntimeError, ValueError) as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 503
    with _cache_lock:
        for key in [key for key in _app_cache if key[0] == workspace_id]:
            _app_cache.pop(key, None)
        for key in [key for key in _machine_cache if key[0] == workspace_id]:
            _machine_cache.pop(key, None)
    return jsonify(FlyConnectionResponseSchema().dump({
        "connected": True,
        "org": org,
        "token_persisted": True,
        "apps": apps,
    }))


@bp.delete("/api/fly/organizations/<org>")
def delete_saved_fly_organization(org):
    """Forget an org token while retaining its telemetry history."""
    if org.lower() != str(g.fly_org).lower():
        return jsonify({"error": "organization must match X-Fly-Org"}), 400
    mapping = WorkspaceFlyOrganization.query.filter_by(
        workspace_id=g.workspace_id, org=org.lower()
    ).first()
    if mapping is None or not mapping.encrypted_token:
        return jsonify({"error": "organization is not saved"}), 404
    mapping.encrypted_token = None
    db.session.commit()
    return jsonify({"deleted": True, "org": org})


@bp.get("/api/apps")
def list_apps():
    query, error = load_query(AppListQuerySchema())
    if error:
        return error
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    force_refresh = query["fresh"] == "1"
    status, names, detail = fly_app_names(g.workspace_id, org, force=force_refresh)
    if status != 200:
        return error_json(detail, status)
    wid, token = g.workspace_id, g.fly_token
    flask_app = current_app._get_current_object()

    def get_one(name):
        try:
            with flask_app.app_context():
                status, data = get_machines(
                    wid, name, org=org, force=force_refresh, token=token
                )
        except Exception as exc:
            return {"app": name, "error": {"error": str(exc)}, "status": 502, "machines": []}
        if status != 200 or not isinstance(data, list):
            return {
                "app": name,
                "error": data if isinstance(data, dict) else {"error": "invalid machines response"},
                "status": status if status != 200 else 502,
                "machines": [],
            }
        machines = [
            {key: machine.get(key) for key in ("id", "name", "state", "region")}
            for machine in data if isinstance(machine, dict)
        ]
        return {"app": name, "machines": machines, "status": 200}

    futures = [_apps_executor.submit(get_one, name) for name in names]
    result = [future.result() for future in futures]
    observability.sync_apps_and_machines(
        wid,
        org,
        names,
        {item["app"]: item["machines"] for item in result if item["status"] == 200},
    )
    return jsonify(FlyAppResponseSchema(many=True).dump(result))


@bp.get("/api/logs/<app_name>")
def logs(app_name):
    query, error = load_query(LogsQuerySchema())
    if error:
        return error
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, belongs, detail = app_belongs_to_org(g.workspace_id, app_name, org)
    if status != 200:
        return error_json(detail, status)
    if not belongs:
        return jsonify({"error": "unknown app"}), 404
    instance = query["instance"].strip()
    params = {"limit": 300}
    if instance:
        params["instance"] = instance
    status, payload = fly_get(
        g.workspace_id,
        FLY_API,
        f"/api/v1/apps/{quote(app_name, safe='')}/logs",
        params=params,
        scheme="FlyV1",
        timeout=10,
        org=org,
    )
    if status != 200:
        return error_json(payload, status)
    lines = payload.get("data", payload.get("logs", [])) if isinstance(payload, dict) else []
    lines = lines if isinstance(lines, list) else []
    from bugle.workers import _persist_logs
    _persist_logs(g.workspace_id, org, app_name, {"data": lines})
    return jsonify(LogResponseSchema().dump({"data": lines, "next_token": None}))
