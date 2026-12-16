"""관리자 화면의 AI 모델 선택지가 엔진이 알아듣는 이름이어야 한다 (2026-12-16).

'gpt-4o' 같은 모델명을 넘기면 오류 없이 예비 모델로 실행돼 선택이 무시됐다.
"""
import ast
from pathlib import Path

from news_engine import _MODEL_FALLBACK_ORDER

SOURCE = (Path(__file__).parents[1] / 'main_app.py').read_text(encoding='utf-8')


def test_model_choices_are_engine_names():
    choices = next(ast.literal_eval(n.value) for n in ast.parse(SOURCE).body
                   if isinstance(n, ast.Assign) and n.targets[0].id == 'AI_MODEL_CHOICES')
    assert set(choices) == set(_MODEL_FALLBACK_ORDER)


def test_both_model_boxes_use_the_shared_choices():
    assert SOURCE.count('list(AI_MODEL_CHOICES)') == 2
