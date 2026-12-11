"""Signed LTI launches: Moodle form posts, OIDC binding, replay and app auth."""
import copy
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jose import jwk, jwt
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("OPENAI_API_KEY", "test-not-a-real-key")

from core import auth
from core.config import Settings
from core.db import Base, get_db
from models.db_models import User
from routers import auth as auth_routes, lti

ISSUER = "https://moodle.example.test"
CLIENT = "moodle-client"
DEPLOYMENT = "deployment-1"
TARGET = "https://tool.example.test/api/lti/launch"


@pytest.fixture(scope="module")
def signing_key():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM,
                               serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode()
    public = jwk.construct(pem, "RS256").public_key().to_dict()
    public.update(kid="test-key", use="sig", alg="RS256")
    return pem, public


@pytest.fixture
def env(monkeypatch, signing_key):
    platform = {"issuer": ISSUER, "client_id": CLIENT,
                "authorization_url": ISSUER + "/mod/lti/auth.php",
                "jwks_url": ISSUER + "/mod/lti/certs.php",
                "deployment_ids": [DEPLOYMENT], "target_link_uris": [TARGET]}
    settings = Settings(openai_api_key="test-not-a-real-key",
                        secret_key="test-secret-for-isolated-lti-tests-only",
                        lti_platform_config=json.dumps([platform]),
                        lti_redirect_uri=TARGET,
                        lti_frontend_url="https://tool.example.test")
    monkeypatch.setattr(lti, "get_settings", lambda: settings)
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(lti, "SessionLocal", sessions)
    monkeypatch.setattr(auth, "SessionLocal", sessions)
    async def keys(_platform):
        return {"keys": [signing_key[1]]}
    monkeypatch.setattr(lti, "_jwks", keys)
    if hasattr(lti, "_transactions"):
        lti._transactions.clear()
    app = FastAPI()
    app.include_router(lti.router, prefix="/api")
    app.include_router(auth_routes.router, prefix="/api")
    @app.get("/api/test/me")
    def me(user=Depends(auth.get_current_user)):
        return {"username": user["username"], "is_guest": user["is_guest"],
                "lti": user.get("lti", False)}
    def db_override():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = db_override
    with TestClient(app, base_url="https://tool.example.test", follow_redirects=False) as client:
        yield client, settings, platform, sessions, signing_key
    engine.dispose()


def login(env, *, post=True, updates=None, omit=()):
    client = env[0]
    data = {"iss": ISSUER, "client_id": CLIENT, "login_hint": "learner-1",
            "target_link_uri": TARGET, "lti_message_hint": "moodle-opaque-hint",
            "lti_deployment_id": DEPLOYMENT}
    data.update(updates or {})
    for key in omit:
        data.pop(key, None)
    return client.post("/api/lti/login", data=data) if post else client.get("/api/lti/login", params=data)


def launch_data(env, response, updates=None, omit=()):
    params = parse_qs(urlparse(response.headers["location"]).query)
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": CLIENT, "sub": "student-subject-1",
              "exp": now + 300, "iat": now, "nonce": params["nonce"][0],
              lti.LTI_MESSAGE: "LtiResourceLinkRequest", lti.LTI_VERSION: "1.3.0",
              lti.LTI_DEPLOYMENT: DEPLOYMENT, lti.LTI_TARGET: TARGET,
              lti.LTI_ROLES: ["http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"],
              lti.RESOURCE_LINK: {"id": "course-activity-7"},
              lti.LTI_CONTEXT: {"id": "biology-101"}, "name": "Demo Learner"}
    claims.update(updates or {})
    for key in omit:
        claims.pop(key, None)
    token = jwt.encode(claims, env[4][0], algorithm="RS256", headers={"kid": "test-key"})
    return {"state": params["state"][0], "id_token": token}


@pytest.mark.parametrize("post", [True, False])
def test_login_without_optional_client_id(env, post):
    r = login(env, post=post, omit=("client_id",))
    assert r.status_code == 302, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["client_id"] == [CLIENT]
    assert q["response_mode"] == ["form_post"]
    assert q["redirect_uri"] == [TARGET]
    assert "HttpOnly" in r.headers["set-cookie"]
    assert "Secure" in r.headers["set-cookie"]
    assert "SameSite=none" in r.headers["set-cookie"]


