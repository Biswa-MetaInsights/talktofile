"""Daily-cap bypasses: fresh guests, re-run processing sockets, uncapped dictation,
plus the URL endpoint's SSRF/size handling and the per-document text cap.

Uses a throwaway SQLite database; OpenAI calls are stubbed.
"""

import asyncio
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    from core import config, usage
    from core.db import Base
    from models import db_models  # noqa: F401  (register tables)

    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(usage, "SessionLocal", sessionmaker(bind=engine))
    real_get_settings = config.get_settings
    real_get_settings.cache_clear()
    cfg = config.Settings(
        openai_api_key="test-only", _env_file=None,
        guest_network_daily_uploads=3, network_daily_uploads=5,
        guest_network_daily_questions=3, network_daily_questions=5,
        guest_network_daily_transcriptions=2, free_daily_transcriptions=2,
        max_document_chars=10_000,
    )
    monkeypatch.setattr(config, "get_settings", lambda: cfg)
    for mod in ("routers.document", "routers.tools", "agents.orchestrator"):
        module = __import__(mod, fromlist=["x"])
        monkeypatch.setattr(module, "get_settings", lambda: cfg)
    yield cfg
    real_get_settings.cache_clear()


def guest(n):
    return {"username": f"guest_{n:012d}", "plan": "free", "is_guest": True}


# ── per-network caps ──────────────────────────────────────────────────────────

def test_client_key_is_stable_and_never_the_raw_ip(env):
    from core.usage import client_key_for_host
    key = client_key_for_host("203.0.113.9")
    assert key == client_key_for_host("203.0.113.9")
    assert key != client_key_for_host("203.0.113.10")
    assert "203.0.113.9" not in key and len(key) == 32
    assert client_key_for_host(None) == ""


def test_fresh_guests_cannot_reset_the_network_quota(env):
    from core.usage import log_usage, network_quota_error
    net = "a" * 32
    for i in range(3):  # three different guest accounts, one network
        assert network_quota_error(guest(i), "upload", net) is None
        log_usage(guest(i)["username"], "upload", client_key=net, is_guest=True)
    message = network_quota_error(guest(99), "upload", net)  # a brand-new guest
    assert message and "Sign in" in message
    # Another network is unaffected; registered users aren't held to the guest cap…
    assert network_quota_error(guest(100), "upload", "b" * 32) is None
    member = {"username": "member", "plan": "pro", "is_guest": False}
    assert network_quota_error(member, "upload", net) is None
    # …but the overall network cap applies to everyone.
    for i in range(2):
        log_usage(f"member{i}", "upload", client_key=net)
    assert network_quota_error(member, "upload", net)


def test_no_client_key_skips_network_check(env):
    from core.usage import network_quota_error
    assert network_quota_error(guest(1), "question", "") is None


# ── HTTP endpoints ────────────────────────────────────────────────────────────

def make_client(user):
    from fastapi.testclient import TestClient
    from core.auth import get_current_user
    from main import create_app
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_upload_endpoint_enforces_network_cap_across_guests(env):
    codes = []
    for i in range(4):
        client = make_client(guest(i))
        r = client.post("/api/document/upload", files={"files": ("a.txt", b"hello world " * 20, "text/plain")})
        codes.append(r.status_code)
    assert codes == [200, 200, 200, 429]


def test_transcribe_is_capped_before_calling_whisper(env, monkeypatch):
    from routers import tools
    calls = []

    class FakeTranscriptions:
        async def create(self, **kw):
            calls.append(kw)
            return type("R", (), {"text": "hi"})()

    class FakeClient:
        def __init__(self, **kw):
            self.audio = type("A", (), {"transcriptions": FakeTranscriptions()})()

    monkeypatch.setattr(tools, "AsyncOpenAI", FakeClient)
    client = make_client(guest(1))
    codes = [client.post("/api/tools/transcribe", files={"audio": ("a.webm", b"\x1a" * 50, "audio/webm")}).status_code
             for _ in range(3)]
    assert codes == [200, 200, 429]
    assert len(calls) == 2


