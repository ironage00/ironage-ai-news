"""OpenAI 대화 요청은 Perplexity로, 임베딩은 OpenAI로 간다. 기사 등급 분석은 Gemini가 맡는다."""
import pytest

import news_engine as ne


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setitem(ne.CONFIG, 'perplexity_api_key', 'pplx-test-key-000')
    monkeypatch.setitem(ne.CONFIG, 'openai_api_key', 'sk-test-key-00000')
    monkeypatch.setattr(ne, '_clients_cache', {})


def test_chat_goes_to_perplexity_and_embedding_stays(monkeypatch, keys):
    monkeypatch.setattr(ne, 'OPENAI_VIA_PERPLEXITY', True)
    assert str(ne.get_openai_client().base_url).rstrip('/') == ne.PERPLEXITY_ORCHESTRATOR_URL
    assert 'api.openai.com' in str(ne.get_openai_embedding_client().base_url)


def test_switch_off_returns_to_openai(monkeypatch, keys):
    monkeypatch.setattr(ne, 'OPENAI_VIA_PERPLEXITY', False)
    assert 'api.openai.com' in str(ne.get_openai_client().base_url)


@pytest.mark.parametrize('asked, expected', [
    (None, ['gemini', 'perplexity', 'claude', 'openai']),
    ('openai', ['gemini', 'perplexity', 'claude', 'openai']),
    ('claude', ['claude', 'gemini', 'perplexity', 'openai'])])
def test_article_analysis_order(monkeypatch, asked, expected):
    used = []

    def client(name):
        used.append(name)
        raise RuntimeError('invalid api key')

    monkeypatch.setitem(ne.CONFIG, 'ai_model', 'openai')
    monkeypatch.setattr(ne, 'get_ai_client', client)
    monkeypatch.setattr(ne.time, 'sleep', lambda s: None)
    ne.analyze_news_with_ai({'title': 't', 'link': 'l', 'content': '본문 ' * 100}, ai_model=asked, max_retries=1)
    assert list(dict.fromkeys(used)) == expected
