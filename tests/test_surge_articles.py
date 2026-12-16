"""급등 분석은 급등을 셀 때 쓴 기사만 근거로 쓴다 (2026-12-16 시험 보고서에서 무관한 기사 발견)."""
import json
import types

import auto_intel_report as air
import rag_search


def _art(title, **kw):
    return {'title': title, 'source': 's', 'published': '2026-12-16', 'link': 'u', 'analysis_result': title,
            'extracted_keywords': json.dumps(kw)}


NEWS = [_art('원웹 위성', related_companies=['원웹']), _art('스마트농업 표준화 시사점', related_companies=['보령']),
        _art('원웹 주파수', key_technologies=['원웹'])]


def test_surge_uses_only_articles_that_name_it(monkeypatch):
    seen = {}
    monkeypatch.setattr(rag_search, 'embed_unprocessed_articles', lambda **k: 0)
    monkeypatch.setattr(rag_search, 'answer_with_rag',
                        lambda q, articles=None, **k: seen.update(a=articles) or {'answer': 'x'})
    state = air.make_state()
    state.update(news_current=NEWS, surges=[{'name': '원웹'}])
    air.node_rag_retrieve(state)
    assert [a['title'] for a in seen['a']] == ['원웹 위성', '원웹 주파수']


def _client(prompts, fail=False):
    def create(messages, **k):
        prompts.append(messages[-1]['content'])
        if fail:
            raise RuntimeError('boom')
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content='답'))])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def test_given_articles_skip_search(monkeypatch):
    def no_search(*a, **k):
        raise AssertionError('검색하면 안 된다')
    for f in ('embed_unprocessed_articles', 'search_similar_articles', '_keyword_search_articles'):
        monkeypatch.setattr(rag_search, f, no_search)
    prompts = []
    monkeypatch.setattr(rag_search, 'get_openai_client', lambda: _client(prompts))
    out = rag_search.answer_with_rag('q', articles=NEWS[:1])
    assert out['answer'] == '답' and '원웹 위성' in prompts[0] and '스마트농업' not in prompts[0]
    assert rag_search.answer_with_rag('q', articles=[])['sources'] == []


def test_search_path_still_works_and_failure_keeps_sources(monkeypatch):
    hit = {**NEWS[0], 'id': 1, 'similarity': .9}
    monkeypatch.setattr(rag_search, 'embed_unprocessed_articles', lambda **k: 0)
    monkeypatch.setattr(rag_search, 'search_similar_articles', lambda *a, **k: [hit])
    monkeypatch.setattr(rag_search, '_keyword_search_articles', lambda *a, **k: [dict(hit)])
    monkeypatch.setattr(rag_search, 'get_openai_client', lambda: _client([], fail=True))
    out = rag_search.answer_with_rag('q')
    assert len(out['sources']) == 1 and '오류' in out['answer']


def test_cut_at_line():
    assert air._cut_at_line('가나\n다라마바', 4) == '가나'
    assert air._cut_at_line('가나\n다라', 5) == '가나\n다라'
    assert air._cut_at_line('가나다라마', 3) == '가나다…'


def test_error_text_never_reaches_the_report(monkeypatch):
    monkeypatch.setattr(rag_search, 'embed_unprocessed_articles', lambda **k: 0)
    monkeypatch.setattr(rag_search, 'get_openai_client', lambda: _client([], fail=True))
    state = air.make_state()
    state.update(news_current=NEWS, surges=[{'name': '원웹'}])
    air.node_rag_retrieve(state)
    assert state['rag_context']['원웹']['answer'] == ''
