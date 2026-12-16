"""주간·월간 보고서 지시문에 수치·근거 기사 규칙이 실제로 들어가는지 확인한다."""
import pytest

import trend_analyzer as ta


@pytest.mark.parametrize('period', ['weekly', 'monthly'])
def test_prompt_contains_figure_rules(monkeypatch, period):
    seen = {}
    monkeypatch.setattr(ta, 'get_all_units', lambda: [{'id': 1}])
    monkeypatch.setattr(ta, '_run_dual_ai_analysis', lambda initial_prompt, **k: seen.update(p=initial_prompt) or {})
    getattr(ta, f'analyze_{period}_trends')([{'source': 's', 'title': '6G', 'link': 'u', 'unit_id': 1,
                                              'collected_at': '2026-12-16 09:00', 'analysis_result': 'a'}])
    assert ta.FIGURE_RULES in seen['p']
