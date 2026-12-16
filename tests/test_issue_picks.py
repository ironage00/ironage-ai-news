"""메일 '오늘의 이슈' 저장 — 포털 홈이 같은 목록을 같은 순서로 읽는다."""
from news_engine import DailyIssuePick, get_db_session, save_issue_picks


def _saved(day):
    with get_db_session() as s:
        return [(r.rank, r.article_id) for r in
                s.query(DailyIssuePick).filter_by(run_date=day).order_by(DailyIssuePick.rank)]


def test_saves_in_order_and_replaces_same_day():
    assert save_issue_picks([{'article_id': 7}, {'title': '번호 없음'}, {'article_id': 3}, {'article_id': 7}], '2099-01-01') == 2
    assert _saved('2099-01-01') == [(1, 7), (2, 3)]
    save_issue_picks([{'article_id': 9}], '2099-01-01')
    assert _saved('2099-01-01') == [(1, 9)]


def test_empty_result_keeps_previous_list():
    save_issue_picks([{'article_id': 5}], '2099-01-02')
    assert save_issue_picks([], '2099-01-02') == 0
    assert _saved('2099-01-02') == [(1, 5)]
