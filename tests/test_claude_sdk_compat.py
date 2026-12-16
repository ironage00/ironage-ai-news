"""Claude 폴백 호출이 설치된 anthropic SDK와 맞는지 검증한다.

2026-12-14: SDK 2.x(API 버전 2026-10-21)가 messages.create에서 temperature를
없앴는데 코드가 계속 넘겨, OpenAI가 막힌 날 Claude 폴백이 전부 TypeError로
실패했다. 네트워크 호출 없이 실제 SDK 시그니처에 인자를 대조해 같은 일을 막는다.
"""
import ast
import inspect
import types
from pathlib import Path

import pytest
from anthropic import Anthropic

import news_engine

_SOURCE = Path(news_engine.__file__)
_CREATE_SIGNATURE = inspect.signature(Anthropic(api_key='test').messages.create)

_ANALYSIS = (
    "### **1. 주요 내용 요약**\nㅇ " + "과기정통부가 6G 주파수 계획을 발표함. " * 5
    + "\n### **2. 시사점 및 전망**\nㅇ " + "국내 표준화 논의에 영향을 줄 것으로 판단됨. " * 5
)


def _claude_calls():
    tree = ast.parse(_SOURCE.read_text(encoding='utf-8'))
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith('.messages.create')
    ]


def _article():
    return {'title': '6G 주파수 계획', 'link': 'https://example.com/1', 'content': '본문 ' * 100}


def _fake_claude(calls, text=_ANALYSIS):
    """실제 SDK 시그니처로 인자를 검사하는 가짜 클라이언트."""
    def create(**kwargs):
        _CREATE_SIGNATURE.bind(**kwargs)  # 맞지 않으면 SDK와 같은 TypeError
        calls.append(kwargs)
        return types.SimpleNamespace(
            content=[types.SimpleNamespace(type='text', text=text)],
            usage=types.SimpleNamespace(input_tokens=1, output_tokens=1),
            stop_reason='end_turn',
        )
    return types.SimpleNamespace(messages=types.SimpleNamespace(create=create))


def _failing_openai(calls, error):
    def create(**kwargs):
        calls.append(kwargs)
        raise error
    return types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []
    monkeypatch.setattr(news_engine.time, 'sleep', recorded.append)
    return recorded


def _use_clients(monkeypatch, **clients):
    # 이 파일의 시험은 'openai 실패 → claude' 순서를 전제로 한다
    monkeypatch.setitem(news_engine.CONFIG, 'analysis_ai_model', '')
    monkeypatch.setattr(news_engine, '_MODEL_FALLBACK_ORDER', ['openai', 'claude', 'gemini', 'perplexity'])
    monkeypatch.setattr(news_engine, 'get_ai_client', clients.__getitem__)


def test_every_claude_call_matches_sdk_signature():
    calls = _claude_calls()
    assert len(calls) >= 5  # 탐색이 깨져 빈 목록으로 통과하는 것을 방지
    for node in calls:
        names = [kw.arg for kw in node.keywords]
        assert None not in names, f"{node.lineno}행: **kwargs는 정적으로 검사할 수 없음"
        try:
            _CREATE_SIGNATURE.bind(**dict.fromkeys(names))
        except TypeError as e:
            pytest.fail(f"news_engine.py:{node.lineno} messages.create 인자 오류: {e}")


def test_analysis_falls_back_from_openai_to_claude(monkeypatch, sleeps):
    claude_calls = []
    _use_clients(
        monkeypatch,
        openai=_failing_openai([], RuntimeError('authentication failed')),
        claude=_fake_claude(claude_calls),
    )
    item = _article()
    result = news_engine.analyze_news_with_ai(item, ai_model='openai')
    assert '주요 내용 요약' in result
    assert item['ai_model'] == 'claude'
    assert len(claude_calls) == 1


def test_selection_works_with_claude(monkeypatch):
    raw = '{"selections": [{"index": 0, "score": 5, "reason": "x"}]}'
    _use_clients(monkeypatch, claude=_fake_claude([], raw))
    out = news_engine.ai_select_articles([{'title': '기사1'}], ai_model='claude', target_count=5)
    assert [it['index'] for it in out] == [0]


class _StatusError(Exception):
    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = status_code


@pytest.mark.parametrize('error', [
    TypeError("Messages.create() got an unexpected keyword argument 'temperature'"),
    _StatusError('max_tokens: exceeds the limit', 400),
    _StatusError('model not found', 404),
])
def test_permanent_call_error_moves_on_without_retry(monkeypatch, sleeps, error):
    openai_calls = []
    _use_clients(monkeypatch, openai=_failing_openai(openai_calls, error), claude=_fake_claude([]))
    item = _article()
    news_engine.analyze_news_with_ai(item, ai_model='openai')
    assert item['ai_model'] == 'claude'
    assert len(openai_calls) == 1
    assert sleeps == []


@pytest.mark.parametrize('error', [
    _StatusError('server error', 500),
    _StatusError('too many requests', 429),
    TypeError("'NoneType' object is not subscriptable"),  # 빈 응답 등 일시적 원인 가능
])
def test_transient_error_is_still_retried(monkeypatch, sleeps, error):
    openai_calls = []
    _use_clients(monkeypatch, openai=_failing_openai(openai_calls, error), claude=_fake_claude([]))
    news_engine.analyze_news_with_ai(_article(), ai_model='openai')
    assert len(openai_calls) == 3
