"""Usage analytics + daily caps — records lightweight events (uploads, questions).

Safe to call from WebSocket handlers (opens its own short-lived session) and
`log_usage` never raises into the caller: analytics must not break the product.

Two layers of daily caps protect the OpenAI bill:

* per account (`count_today` by username) — the plan limits shown to users;
* per network (`network_quota_error` by client key) — stops the per-account
  caps being bypassed by minting fresh guest accounts or throwaway sign-ups.

The client key is an HMAC of the client IP under the app's SECRET_KEY,
truncated to 32 hex chars: enough to group requests from one network, without
storing the IP itself.
"""

import hashlib
import hmac
from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import Request
from sqlalchemy import select, func

from core.db import SessionLocal


def client_key_for_host(host: Optional[str]) -> str:
    """Keyed, non-reversible identifier for a client IP ("" when unknown)."""
    if not host:
        return ""
    from core.config import get_settings
    secret = get_settings().secret_key.encode("utf-8")
    return hmac.new(secret, host.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def get_client_key(request: Request) -> str:
    """FastAPI dependency: the client key for an HTTP request.

    Relies on uvicorn's proxy-headers handling (see backend/Dockerfile) so that
    behind Caddy `request.client.host` is the real visitor, not the proxy.
    """
    return client_key_for_host(request.client.host if request.client else None)


def ws_client_key(websocket) -> str:
    """The client key for a WebSocket connection."""
    client = getattr(websocket, "client", None)
    return client_key_for_host(client.host if client else None)


def _since():
    return datetime.now(timezone.utc) - timedelta(hours=24)


def count_today(username: str, event_type: str) -> int:
    """How many of this event the user has logged in the last 24h (rolling)."""
    from models.db_models import UsageEvent
    db = SessionLocal()
    try:
        return db.scalar(
            select(func.count(UsageEvent.id)).where(
                UsageEvent.username == username,
                UsageEvent.event_type == event_type,
                UsageEvent.created_at >= _since(),
            )
        ) or 0
    finally:
        db.close()


def count_today_for_client(client_key: str, event_type: str, guests_only: bool = False) -> int:
    """How many of this event came from one network in the last 24h (rolling)."""
    from models.db_models import UsageEvent
    db = SessionLocal()
    try:
        conditions = [
            UsageEvent.client_key == client_key,
            UsageEvent.event_type == event_type,
            UsageEvent.created_at >= _since(),
        ]
        if guests_only:
            conditions.append(UsageEvent.is_guest.is_(True))
        return db.scalar(select(func.count(UsageEvent.id)).where(*conditions)) or 0
    finally:
        db.close()


def network_quota_error(current_user: dict, event_type: str, client_key: str) -> Optional[str]:
    """Return a user-facing message if this network has used up today's quota, else None.

    Guests are checked against the (tighter) guest-network cap; everyone is
    checked against the overall network cap. No client key → no network check.
    """
    if not client_key:
        return None
    from core.config import get_settings
    settings = get_settings()
    is_guest = bool(current_user.get("is_guest"))

    if is_guest:
        limit = settings.network_daily_limit(event_type, guests_only=True)
        if limit is not None and count_today_for_client(client_key, event_type, guests_only=True) >= limit:
            return (
                "Guest usage from your network has reached today's limit. "
                "Sign in or create a free account to keep going."
            )

    limit = settings.network_daily_limit(event_type, guests_only=False)
    if limit is not None and count_today_for_client(client_key, event_type) >= limit:
        return "Today's usage limit for your network has been reached. Please try again tomorrow."
    return None


def log_usage(
    username: str,
    event_type: str,
    detail: str = "",
    user_id: Optional[int] = None,
    client_key: str = "",
    is_guest: bool = False,
) -> None:
    from models.db_models import UsageEvent
    db = SessionLocal()
    try:
        db.add(UsageEvent(
            username=username or "",
            event_type=event_type,
            detail=(detail or "")[:255],
            user_id=user_id,
            client_key=client_key or "",
            is_guest=bool(is_guest),
        ))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()
