"""/tools/extract: schema validation, quote verification, both providers (model calls stubbed)."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TEXT = "[Page 1]\nInvoice INV-2041\nSupplier: Acme BV\nTotal due: EUR 1.250,00\nDue date 30 January 2027"
FIELDS = [{"name": "invoice_number", "type": "string", "description": "Invoice number"},
          {"name": "total", "type": "number", "description": "Total due"},
          {"name": "iban", "type": "string", "description": "Supplier IBAN"}]
MODEL_JSON = {"invoice_number": {"value": "INV-2041", "quote": "Invoice  INV-2041"},
              "total": {"value": 1250.0, "quote": "Total due: EUR 9.999,00"},  # hallucinated quote
              "iban": {"value": None, "quote": None},
              "injected": {"value": "x", "quote": "x"}}


def settings(**kw):
    base = dict(openai_api_key="test", anthropic_api_key="", extract_provider="openai",
                extract_openai_model="gpt-4o-mini", extract_anthropic_model="claude-haiku-5-5",
                extract_max_chars=60000)
    base.update(kw)
    return SimpleNamespace(**base)


def test_validate_fields_rejects_bad_input():
    from agents.extract_agent import validate_fields
    for bad in ([], [{"name": "Bad Name"}], [{"name": "a", "type": "image"}],
                [{"name": "a"}, {"name": "a"}], [{"name": f"f{i}"} for i in range(31)]):
        with pytest.raises(ValueError):
            validate_fields(bad)


def test_verify_marks_only_quotes_found_in_text():
    from agents.extract_agent import verify, validate_fields
    out = verify(validate_fields(FIELDS), MODEL_JSON, TEXT)
    assert out["invoice_number"] == {"value": "INV-2041", "quote": "Invoice  INV-2041", "verified": True}
    assert out["total"]["verified"] is False
    assert out["iban"] == {"value": None, "quote": None, "verified": False}
    assert "injected" not in out


def test_anthropic_provider(monkeypatch):
    from agents import extract_agent

    def handler(request):
        body = json.loads(request.content)
        assert request.headers["x-api-key"] == "ak" and body["model"] == "claude-haiku-5-5"
        assert "<document>" in body["messages"][0]["content"]
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Here:\n" + json.dumps(MODEL_JSON)}],
                                         "usage": {"input_tokens": 120, "output_tokens": 40}})

    real = httpx.AsyncClient
    monkeypatch.setattr(extract_agent.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    result = asyncio.run(extract_agent.extract_fields(FIELDS, TEXT, settings(anthropic_api_key="ak"), "anthropic"))
    assert result["provider"] == "anthropic" and result["usage"]["input_tokens"] == 120
    assert result["fields"]["invoice_number"]["verified"] is True


def test_anthropic_unconfigured_and_openai_default(monkeypatch):
    from agents import extract_agent
    with pytest.raises(extract_agent.ExtractError):
        asyncio.run(extract_agent.extract_fields(FIELDS, TEXT, settings(), "anthropic"))

    class FakeOpenAI:
        def __init__(self, api_key):
            async def create(**kw):
                assert kw["model"] == "gpt-4o-mini" and kw["response_format"] == {"type": "json_object"}
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(MODEL_JSON)))],
                                       usage=SimpleNamespace(prompt_tokens=100, completion_tokens=30))
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    monkeypatch.setattr(extract_agent, "AsyncOpenAI", FakeOpenAI)
    result = asyncio.run(extract_agent.extract_fields(FIELDS, TEXT, settings()))
    assert result["model"] == "gpt-4o-mini" and result["truncated"] is False


def test_endpoint(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.auth import get_current_user
    from core.session_store import DocumentData, session_store
    from routers import tools
    from agents import extract_agent

    async def fake_extract(fields, text, cfg, provider=None):
        return {"fields": extract_agent.verify(fields, MODEL_JSON, text), "provider": "openai",
                "model": "gpt-4o-mini", "usage": {}, "truncated": False}

    monkeypatch.setattr(extract_agent, "extract_fields", fake_extract)
    monkeypatch.setattr(tools, "count_today", lambda *a: 0)
    monkeypatch.setattr(tools, "log_usage", lambda *a, **k: None)
    monkeypatch.setattr(tools, "get_settings", lambda: SimpleNamespace(
        daily_question_limit=lambda plan: 300, extract_provider="openai"))

    app = FastAPI()
    app.include_router(tools.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"username": "svc", "plan": "pro"}
    session = session_store.create("svc")
    session.documents = [DocumentData(filename="inv.pdf", raw_text=TEXT)]
    session.ready = True
    http = TestClient(app)
    r = http.post(f"/api/tools/extract/{session.session_id}", json={"fields": FIELDS})
    assert r.status_code == 200, r.text
    assert r.json()["fields"]["invoice_number"]["verified"] is True and r.json()["filename"] == "inv.pdf"
    assert http.post(f"/api/tools/extract/{session.session_id}", json={"fields": [{"name": "BAD"}]}).status_code == 422
    assert http.post("/api/tools/extract/nope", json={"fields": FIELDS}).status_code == 404
    session_store.delete(session.session_id)
