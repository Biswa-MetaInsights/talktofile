"""Podcast evidence comes from extracted text, never an invented summary."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.podcast_agent import _build_context
from core.session_store import DocumentData


def test_original_text_replaces_unsupported_generated_summary():
    doc = DocumentData(filename='syllabus.pdf', raw_text='Assessments include quizzes and case studies.',
                       chunks=['Assessments include quizzes and case studies.'],
                       summary={'overview': 'The course teaches Moodle and Canvas.'})
    context = _build_context([doc])
    assert 'quizzes and case studies' in context
    assert 'Moodle' not in context and 'Canvas' not in context


def test_chunk_fallback_preserves_ocr_text():
    doc = DocumentData(filename='scan.pdf', chunks=['OCR: Verification code SCAN-7429.'])
    assert 'SCAN-7429' in _build_context([doc])


def test_long_source_is_bounded_and_includes_later_facts():
    doc = DocumentData(filename='long.txt', raw_text='FIRST ' + 'x' * 20000 + ' LAST')
    context = _build_context([doc])
    assert 'FIRST' in context and 'LAST' in context and len(context) < 12100
