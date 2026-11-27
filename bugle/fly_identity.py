"""Verify Fly machine identity (OIDC) tokens sent by the Bugle SDK.

A Fly machine can mint a short-lived token for itself from the local Fly API
(`POST /v1/tokens/oidc` over `/.fly/api`). It is signed by Fly, with the issuer
`https://oidc.fly.io/<org>` and claims for the org, app and machine, so no shared
secret has to be configured in the monitored app.
"""
import re
import threading
import time

import jwt
import requests

AUDIENCE = "bugle"
ISSUER_PREFIX = "https://oidc.fly.io/"
_ORG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")
_JWKS_TTL = 3600
_jwks_clients = {}
_lock = threading.Lock()


class IdentityError(Exception):
    pass


def _jwks_client(org):
    """One cached JWKS client per org issuer, located through OIDC discovery."""
    now = time.time()
    with _lock:
        cached = _jwks_clients.get(org)
        if cached and now - cached["at"] < _JWKS_TTL:
            return cached["client"]
    issuer = f"{ISSUER_PREFIX}{org}"
    try:
        discovery = requests.get(f"{issuer}/.well-known/openid-configuration", timeout=5)
        discovery.raise_for_status()
        jwks_uri = discovery.json()["jwks_uri"]
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise IdentityError("could not load Fly signing keys") from exc
    if not str(jwks_uri).startswith(ISSUER_PREFIX):
        raise IdentityError("unexpected Fly signing key location")
    client = jwt.PyJWKClient(jwks_uri, cache_keys=True, lifespan=_JWKS_TTL)
    with _lock:
        _jwks_clients[org] = {"at": now, "client": client}
    return client


def verify_fly_token(token, org_allowed=None):
    """Return {"org", "app", "machine"} from a verified Fly identity token.

    `org_allowed(org)` is checked before any network call so unauthenticated
    callers cannot make Bugle fetch keys for arbitrary org names.
    """
    try:
        unverified = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError as exc:
        raise IdentityError("malformed token") from exc
    issuer = str(unverified.get("iss", ""))
    if not issuer.startswith(ISSUER_PREFIX):
        raise IdentityError("token was not issued by Fly")
    org = issuer[len(ISSUER_PREFIX):]
    if not _ORG_RE.fullmatch(org):
        raise IdentityError("invalid token issuer")
    if org_allowed is not None and not org_allowed(org):
        raise IdentityError("organization is not connected to Bugle")
    try:
        key = _jwks_client(org).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256", "ES256", "EdDSA"],
            audience=AUDIENCE,
            issuer=issuer,
            options={"require": ["exp", "iss", "aud"]},
        )
    except IdentityError:
        raise
    except jwt.PyJWTError as exc:
        raise IdentityError("token verification failed") from exc
    sub_parts = str(claims.get("sub", "")).split(":")
    app_name = str(claims.get("app_name") or (sub_parts[1] if len(sub_parts) == 3 else "")).strip()
    machine = str(claims.get("machine_id") or (sub_parts[2] if len(sub_parts) == 3 else "")).strip()
    token_org = str(claims.get("org_name") or org)
    if token_org != org or not app_name:
        raise IdentityError("token is missing app identity")
    return {"org": org, "app": app_name, "machine": machine}
