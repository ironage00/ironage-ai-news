"""Decisions 판정은 기록만 하고, 실패해도 파이프라인을 막지 않아야 한다 (2026-12-16)."""
import pytest

import news_engine as ne


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv('PERPLEXITY_API_KEY', 'test')
    with ne.get_db_session() as s:
        s.query(ne.DecisionSample).delete()
        s.commit()


def _rows():
    with ne.get_db_session() as s:
        return {r.link: (r.stock, r.value, r.was_selected, r.phase26_score, r.impact_level, r.unit_id)
                for r in s.query(ne.DecisionSample).all()}


CACHE = {'a': {'title': 'A', 'impact_level': 'High'}, 'b': {'title': 'B'}}


def test_records_and_skips_failures(monkeypatch):
    def decide(item):
        if item['title'] == 'B':
            raise RuntimeError('429')
        return 0.1, 0.2, 2.5
    monkeypatch.setattr(ne, '_decide_article', decide)
    assert ne._persist_decision_samples(CACHE, {'selected_scores': {'a': 5}}, {'a': 3}) == 1
    assert _rows() == {'a': (0.1, 2.5, True, 5, 'High', 3)}
    assert CACHE == {'a': {'title': 'A', 'impact_level': 'High'}, 'b': {'title': 'B'}}  # 원본 불변


def test_no_key_or_no_time_makes_no_calls(monkeypatch):
    monkeypatch.setattr(ne, '_decide_article', lambda item: pytest.fail('호출하면 안 된다'))
    assert ne._persist_decision_samples(CACHE, {}, {}, time_limit=-1) == 0
    monkeypatch.delenv('PERPLEXITY_API_KEY')
    assert ne._persist_decision_samples(CACHE, {}, {}) == 0


def test_request_and_answer_shape(monkeypatch):
    sent = {}

    class Resp:
        def raise_for_status(self): pass

        def json(self):
            return {'answers': {'stock': {'noul': 0.9}, 'offtopic': {'noul': 0.1}, 'value': {'score': 1.2}}}

    def post(url, **kw):
        sent.update(url=url, **kw)
        return Resp()
    monkeypatch.setattr(ne.requests, 'post', post)
    assert ne._decide_article({'title': 'T', 'summary': None}) == (0.9, 0.1, 1.2)
    assert sent['url'].endswith('/v1/decisions') and sent['json']['state'] == {'title': 'T', 'summary': ''}


def test_report_counts():
    from scripts.eval_score_impact import _report_decisions
    out = []
    _report_decisions([(0.9, 0.1, 0.5, True, 'High'), (0.1, 0.9, 2.5, False, 'Low')], lambda x='': out.append(x))
    assert '| 투자 ≥ 0.8 | 1 | 1 | 1 |' in out and '| 무관 ≥ 0.8 | 1 | 0 | 0 |' in out
