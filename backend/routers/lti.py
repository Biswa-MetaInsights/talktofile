"""Optional LTI 1.3 OIDC launch endpoints.

Platforms must be explicitly registered in LTI_PLATFORM_CONFIG. No LMS is trusted
by issuer discovery alone. This implements core resource-link launches; it does
not request grades or roster data.
"""
import hashlib
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import get_settings
from core.db import SessionLocal
from models.db_models import User

router = APIRouter(prefix="/lti", tags=["lti"])

ISSUER = "iss"
LTI_MESSAGE = "https://purl.imsglobal.org/spec/lti/claim/message_type"
LTI_VERSION = "https://purl.imsglobal.org/spec/lti/claim/version"
LTI_DEPLOYMENT = "https://purl.imsglobal.org/spec/lti/claim/deployment_id"
LTI_TARGET = "https://purl.imsglobal.org/spec/lti/claim/target_link_uri"
LTI_CONTEXT = "https://purl.imsglobal.org/spec/lti/claim/context"
LTI_ROLES = "https://purl.imsglobal.org/spec/lti/claim/roles"
RESOURCE_LINK = "https://purl.imsglobal.org/spec/lti/claim/resource_link"
STATE_COOKIE = "ttf_lti_txn"
TRANSACTION_TTL = 600
# Deployment currently runs one worker, as required by the document-session store.
# Use a shared atomic TTL store here before enabling multiple backend workers.
_transactions: dict[str, float] = {}
MAX_TRANSACTIONS = 10_000


def _platforms() -> list[dict]:
    raw = get_settings().lti_platform_config.strip()
    if not raw:
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(503, "LTI_PLATFORM_CONFIG is invalid JSON") from exc
    if not isinstance(entries, list):
        raise HTTPException(503, "LTI_PLATFORM_CONFIG must be a JSON array")
    return [p for p in entries if isinstance(p, dict)]


def _find_platform(issuer: str, client_id: str | None) -> dict:
    matches = [p for p in _platforms() if p.get("issuer") == issuer
               and (client_id is None or p.get("client_id") == client_id)]
    if not matches:
        raise HTTPException(401, "This learning platform is not registered")
    if len(matches) != 1:
        raise HTTPException(400, "A client_id is required to identify this LMS registration")
    platform = matches[0]
    if not isinstance(platform.get("client_id"), str) or not platform["client_id"]:
        raise HTTPException(503, "Registered LMS has no client ID")
    deployments = platform.get("deployment_ids")
    if not isinstance(deployments, list) or not deployments or not all(
        isinstance(item, str) and item for item in deployments
    ):
        raise HTTPException(503, "Register at least one LMS deployment ID before launch")
    return platform


def _transaction_token(state: str, nonce: str, platform: dict, target: str,
                       deployment_hint: str | None) -> str:
    settings = get_settings()
    now = time.time()
    for expired in [key for key, expiry in _transactions.items() if expiry <= now]:
        _transactions.pop(expired, None)
    if len(_transactions) >= MAX_TRANSACTIONS:
        raise HTTPException(503, "Too many pending LMS logins; try again shortly")
    _transactions[state] = now + TRANSACTION_TTL
    return jwt.encode(
        {"purpose": "lti-login", "state": state, "nonce": nonce,
         "platform_issuer": platform["issuer"], "client_id": platform["client_id"],
         "target": target, "deployment_hint": deployment_hint,
         "exp": datetime.now(timezone.utc) + timedelta(seconds=TRANSACTION_TTL)},
        settings.secret_key,
        algorithm=settings.algorithm,
    )


def _validate_transaction(state: str, cookie: str | None) -> dict:
    if not state or not cookie:
        raise HTTPException(400, "Missing LTI login state")
    settings = get_settings()
    try:
        saved = jwt.decode(cookie, settings.secret_key, algorithms=[settings.algorithm])
    except JWTError as exc:
        raise HTTPException(400, "LTI login state expired; relaunch from your LMS") from exc
    if saved.get("purpose") != "lti-login" or not secrets.compare_digest(str(saved.get("state", "")), state):
        raise HTTPException(400, "LTI login state did not match")
    if _transactions.get(state, 0) <= time.time():
        raise HTTPException(400, "LTI login expired or was already used; relaunch from your LMS")
    return saved