def test_missing_client_id_is_rejected_if_issuer_is_ambiguous(env):
    second = copy.deepcopy(env[2]); second["client_id"] = "other-client"
    env[1].lti_platform_config = json.dumps([env[2], second])
    assert login(env, omit=("client_id",)).status_code == 400


@pytest.mark.parametrize("updates", [{"iss": "https://unknown.example"},
                                    {"client_id": "unknown"},
                                    {"target_link_uri": "https://evil.example/launch"},
                                    {"lti_deployment_id": "wrong"}])
def test_login_rejects_unregistered_details(env, updates):
    assert login(env, updates=updates).status_code in (400, 401)


def test_authorization_url_preserves_registered_query(env):
    env[2]["authorization_url"] += "?tenant=school"
    env[1].lti_platform_config = json.dumps([env[2]])
    r = login(env)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["tenant"] == ["school"]
    assert q["client_id"] == [CLIENT]


def test_signed_launch_creates_one_account_and_authenticates(env):
    r = login(env)
    result = env[0].post("/api/lti/launch", data=launch_data(env, r))
    assert result.status_code == 303, result.text
    token = parse_qs(urlparse(result.headers["location"]).fragment)["lti_token"][0]
    me = env[0].get("/api/test/me", headers={"Authorization": "Bearer " + token})
    assert me.status_code == 200 and not me.json()["is_guest"]
    assert me.json()["lti"] is True
    with env[3]() as db:
        assert len(db.scalars(select(User)).all()) == 1


def test_launch_requires_login_cookie(env):
    data = launch_data(env, login(env))
    env[0].cookies.clear()
    assert env[0].post("/api/lti/launch", data=data).status_code == 400


def test_signed_launch_is_single_use_even_with_restored_cookie(env):
    data = launch_data(env, login(env))
    cookie = env[0].cookies.get(lti.STATE_COOKIE)
    assert env[0].post("/api/lti/launch", data=data).status_code == 303
    env[0].cookies.set(lti.STATE_COOKIE, cookie, domain="tool.example.test", path="/api/lti")
    assert env[0].post("/api/lti/launch", data=data).status_code == 400


@pytest.mark.parametrize("updates,omit", [
    ({"nonce": "wrong"}, ()), ({"aud": []}, ()), ({"aud": "other-client"}, ()),
    ({"azp": "other-client"}, ()), ({"exp": int(time.time()) - 60}, ()),
    ({}, ("exp",)), ({}, ("iat",)), ({"iat": int(time.time()) + 3600}, ()),
    ({lti.RESOURCE_LINK: {}}, ()), ({lti.LTI_ROLES: "Learner"}, ()),
    ({lti.LTI_TARGET: "https://evil.example/launch"}, ()),
    ({lti.LTI_DEPLOYMENT: "other-deployment"}, ()),
    ({lti.LTI_MESSAGE: "LtiDeepLinkingRequest"}, ()),
])
def test_launch_rejects_invalid_claims(env, updates, omit):
    data = launch_data(env, login(env), updates, omit)
    assert env[0].post("/api/lti/launch", data=data).status_code in (400, 401)
    with env[3]() as db:
        assert not db.scalars(select(User)).all()


def test_launch_is_bound_to_login_target(env):
    other_target = TARGET + "-other"
    env[2]["target_link_uris"].append(other_target)
    env[1].lti_platform_config = json.dumps([env[2]])
    data = launch_data(env, login(env), {lti.LTI_TARGET: other_target})
    assert env[0].post("/api/lti/launch", data=data).status_code == 401


def test_launch_is_bound_to_login_deployment_hint(env):
    env[2]["deployment_ids"].append("other-deployment")
    env[1].lti_platform_config = json.dumps([env[2]])
    data = launch_data(env, login(env), {lti.LTI_DEPLOYMENT: "other-deployment"})
    assert env[0].post("/api/lti/launch", data=data).status_code == 401


