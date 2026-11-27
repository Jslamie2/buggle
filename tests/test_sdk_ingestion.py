"""SDK ingestion: Fly identity tokens on POST /api/hit (signing keys are faked)."""
import os
import time
import unittest
import uuid

os.environ["NEON_DATABASE_URL"] = ""
os.environ["BUGLE_DATABASE"] = ":memory:"
os.environ["BUGLE_INGESTION_KEY"] = "fallback-secret"

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import app as bugle_app
from bugle import fly_identity
from database import db
from models import App, User, Workspace, WorkspaceActiveFlyOrganization, WorkspaceHit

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
            db.session.add(User(**{
                c.name: ("u1" if c.name == "id" else "u@x.com" if c.name == "email"
                         else 0.0 if c.name.endswith("_at") else "x")
                for c in User.__table__.columns
                if not c.nullable and c.default is None and c.server_default is None
            }))
            db.session.flush()
            for wid, org in (("w1", "acme"), ("w2", "other")):
                db.session.add(Workspace(id=wid, name="n", owner_id="u1", created_at=0.0))
                db.session.flush()
                db.session.add(WorkspaceActiveFlyOrganization(workspace_id=wid, org=org))
                db.session.add(App(id=str(uuid.uuid4()), workspace_id=wid, name="web",
                                   last_synced_at=time.time()))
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


class ExpiredOrgTokenTest(unittest.TestCase):
    def test_fly_401_marks_org_for_reconnect_and_clears_on_save(self):
        from unittest.mock import patch
        from bugle import services
        from repositories import fly_connections as fly_repo

        class Resp:
            status_code = 401
            text = ""
            def json(self):
                return {"error": "unauthorized"}

        with bugle_app.app.app_context(), \
                patch.object(fly_repo, "get_workspace_org_connection",
                             return_value={"org": "acme", "token": "t"}), \
                patch.object(services.requests, "get", return_value=Resp()):
            status, data = services.fly_get("w1", services.MACHINES_API, "/v1/apps", org="acme")
            self.assertEqual(status, 409)
            self.assertEqual(data["code"], "fly_token_invalid")
            self.assertEqual(data["org"], "acme")
            self.assertTrue(services.token_invalid("w1", "acme"))
            services.clear_token_invalid("w1", "acme")
            self.assertFalse(services.token_invalid("w1", "acme"))
