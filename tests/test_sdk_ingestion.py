"""SDK ingestion: Fly identity tokens on POST /api/hit (signing keys are faked)."""
import os
import time
import unittest
import uuid

os.environ["NEON_DATABASE_URL"] = ""
os.environ["BUGLE_DATABASE"] = ":memory:"
os.environ["UPSTASH_REDIS_REST_URL"] = ""
os.environ["UPSTASH_REDIS_REST_TOKEN"] = ""

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import app as bugle_app
from bugle import fly_identity
from database import db
from models import (
    App,
    SystemPrincipal,
    Workspace,
    WorkspaceActiveFlyOrganization,
    WorkspaceFlyOrganization,
    WorkspaceHit,
)

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _FakeJwks:
    def get_signing_key_from_jwt(self, _token):
        return type("Key", (), {"key": KEY.public_key()})


def token(org="acme", app="web", **overrides):
    claims = {
        "iss": f"https://oidc.fly.io/{org}",
        "aud": "bugle",
        "exp": time.time() + 600,
        "sub": f"{org}:{app}:m1",
        "app_name": app,
        "org_name": org,
    }
    claims.update(overrides)
    return jwt.encode(claims, KEY, algorithm="RS256")


class HitIngestionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = bugle_app.app
        cls._orig = fly_identity._jwks_client
        fly_identity._jwks_client = lambda _org: _FakeJwks()
        with cls.app.app_context():
            db.create_all()
            db.session.add(SystemPrincipal(
                id="u1",
                email="system@example.invalid",
                password_hash="!disabled!",
                created_at=0.0,
            ))
            db.session.flush()
            for wid, org in (("w1", "acme"), ("w2", "other")):
                db.session.add(Workspace(id=wid, name="n", owner_id="u1", created_at=0.0))
                db.session.flush()
                db.session.add(WorkspaceActiveFlyOrganization(workspace_id=wid, org=org))
                db.session.add(WorkspaceFlyOrganization(
                    workspace_id=wid, org=org, created_at=0.0
                ))
                db.session.add(App(id=str(uuid.uuid4()), workspace_id=wid, name="web",
                                   org=org, last_synced_at=time.time()))
            db.session.commit()

    @classmethod
    def tearDownClass(cls):
        fly_identity._jwks_client = cls._orig

    def post(self, headers):
        return self.app.test_client().post(
            "/api/hit",
            json={"method": "GET", "path": "/x", "status": 200, "duration_ms": 5, "app": "spoofed"},
            headers=headers,
        )

    def hits(self):
        with self.app.app_context():
            return [(h.workspace_id, h.app, h.machine) for h in WorkspaceHit.query.all()]

    def test_valid_token_stores_hit_only_for_matching_org(self):
        before = len(self.hits())
        self.assertEqual(self.post({"Authorization": f"Bearer {token()}"}).status_code, 200)
        new = self.hits()[before:]
        self.assertEqual(new, [("w1", "web", "m1")])  # not w2, not the spoofed body app

    def test_rejections(self):
        cases = {
            "unknown app": (token(app="nope"), 404),
            "org not connected": (token(org="zzz"), 401),
            "wrong audience": (token(aud="x"), 401),
            "expired": (token(exp=time.time() - 5), 401),
            "garbage": ("junk", 401),
        }
        for name, (tok, code) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.post({"Authorization": f"Bearer {tok}"}).status_code, code)
        self.assertEqual(self.post({}).status_code, 401)

    def test_unconnected_org_never_triggers_key_fetch(self):
        calls = []
        fly_identity._jwks_client = lambda org: calls.append(org) or _FakeJwks()
        try:
            self.post({"Authorization": f"Bearer {token(org='attacker')}"})
        finally:
            fly_identity._jwks_client = lambda _org: _FakeJwks()
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