def test_empty_deployment_allowlist_fails_closed(env):
    env[2]["deployment_ids"] = []
    env[1].lti_platform_config = json.dumps([env[2]])
    assert login(env).status_code == 503


def test_launch_token_works_with_supabase_enabled(env, monkeypatch):
    from core import supabase_auth
    env[1].supabase_url = "https://auth.example.test"
    env[1].supabase_jwt_secret = "test-supabase-secret"
    monkeypatch.setattr(supabase_auth, "verify_supabase_jwt", lambda _: None)
    result = env[0].post("/api/lti/launch", data=launch_data(env, login(env)))
    token = parse_qs(urlparse(result.headers["location"]).fragment)["lti_token"][0]
    me = env[0].get("/api/test/me", headers={"Authorization": "Bearer " + token})
    assert me.status_code == 200 and me.json()["lti"] is True


@pytest.mark.parametrize("supabase_enabled", [False, True])
def test_refresh_and_websocket_keep_lti_identity(env, monkeypatch, supabase_enabled):
    if supabase_enabled:
        from core import supabase_auth
        env[1].supabase_url = "https://auth.example.test"
        env[1].supabase_jwt_secret = "test-supabase-secret"
        monkeypatch.setattr(supabase_auth, "verify_supabase_jwt", lambda _: None)
    result = env[0].post("/api/lti/launch", data=launch_data(env, login(env)))
    token = parse_qs(urlparse(result.headers["location"]).fragment)["lti_token"][0]
    refreshed = env[0].post("/api/auth/refresh", headers={"Authorization": "Bearer " + token})
    assert refreshed.status_code == 200, refreshed.text
    new_token = refreshed.json()["access_token"]
    me = env[0].get("/api/test/me", headers={"Authorization": "Bearer " + new_token})
    assert me.status_code == 200 and me.json()["lti"] is True
    ws_user = auth.resolve_ws_user(new_token)
    assert ws_user and ws_user["lti"] is True
    assert ws_user["username"] == me.json()["username"]


def test_signed_launch_with_multiple_audiences_requires_matching_azp(env):
    updates = {"aud": [CLIENT, "another-audience"]}
    result = env[0].post("/api/lti/launch", data=launch_data(env, login(env), updates))
    assert result.status_code == 401
    updates["azp"] = CLIENT
    result = env[0].post("/api/lti/launch", data=launch_data(env, login(env), updates))
    assert result.status_code == 303


def test_launch_rejects_bad_signature(env, signing_key):
    data = launch_data(env, login(env))
    claims = jwt.get_unverified_claims(data["id_token"])
    different_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    different_pem = different_private.private_bytes(serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    data["id_token"] = jwt.encode(claims, different_pem, algorithm="RS256", headers={"kid": "test-key"})
    assert env[0].post("/api/lti/launch", data=data).status_code == 401


def test_separate_launches_reuse_the_same_lms_account(env):
    for _ in range(2):
        assert env[0].post("/api/lti/launch", data=launch_data(env, login(env))).status_code == 303
    with env[3]() as db:
        assert len(db.scalars(select(User)).all()) == 1


def test_same_subject_in_another_deployment_is_a_separate_account(env):
    env[2]["deployment_ids"].append("deployment-2")
    env[1].lti_platform_config = json.dumps([env[2]])
    assert env[0].post("/api/lti/launch", data=launch_data(env, login(env))).status_code == 303
    response = login(env, updates={"lti_deployment_id": "deployment-2"})
    data = launch_data(env, response, {lti.LTI_DEPLOYMENT: "deployment-2"})
    assert env[0].post("/api/lti/launch", data=data).status_code == 303
    with env[3]() as db:
        assert len(db.scalars(select(User)).all()) == 2


def test_config_does_not_expose_platform_registration(env):
    body = env[0].get("/api/lti/config").json()
    assert body["initiate_login_uri"] == "https://tool.example.test/api/lti/login"
    assert CLIENT not in json.dumps(body)