def test_url_endpoint_refuses_internal_and_oversize(env, monkeypatch):
    from core import url_fetch
    from core.url_fetch import ResponseTooLargeError

    async def resolve(host, port):
        return {"internal.example": ["10.0.0.8"]}.get(host, ["93.184.216.34"])

    monkeypatch.setattr(url_fetch, "_resolve", resolve)
    client = make_client({"username": "member", "plan": "pro", "is_guest": False})
    for url in ("http://127.0.0.1:9099/api/health", "http://internal.example/", "http://169.254.169.254/"):
        r = client.post("/api/document/url", json={"url": url})
        assert r.status_code == 400, (url, r.text)
        assert "private or internal" in r.json()["detail"] or "standard web ports" in r.json()["detail"]

    seen = {}

    async def too_big(url, *, max_bytes, **kw):
        seen["max_bytes"] = max_bytes
        raise ResponseTooLargeError("too large")

    monkeypatch.setattr(url_fetch, "fetch_public_url", too_big)
    r = client.post("/api/document/url", json={"url": "https://example.com/huge"})
    assert r.status_code == 413
    assert seen["max_bytes"] == env.pro_max_file_size_mb * 1024 * 1024


# ── processing socket runs once per upload ────────────────────────────────────

def _stub_pipeline(monkeypatch):
    from agents import orchestrator
    runs = []

    async def analyse(text, client):
        runs.append(len(text))
        return [text], None, None, {"overview": "x", "key_points": [], "topics": []}

    async def questions(*a):
        return ["Q?"]

    async def detect(text):
        return "en", 1.0

    monkeypatch.setattr(orchestrator, "analyse_one", analyse)
    monkeypatch.setattr(orchestrator, "detect_only", detect)
    monkeypatch.setattr(orchestrator, "AsyncOpenAI", lambda **kw: object())
    monkeypatch.setattr(orchestrator, "generate_suggested_questions", questions)
    return runs


def _connect(client, sid):
    return client.websocket_connect(f"/api/document/process/{sid}", subprotocols=["bearer", "tok"])


def test_processing_socket_cannot_be_replayed(env, monkeypatch):
    from routers import document
    from core.session_store import session_store
    from starlette.websockets import WebSocketDisconnect
    user = {"username": "member", "plan": "pro", "is_guest": False}
    monkeypatch.setattr(document, "resolve_ws_user", lambda t: user)
    runs = _stub_pipeline(monkeypatch)
    client = make_client(user)
    body = b"The notice period is ninety days. " * 10
    sid = client.post("/api/document/upload", files={"files": ("a.txt", body, "text/plain")}).json()["session_id"]
    try:
        with _connect(client, sid) as ws:
            ws.send_bytes(body)
            while ws.receive_json()["stage"] not in ("ready", "error"):
                pass
        assert len(runs) == 1
        with pytest.raises(WebSocketDisconnect) as closed:
            with _connect(client, sid) as ws:
                ws.send_bytes(body)
                ws.receive_json()
        assert closed.value.code == 4000
        assert len(runs) == 1  # the paid pipeline did not run again
    finally:
        session_store.delete(sid)


def test_dropped_socket_before_bytes_can_retry(env, monkeypatch):
    from routers import document
    from core.session_store import session_store
    user = {"username": "member", "plan": "pro", "is_guest": False}
    monkeypatch.setattr(document, "resolve_ws_user", lambda t: user)
    runs = _stub_pipeline(monkeypatch)
    client = make_client(user)
    body = b"Some readable text for the test. " * 10
    sid = client.post("/api/document/upload", files={"files": ("a.txt", body, "text/plain")}).json()["session_id"]
    try:
        with _connect(client, sid):
            pass  # disconnect before sending the file
        with _connect(client, sid) as ws:
            ws.send_bytes(body)
            stages = []
            while not stages or stages[-1] not in ("ready", "error"):
                stages.append(ws.receive_json()["stage"])
        assert stages[-1] == "ready" and len(runs) == 1
    finally:
        session_store.delete(sid)


# ── per-document text cap ─────────────────────────────────────────────────────

def test_long_documents_are_truncated_before_embedding(env, monkeypatch):
    from agents import orchestrator
    from core.session_store import DocumentSession
    runs = _stub_pipeline(monkeypatch)
    session = DocumentSession(session_id="s", username="u")
    events = []

    async def progress(stage, message):
        events.append(message)

    asyncio.run(orchestrator.run_pipeline(session, [("long.txt", b"word " * 5000)], progress))
    assert runs == [10_000]
    assert session.documents[0].truncated is True
    assert len(session.documents[0].raw_text) == 10_000
    assert any("only the first 10,000 characters" in m for m in events)
