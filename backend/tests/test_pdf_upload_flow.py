"""HTTP upload -> authenticated processing WebSocket -> in-memory PDF content.

Model calls are stubbed; PDF extraction and upload/consent transport are real.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_pdf_extraction import make_pdf, ROWS, settings


@pytest.mark.parametrize("allow_cloud", [False, True])
def test_upload_ws_and_original_content(tmp_path, monkeypatch, allow_cloud):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    from fastapi.testclient import TestClient
    from core import config, usage, pdf_extraction
    from core.auth import get_current_user
    from core.session_store import session_store
    from agents import orchestrator
    from routers import document
    from main import create_app

    config.get_settings.cache_clear()
    cfg = settings(tmp_path, llamaparse_enabled=True, llama_cloud_api_key="test-only")
    monkeypatch.setattr(document, "get_settings", lambda: cfg)
    monkeypatch.setattr(orchestrator, "get_settings", lambda: cfg)
    monkeypatch.setattr(usage, "count_today", lambda *a: 0)
    monkeypatch.setattr(usage, "log_usage", lambda *a, **k: None)
    monkeypatch.setattr(document, "network_quota_error", lambda *a: None)
    user = {"username": "pdf-test@example.invalid", "plan": "pro"}
    monkeypatch.setattr(document, "resolve_ws_user", lambda token: user if token == "test-token" else None)
    cloud_calls = []

    async def cloud(content, numbers, config):
        cloud_calls.append(numbers)
        return {2: "Friday at 10:30. Bring notebook and pen."}

    async def analyse(text, client):
        return [text], None, None, {"overview": "Test document", "key_points": [], "topics": []}

    async def suggestions(*args):
        return ["What time is the meeting?"]

    monkeypatch.setattr(pdf_extraction, "parse_cloud_pages", cloud)
    monkeypatch.setattr(orchestrator, "analyse_one", analyse)
    monkeypatch.setattr(orchestrator, "AsyncOpenAI", lambda **kwargs: object())
    monkeypatch.setattr(orchestrator, "generate_suggested_questions", suggestions)
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    content = make_pdf({"rows": ROWS}, {"text": "Friday at 10:30. Bring notebook and pen."}, scanned=(2,))
    data = {"allow_cloud_parsing": "true"} if allow_cloud else {}  # old clients omit it
    response = client.post("/api/document/upload", files={"files": ("mixed.pdf", content, "application/pdf")}, data=data)
    assert response.status_code == 200, response.text
    sid = response.json()["session_id"]
    assert session_store.get(sid).allow_cloud_parsing is allow_cloud
    try:
        with client.websocket_connect(f"/api/document/process/{sid}", subprotocols=["bearer", "test-token"]) as ws:
            ws.send_bytes(content)
            messages = []
            for _ in range(10):
                message = ws.receive_json()
                messages.append(message)
                if message["stage"] in {"ready", "error"}:
                    break
        assert messages[-1]["stage"] == "ready", messages
        assert messages[-1]["documents"][0]["filename"] == "mixed.pdf"
        result = client.get(f"/api/document/{sid}/content", params={"filename": "mixed.pdf"})
        assert result.status_code == 200
        assert "| Notebooks | 12 | 144.50 |" in result.json()["content"]
        assert "10:30" in result.json()["content"]
        assert not session_store.get(sid).documents[0].is_tabular  # long PDFs keep full-document retrieval
        assert cloud_calls == ([[2]] if allow_cloud else [])
    finally:
        session_store.delete(sid)
        config.get_settings.cache_clear()


def test_capability_is_false_by_default_and_does_not_expose_key(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    from fastapi.testclient import TestClient
    from main import create_app
    from routers import document
    monkeypatch.setattr(document, "get_settings", lambda: settings(tmp_path))
    response = TestClient(create_app()).get("/api/document/parsing-capabilities")
    assert response.json() == {"cloud_pdf_available": False}
