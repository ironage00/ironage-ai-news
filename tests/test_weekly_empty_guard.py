"""AI 분석이 실패한 빈 주간 리포트가 구독자에게 나가면 안 된다 (2026-12-16)."""
import json
import types

import pytest

import auto_intel_report as air
import trend_analyzer as ta


def _client(replies, used):
    def create(**kw):
        used.append(kw.get('max_completion_tokens') or kw.get('max_tokens'))
        msg = types.SimpleNamespace(content=replies.pop(0))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


GOOD = json.dumps({'key_issues': [{'title': 'A'}]})


@pytest.mark.parametrize('first', ['{"key_issues": [{"ti', '{"key_issues": []}', None])
def test_bad_answer_is_retried_with_more_room(monkeypatch, first):
    used = []
    client = _client([first, GOOD], used)
    monkeypatch.setattr(ta, 'get_openai_client', lambda: client)
    assert ta._run_dual_ai_analysis('p', None, 's', 'v', max_tokens_initial=100)['key_issues']
    assert used == [100, 200]


def test_two_failures_give_empty(monkeypatch):
    client = _client(['x', 'y'], [])
    monkeypatch.setattr(ta, 'get_openai_client', lambda: client)
    assert ta._run_dual_ai_analysis('p', None, 's', 'v') == {}


@pytest.mark.parametrize('period', ['weekly', 'monthly'])
def test_empty_analysis_makes_no_document_and_no_mail(monkeypatch, period):
    alerts = []
    monkeypatch.setattr(air, '_ops_alert', lambda title, *a, **k: alerts.append(title))
    monkeypatch.setattr(ta, f'analyze_{period}_trends', lambda articles: {'key_issues': [], 'statistics': {}})
    monkeypatch.setattr(ta, 'generate_trend_report_doc', lambda *a, **k: pytest.fail('문서를 만들면 안 된다'))
    monkeypatch.setattr(ta, 'send_trend_report_email', lambda *a, **k: pytest.fail('메일을 보내면 안 된다'))
    state = air.make_state(period=period)
    state['news_current'] = [{'title': 't'}]
    state = air.node_send_report(air.node_build_report(state))
    assert not state['doc_url'] and not state['email_sent'] and len(alerts) == 1