async def _jwks(platform: dict) -> dict:
    uri = platform.get("jwks_url")
    if not uri or not str(uri).startswith("https://"):
        raise HTTPException(503, "Registered LMS has no valid HTTPS JWKS URL")
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            response = await client.get(uri)
            response.raise_for_status()
            result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Could not retrieve LMS signing keys") from exc
    if not isinstance(result, dict) or not isinstance(result.get("keys"), list):
        raise HTTPException(502, "LMS JWKS response is invalid")
    return result


@router.get("/login")
async def initiate_login(
    iss: str,
    login_hint: str,
    target_link_uri: str,
    client_id: str | None = None,
    lti_message_hint: str | None = None,
    lti_deployment_id: str | None = None,
):
    """OIDC third-party initiated login endpoint used by LTI 1.3 platforms."""
    platform = _find_platform(iss, client_id)
    client_id = platform["client_id"]
    if target_link_uri not in platform.get("target_link_uris", []):
        raise HTTPException(400, "Target link URI is not registered")
    auth_url = platform.get("authorization_url", "")
    auth_parts = urlsplit(auth_url)
    if auth_parts.scheme != "https" or not auth_parts.netloc or auth_parts.fragment:
        raise HTTPException(503, "Registered LMS has no valid HTTPS authorization URL")

    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    redirect_uri = get_settings().lti_redirect_uri.rstrip("/")
    params = {
        "scope": "openid",
        "response_type": "id_token",
        "response_mode": "form_post",
        "prompt": "none",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "login_hint": login_hint,
        "state": state,
        "nonce": nonce,
    }
    if lti_message_hint:
        params["lti_message_hint"] = lti_message_hint
    if lti_deployment_id:
        if lti_deployment_id not in platform["deployment_ids"]:
            raise HTTPException(401, "LTI deployment is not registered")
        params["lti_deployment_id"] = lti_deployment_id

    query = dict(parse_qsl(auth_parts.query, keep_blank_values=True))
    query.update(params)
    auth_redirect = urlunsplit(auth_parts._replace(query=urlencode(query)))
    response = RedirectResponse(auth_redirect, status_code=302)
    response.set_cookie(
        STATE_COOKIE, _transaction_token(state, nonce, platform, target_link_uri, lti_deployment_id),
        max_age=TRANSACTION_TTL, httponly=True,
        secure=True, samesite="none", path="/api/lti",
    )
    return response


@router.post("/login")
async def initiate_login_form(
    iss: str = Form(...),
    login_hint: str = Form(...),
    target_link_uri: str = Form(...),
    client_id: str | None = Form(None),
    lti_message_hint: str | None = Form(None),
    lti_deployment_id: str | None = Form(None),
):
    """Handle the form-encoded login initiation sent by Moodle."""
    return await initiate_login(
        iss=iss,
        login_hint=login_hint,
        target_link_uri=target_link_uri,
        client_id=client_id,
        lti_message_hint=lti_message_hint,
        lti_deployment_id=lti_deployment_id,
    )


