"""실행 로그는 공개 저장소에서 누구나 볼 수 있다 — 문서 링크·이메일 주소를 쓰지 않는다."""
import ast
import pathlib

import pytest

import trend_analyzer as ta

ROOT = pathlib.Path(__file__).resolve().parent.parent
PRIVATE = {'doc_url', 'document_url', 'user_email', 'receivers', 'subscribers', 'actual_receivers'}
LOGGERS = {'log_info', 'log_warning', 'log_error', '_log'}


def _printed_names(node):
    """f-string 안에 값 그대로 찍히는 이름. len(x)와 조건(x if ... )의 검사는 제외한다."""
    if isinstance(node, ast.Call) and getattr(node.func, 'id', '') == 'len':
        return
    if isinstance(node, ast.IfExp):
        yield from _printed_names(node.body)
        yield from _printed_names(node.orelse)
        return
    if isinstance(node, ast.Name):
        yield node.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    for child in ast.iter_child_nodes(node):
        yield from _printed_names(child)


@pytest.mark.parametrize('name', ['news_engine.py', 'trend_analyzer.py', 'auto_intel_report.py'])
def test_logs_do_not_print_links_or_addresses(name):
    tree = ast.parse((ROOT / name).read_text(encoding='utf-8'))
    bad = [c.lineno for c in ast.walk(tree)
           if isinstance(c, ast.Call) and getattr(c.func, 'id', '') in LOGGERS
           for arg in c.args if PRIVATE & set(_printed_names(arg))]
    assert bad == []


def test_title_markup_is_removed_but_brackets_stay():
    src = [{'title': 'FCC: <b>6G</b> &amp; 7GHz', 'link': 'x'}, {'title': '<인터뷰> 표준'}, {'title': None}]
    assert [a['title'] for a in ta._with_clean_titles(src)] == ['FCC: 6G & 7GHz', '<인터뷰> 표준', '']
    assert src[0]['title'].startswith('FCC: <b>')
