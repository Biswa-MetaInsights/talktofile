"""Questions are hidden unless original-file evidence and answerability checks pass."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.analyst_agent import (
    _supported_candidates, generate_suggested_questions,
    generate_followup_questions, generate_multi_doc_questions,
)

SYLLABUS = (
    'The course examines how learning management systems support student engagement '
    'and accessible learning. Assessments include quizzes and case studies.'
)


def candidate(question='What assessments does the course include?', answer='Quizzes and case studies.',
              quote='Assessments include quizzes and case studies.', source='doc-1'):
    return {'question': question, 'answer': answer, 'evidence': [{'source_id': source, 'quote': quote}]}


def client_with(*results):
    calls = []
    queue = list(results)

    async def create(**kwargs):
        calls.append(kwargs)
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        content = result if isinstance(result, str) else json.dumps(result)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), calls


def run(coro):
    return asyncio.run(coro)


def test_legacy_questions_without_evidence_are_hidden():
    client, calls = client_with({'questions': ['Which LMS platforms will be covered?']})
    assert run(generate_suggested_questions(SYLLABUS, client)) == []
    assert len(calls) == 1


def test_fabricated_quote_is_rejected_before_review():
    data = {'questions': [candidate(quote='The course uses Moodle and Canvas.')]}
    client, calls = client_with(data)
    assert run(generate_suggested_questions(SYLLABUS, client)) == []
    assert len(calls) == 1


def test_quotes_cannot_be_attributed_to_a_missing_file():
    assert _supported_candidates(json.dumps({'questions': [candidate(source='doc-9')]}), {'doc-1': SYLLABUS}, 4) == []


def test_topic_mention_is_not_treated_as_an_answer():
    unsupported = candidate(
        question='How does the course define student engagement in LMS?',
        answer='It uses participation metrics.',
        quote='The course examines how learning management systems support student engagement and accessible learning.',
    )
    client, calls = client_with({'questions': [unsupported, candidate()]}, {'approved_indices': [1]})
    assert run(generate_suggested_questions(SYLLABUS, client)) == ['What assessments does the course include?']
    assert len(calls) == 2
    assert 'Topic overlap alone is insufficient' in calls[1]['messages'][0]['content']


def test_review_failure_hides_candidates_instead_of_showing_unverified_questions():
    client, _ = client_with({'questions': [candidate()]}, RuntimeError('unavailable'))
    assert run(generate_suggested_questions(SYLLABUS, client)) == []


def test_malformed_review_fails_closed():
    client, _ = client_with({'questions': [candidate()]}, 'not JSON')
    assert run(generate_suggested_questions(SYLLABUS, client)) == []


def test_boolean_or_out_of_range_approvals_do_not_approve_a_question():
    client, _ = client_with({'questions': [candidate()]}, {'approved_indices': [True, -1, 50, '0']})
    assert run(generate_suggested_questions(SYLLABUS, client)) == []


def test_duplicate_questions_and_whitespace_in_quotes():
    item = candidate(quote='Assessments include\n quizzes and case studies.')
    accepted = _supported_candidates(json.dumps({'questions': [item, item]}), {'doc-1': SYLLABUS}, 4)
    assert len(accepted) == 1


def test_followups_have_no_fallback_to_the_previous_answer():
    client, calls = client_with()
    assert run(generate_followup_questions('Which platform?', 'Try Moodle.', client)) == []
    assert calls == []


def test_followups_use_original_files_not_the_previous_answer_as_evidence():
    client, calls = client_with({'questions': [candidate(quote='The course uses Moodle.')]})
    assert run(generate_followup_questions('Which platform?', 'The course uses Moodle.', client,
               documents=[('syllabus.pdf', SYLLABUS)])) == []
    assert len(calls) == 1
    sent = json.loads(calls[0]['messages'][1]['content'])
    assert sent['documents'][0]['text'] == SYLLABUS
    assert 'Moodle' not in sent['documents'][0]['text']


def test_multi_file_questions_need_evidence_from_existing_files():
    item = candidate(question='What is the budget in the second file?', answer='EUR 12000.',
                     quote='The project budget is EUR 12000.', source='doc-2')
    client, calls = client_with({'questions': [item]}, {'approved_indices': [0]})
    result = run(generate_multi_doc_questions(
        [('syllabus.pdf', SYLLABUS), ('budget.txt', 'The project budget is EUR 12000.')], 'compare', client))
    assert result == [item['question']]
    assert json.loads(calls[0]['messages'][1]['content'])['documents'][1]['filename'] == 'budget.txt'


def test_empty_document_and_generation_failure_are_nonfatal():
    client, calls = client_with(RuntimeError('unavailable'))
    assert run(generate_suggested_questions('', client)) == []
    assert calls == []
    assert run(generate_suggested_questions(SYLLABUS, client)) == []


def test_chat_followups_receive_original_session_documents(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-only')
    from fastapi.testclient import TestClient
    from main import create_app
    from core import auth, usage
    from core.session_store import DocumentData, session_store
    from routers import chat

    user = {'username': 'grounding-qa', 'plan': 'pro', 'is_guest': False}
    session = session_store.create(user['username'])
    session.documents = [DocumentData(filename='syllabus.pdf', raw_text=SYLLABUS)]
    session.ready = True
    monkeypatch.setattr(auth, 'resolve_ws_user', lambda token: user)
    monkeypatch.setattr(usage, 'count_today', lambda *args: 0)
    monkeypatch.setattr(usage, 'network_quota_error', lambda *args: None)
    monkeypatch.setattr(usage, 'log_usage', lambda *args, **kwargs: None)

    async def safe(question):
        return True, ''

    async def answer(*args):
        yield 'The document does not name specific platforms.'

    async def sources(*args):
        return []

    received = []

    async def followups(question, answer, client, documents=None):
        received.append(documents)
        return ['What assessments does the course include?']

    monkeypatch.setattr(chat, 'guard_check', safe)
    monkeypatch.setattr(chat, 'AsyncOpenAI', lambda **kwargs: object())
    monkeypatch.setattr(chat, 'get_streaming_answer', answer)
    monkeypatch.setattr(chat, 'gather_sources', sources)
    monkeypatch.setattr(chat, 'generate_followup_questions', followups)
    try:
        client = TestClient(create_app())
        with client.websocket_connect(f'/api/chat/{session.session_id}', subprotocols=['bearer', 'test']) as ws:
            ws.send_json({'question': 'Which platforms does the course cover?'})
            messages = [ws.receive_json(), ws.receive_json(), ws.receive_json()]
        assert [m['type'] for m in messages] == ['token', 'done', 'followups']
        assert received == [[('syllabus.pdf', SYLLABUS)]]
    finally:
        session_store.delete(session.session_id)
