"""Fly API and request-scoped organization services."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests
from flask import g, has_request_context, jsonify, request

from config import APPS_TTL

MACHINES_API = "https://api.machines.dev"
FLY_API = "https://api.fly.io"
_app_cache = {}
_machine_cache = {}
_cache_lock = __import__("threading").RLock()
_fly_credential_checks = {}
_apps_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="bugle-fly-read")


def _prune_cache(cache, now, max_age, max_entries=1024):
    for key, value in list(cache.items()):
        if now - value.get("at", 0) > max_age:
            cache.pop(key, None)
    if len(cache) >= max_entries:
        oldest = sorted(cache, key=lambda key: cache[key].get("at", 0))
        for key in oldest[: max(1, len(cache) - max_entries + 1)]:
            cache.pop(key, None)


def fly_headers(token, scheme="Bearer"):
    for prefix in ("Bearer ", "FlyV1 "):
        if token.startswith(prefix):
            token = token[len(prefix):]
            break
    return {"Authorization": f"{scheme} {token}"}


def _request_fly_token():
    return g.get("fly_token") if has_request_context() else None


def _token_cache_key(token, org):
    return hashlib.sha256(f"{org}\0{token}".encode("utf-8")).hexdigest()


def validate_fly_org_token(token, org):
    """Validate the token for this org; cache only its digest briefly."""
    if not token or len(token) > 8192 or not org:
        return False, 400, "Fly organization token and organization are required"
    key = _token_cache_key(token, org)
    now = time.time()
    with _cache_lock:
        if len(_fly_credential_checks) >= 1024:
            for digest, expiry in list(_fly_credential_checks.items()):
                if expiry <= now:
                    _fly_credential_checks.pop(digest, None)
        if _fly_credential_checks.get(key, 0) > now:
            return True, 200, None
    try:
        response = requests.get(
            f"{MACHINES_API}/v1/apps",
            params={"org_slug": org},
            headers=fly_headers(token),
            timeout=15,
        )
    except requests.RequestException:
        return False, 502, "could not reach Fly API to validate the organization token"
    if response.status_code == 200:
        with _cache_lock:
            if len(_fly_credential_checks) < 1024:
                _fly_credential_checks[key] = now + 30
        return True, 200, None
    if response.status_code in {401, 403}:
        return False, 401, "Fly rejected the token or it cannot access this organization"
    return False, 502, "Fly organization token validation failed"


def connected_org(_workspace_id=None):
    return g.get("fly_org") if has_request_context() else None


def requested_org(_workspace_id=None):
    org = connected_org()
    requested = request.args.get("org", "").strip()
    if requested and requested != org:
        return None, (jsonify({"error": "unknown org"}), 400)
    if not org or not _request_fly_token():
        return None, (jsonify({"error": "provide a Fly organization token for this request"}), 409)
    return org, None


def _check_token_rejected(org, status):
    if status != 401:
        return None
    return 409, {
        "error": f"The Fly token for organization '{org}' was rejected or has expired. Enter it again to reconnect.",
        "code": "fly_token_invalid",
        "org": org,
    }


def fly_get(_workspace_id, base, path, params=None, scheme="Bearer", timeout=10, org=None, token=None):
    org = org or connected_org()
    token = token or _request_fly_token()
    if not org or not token:
        return 409, {"error": "provide a Fly organization token for this request"}
    try:
        response = requests.get(
            f"{base}{path}",
            params=params,
            headers=fly_headers(token, scheme),
            timeout=timeout,
        )
        rejected = _check_token_rejected(org, response.status_code)
        if rejected:
            return rejected
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, {"raw": response.text}
    except requests.RequestException as exc:
        return 502, {"error": str(exc)}


def fly_app_names(workspace_id, org=None, force=False):
    org = org or connected_org()
    token = _request_fly_token()
    if not org or not token:
        return 409, [], {"error": "provide a Fly organization token for this request"}
    now = time.time()
    cache_key = (workspace_id, org, _token_cache_key(token, org))
    with _cache_lock:
        _prune_cache(_app_cache, now, max(APPS_TTL, 60))
        cached = _app_cache.get(cache_key)
        if not force and cached and now - cached["at"] < APPS_TTL:
            return 200, list(cached["apps"]), None
    status, data = fly_get(
        workspace_id, MACHINES_API, "/v1/apps", {"org_slug": org}, org=org, token=token
    )
    if status != 200:
        return status, [], data
    apps = data.get("apps", []) if isinstance(data, dict) else []
    names = sorted(
        item["name"] for item in apps if isinstance(item, dict) and item.get("name")
    )
    with _cache_lock:
        _app_cache[cache_key] = {"at": now, "apps": names}
    return 200, names, None


def app_belongs_to_org(workspace_id, app_name, org=None):
    status, apps, error = fly_app_names(workspace_id, org)
    return status, app_name in apps if status == 200 else False, error


def get_machines(workspace_id, app_name, org=None, force=False, token=None):
    org = org or connected_org()
    token = token or _request_fly_token()
    if not org or not token:
        return 409, {"error": "provide a Fly organization token for this request"}
    now = time.time()
    key = (workspace_id, org, app_name, _token_cache_key(token, org))
    with _cache_lock:
        _prune_cache(_machine_cache, now, 60)
        cached = _machine_cache.get(key)
        if not force and cached and now - cached["at"] < 12:
            return 200, cached["machines"]
    status, data = fly_get(
        workspace_id,
        MACHINES_API,
        f"/v1/apps/{quote(app_name, safe='')}/machines",
        org=org,
        token=token,
    )
    if status == 200 and isinstance(data, list):
        with _cache_lock:
            _machine_cache[key] = {"at": now, "machines": data}
        return 200, data
    return status if status != 200 else 502, data


def error_json(data, status):
    return jsonify(data), status