@router.post("/launch")
async def launch(
    request: Request,
    id_token: str = Form(...),
    state: str = Form(...),
):
    """Validate the platform's signed LTI resource-link launch and start app session."""
    transaction = _validate_transaction(state, request.cookies.get(STATE_COOKIE))
    issuer, client_id = transaction["platform_issuer"], transaction["client_id"]
    platform = _find_platform(issuer, client_id)
    try:
        header = jwt.get_unverified_header(id_token)
    except JWTError as exc:
        raise HTTPException(400, "Malformed LTI launch token") from exc

    kid = header.get("kid")
    if not kid or header.get("alg") not in ("RS256", "RS384", "RS512"):
        raise HTTPException(401, "Unsupported LMS signing key")
    jwks = await _jwks(platform)
    key = next((item for item in jwks["keys"] if isinstance(item, dict)
                and item.get("kid") == kid and item.get("kty") == "RSA"), None)
    if not key:
        raise HTTPException(401, "LMS signing key was not found")

    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=[header["alg"]],
            audience=client_id,
            issuer=issuer,
            options={"verify_at_hash": False, "require_exp": True, "require_iat": True,
                     "require_iss": True, "require_aud": True, "require_sub": True},
        )
    except JWTError as exc:
        raise HTTPException(401, "LTI launch signature or claims are invalid") from exc

    audience = claims.get("aud")
    if not ((isinstance(audience, str) and audience == client_id) or
            (isinstance(audience, list) and audience and client_id in audience
             and all(isinstance(item, str) and item for item in audience))):
        raise HTTPException(401, "LTI launch audience is invalid")
    if ((isinstance(audience, list) and len(audience) > 1) or "azp" in claims) and claims.get("azp") != client_id:
        raise HTTPException(401, "LTI authorized party did not match")
    issued, expires = claims["iat"], claims["exp"]
    if (type(issued) not in (int, float) or type(expires) not in (int, float)
            or issued > time.time() + 60 or issued >= expires):
        raise HTTPException(401, "LTI launch timestamps are invalid")
    if not secrets.compare_digest(str(claims.get("nonce", "")), transaction["nonce"]):
        raise HTTPException(401, "LTI launch nonce did not match")
    if claims.get(LTI_MESSAGE) != "LtiResourceLinkRequest" or claims.get(LTI_VERSION) != "1.3.0":
        raise HTTPException(400, "Only LTI 1.3 resource-link launches are supported")
    if (claims.get(LTI_TARGET) != transaction["target"]
            or claims.get(LTI_TARGET) not in platform.get("target_link_uris", [])):
        raise HTTPException(401, "LTI target link URI is not registered")
    deployment = claims.get(LTI_DEPLOYMENT)
    configured_deployments = platform.get("deployment_ids", [])
    if (not isinstance(deployment, str) or deployment not in configured_deployments
            or (transaction.get("deployment_hint") and deployment != transaction["deployment_hint"])):
        raise HTTPException(401, "LTI deployment is not registered")
    resource = claims.get(RESOURCE_LINK)
    roles = claims.get(LTI_ROLES)
    if not isinstance(resource, dict) or not isinstance(resource.get("id"), str) or not resource["id"]:
        raise HTTPException(400, "LTI resource link ID is required")
    if not isinstance(roles, list) or not all(isinstance(role, str) and role for role in roles):
        raise HTTPException(400, "LTI roles must be an array of role URIs")

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(400, "Anonymous LTI launches are not supported")
    # Consume atomically after signature/claim checks, before provisioning a user.
    if _transactions.pop(state, 0) <= time.time():
        raise HTTPException(400, "LTI login expired or was already used; relaunch from your LMS")
    tenant_key = hashlib.sha256(f"{issuer}|{deployment}|{subject}".encode()).hexdigest()[:32]
    username = f"lti_{tenant_key}"
    email = str(claims.get("email") or "")[:200]
    display_name = str(claims.get("name") or claims.get("given_name") or "")[:200]

    db: Session = SessionLocal()
    try:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, hashed_password=None, plan="pro", email=email, full_name=display_name)
            db.add(user)
            db.commit()
        elif email and not user.email:
            user.email = email
            db.commit()
    finally:
        db.close()

    context_claim = claims.get(LTI_CONTEXT)
    context_id = context_claim.get("id", "") if isinstance(context_claim, dict) else ""
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": username,
            "lti": True,
            "iss": issuer,
            "deployment_id": deployment,
            "context_id": context_id,
            "roles": claims.get(LTI_ROLES, []),
            "exp": int(time.time()) + 8 * 60 * 60,
        },
        settings.secret_key,
        algorithm=settings.algorithm,
    )
    frontend_url = get_settings().lti_frontend_url.rstrip("/")
    response = RedirectResponse(f"{frontend_url}/#lti_token={token}", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.delete_cookie(STATE_COOKIE, path="/api/lti", secure=True, httponly=True, samesite="none")
    return response


@router.get("/config")
async def lti_configuration():
    """Machine-readable setup values for LMS administrators; never exposes secrets."""
    base = get_settings().lti_redirect_uri.rstrip("/")
    return {
        "version": "1.3.0",
        "initiate_login_uri": f"{base.rsplit('/api/lti/launch', 1)[0]}/api/lti/login",
        "target_link_uri": base,
        "redirect_uris": [base],
        "message_types": ["LtiResourceLinkRequest"],
        "note": "This endpoint shows tool URLs only. Register the LMS in LTI_PLATFORM_CONFIG before launch.",
    }
