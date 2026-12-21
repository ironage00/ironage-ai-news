import news_engine as ne


def test_no_drops_no_lines():
    assert ne._summarize_dropped([]) == []


def test_drops_are_counted_by_reason_and_site():
    dropped = [
        ('본문 추출 실패', 'https://www.example.com/a', 'a'),
        ('본문 추출 실패', 'https://example.com/b', 'b'),
        ('본문 추출 실패', 'https://news.other.kr/c', 'c'),
        ('분석 결과 무효', 'https://x.com/d', 'd'),
    ]
    lines = ne._summarize_dropped(dropped)
    assert '4건' in lines[0] and '본문 추출 실패 3' in lines[0] and '분석 결과 무효 1' in lines[0]
    assert 'example.com 2' in lines[1] and 'news.other.kr 1' in lines[1]


def test_keyword_hit_lines_shows_busiest_keywords():
    lines = ne._keyword_hit_lines(['ai', '6g', '블록체인'], ['AI 칩 출시', 'AI와 6G', '새 AI 법'])
    assert lines == ['     키워드 3개 중 2개 적중: ai 3, 6g 1']
