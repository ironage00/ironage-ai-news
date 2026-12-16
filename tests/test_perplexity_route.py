"""OpenAI 대화 요청과 임베딩은 Perplexity로 간다. 기사 등급 분석은 Gemini가 맡는다."""
import base64
import math
from types import SimpleNamespace

import pytest

import news_engine as ne
import rag_search


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setitem(ne.CONFIG, 'perplexity_api_key', 'pplx-test-key-000')
    monkeypatch.setitem(ne.CONFIG, 'openai_api_key', 'sk-test-key-00000')
    monkeypatch.setattr(ne, '_clients_cache', {})


def _response(status, values=()):
    data = [{'index': i, 'embedding': base64.b64encode(bytes(v)).decode()} for i, v in enumerate(values)]
    return SimpleNamespace(status_code=status, text='err', json=lambda: {'data': data[::-1]})


def test_embedding_goes_to_perplexity(monkeypatch, keys):
    sent, replies = [], [_response(429), _response(200, [(3, 4), (253, 4)])]
    monkeypatch.setattr(rag_search.time, 'sleep', lambda s: None)
    monkeypatch.setattr(rag_search.requests, 'post', lambda url, **kw: sent.append((url, kw['json'])) or replies.pop(0))
    assert rag_search._embed_texts(['가', ' '], 'query') == [[0.6, 0.8], [-0.6, 0.8]]
    assert sent[-1] == (rag_search.EMBEDDING_URL, {
        'model': rag_search.EMBEDDING_MODEL, 'input_type': 'query', 'input': ['가', '.']})


def test_embedding_splits_requests_and_reports_errors(monkeypatch, keys):
    sizes = []

    def post(url, json, **kw):
        sizes.append(len(json['input']))
        return _response(200, [(1, 0)] * len(json['input']))

    monkeypatch.setattr(rag_search.requests, 'post', post)
    vectors = rag_search._embed_texts(['t'] * 250)
    assert sizes == [100, 100, 50] and len(vectors) == 250 and math.isclose(vectors[0][0], 1)
    monkeypatch.setattr(rag_search.requests, 'post', lambda *a, **kw: _response(401))
    with pytest.raises(RuntimeError, match='401'):
        rag_search._embed_texts(['t'])


def test_chat_goes_to_perplexity(monkeypatch, keys):
    monkeypatch.setattr(ne, 'OPENAI_VIA_PERPLEXITY', True)
    assert str(ne.get_openai_client().base_url).rstrip('/') == ne.PERPLEXITY_ORCHESTRATOR_URL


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
