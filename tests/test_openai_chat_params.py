"""gpt-4o 종료(2027-01-14) 대비: 모델 세대가 바뀌어도 OpenAI 호출 인자가 맞아야 한다."""
import ast
from pathlib import Path

import pytest

import news_engine
from news_engine import openai_chat_params

ROOT = Path(__file__).resolve().parent.parent


def test_gpt4_keeps_existing_params():
    assert openai_chat_params('gpt-4o', max_tokens=400, temperature=0.0) == {
        'max_tokens': 400, 'temperature': 0.0}


@pytest.mark.parametrize('model', ['gpt-6-luna', 'gpt-5.6-sol'])
def test_newer_models_use_completion_tokens_without_reasoning(model):
    assert openai_chat_params(model, max_tokens=400, temperature=0.2) == {
        'max_completion_tokens': 400, 'reasoning_effort': 'none'}


def test_omitted_limit_stays_omitted():
    assert openai_chat_params('gpt-4o') == {}
    assert openai_chat_params('gpt-6-luna', temperature=0.0) == {'reasoning_effort': 'none'}


@pytest.mark.parametrize('name', [
    'news_engine.py', 'rag_search.py', 'trend_analyzer.py', 'auto_intel_report.py'])
def test_openai_calls_go_through_helper(name):
    """OpenAI 호출에 temperature·max_tokens를 직접 쓰면 새 모델에서 실패할 수 있다."""
    tree = ast.parse((ROOT / name).read_text(encoding='utf-8'))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and ast.unparse(n.func).endswith('chat.completions.create')]
    assert calls
    for call in calls:
        kwargs = {k.arg: ast.unparse(k.value) for k in call.keywords if k.arg}
        if kwargs['model'] == 'PERPLEXITY_MODEL_DEFAULT':
            continue
        assert not {'temperature', 'max_tokens'} & kwargs.keys(), f'{name}:{call.lineno}'


def test_analysis_works_with_next_model(monkeypatch):
    """기사 분석 경로가 새 모델 인자로 호출되는지 확인한다."""
    sent = {}

    class Completions:
        def create(self, **kwargs):
            sent.update(kwargs)
            raise RuntimeError('api key')  # 인자만 확인하고 끝낸다

    class Client:
        class chat:
            completions = Completions()

    monkeypatch.setattr(news_engine, 'OPENAI_MODEL_DEFAULT', 'gpt-6-luna')
    monkeypatch.setattr(news_engine, '_MODEL_FALLBACK_ORDER', ['openai'])
    monkeypatch.setattr(news_engine, 'get_ai_client', lambda name: Client)
    news_engine.analyze_news_with_ai({'title': 't', 'link': 'l', 'content': '본문 ' * 100}, ai_model='openai')
    assert sent['model'] == 'gpt-6-luna'
    assert sent['max_completion_tokens'] == 4096
    assert sent['reasoning_effort'] == 'none'
    assert 'temperature' not in sent and 'max_tokens' not in sent
