"""일일 동향 메일의 포털 칸(시안 E, 2026-12-14): 오늘의 이슈 제목과 포털 링크."""
import email

import pytest

import mail_portal
import news_engine


def _article(title, level="Medium"):
    return {"title": title, "link": "https://news.example/1", "source": "출처", "published": "2026-12-14 05:00",
            "impact_level": level, "analysis_result": "1. 주요 내용 요약\nㅇ 사실\n2. 시사점 및 전망\nㅇ 전망"}


def test_issue_articles_keep_order_skip_blank_and_duplicates():
    titles = ["가", "", "가", "나 &amp; 다", None, "라", "마", "바", "사"]
    assert [a["title"] for a in mail_portal.issue_articles([{"title": t} for t in titles])] == ["가", "나 &amp; 다", "라", "마", "바"]


def test_links(monkeypatch):
    monkeypatch.setenv("TTA_PORTAL_URL", "https://portal.example")
    assert mail_portal.portal_link() == "https://portal.example/"
    assert mail_portal.portal_link("weekly") == "https://portal.example/?page=weekly"
    assert mail_portal.portal_link(article_id=30427) == "https://portal.example/?article=30427"


def test_issue_title_opens_portal_article(monkeypatch):
    monkeypatch.setenv("TTA_PORTAL_URL", "https://portal.example")
    assert mail_portal.issue_link({"article_id": 5, "link": "https://news.example/5"}) == "https://portal.example/?article=5"
    assert mail_portal.issue_link({"article_id": None, "link": "https://news.example/5"}) == "https://news.example/5"
    assert mail_portal.issue_link({"link": "javascript:alert(1)"}) == "https://portal.example/"
    out = mail_portal.portal_strip_html([{"title": "기사", "article_id": 5}])
    assert 'href="https://portal.example/?article=5"' in out and "page=qa&amp;q=" not in out


def test_titles_drop_tags_and_escape_the_rest():
    out = mail_portal.portal_strip_html([{"title": "New <b>ITU</b> &lt;b&gt;6G&lt;/b&gt; R&D <3 \"기사\""}])
    assert "New ITU 6G R&amp;D &lt;3 &quot;기사&quot;" in out
    assert "&lt;b&gt;" not in out


def test_one_line_title():
    assert mail_portal._one_line("6G가 판도 바꾼다 [사이언...") == "6G가 판도 바꾼다"
    assert mail_portal._one_line("[단독] 짧은 제목") == "[단독] 짧은 제목"
    assert mail_portal._one_line("가" * 40) == "가" * 35 + "…"
    assert mail_portal._one_line("a" * 70) == "a" * 70


def test_strip_without_articles_has_no_issue_heading():
    out = mail_portal.portal_strip_html([])
    assert "오늘의 이슈" not in out and "포털 열기" in out


def _rank(article):
    return {"Critical": 2, "High": 1}.get(article["impact_level"], 0)


def test_pick_issues_takes_top_of_every_unit_then_fills():
    by_unit = {
        1: [_article("가1", "Critical"), _article("가2", "Critical"), _article("가3", "Critical")],
        2: [_article("가1", "Critical"), _article("나2", "High")],  # 다른 단과 같은 기사 → 그 단의 다음 기사
        3: [],
        4: [_article("다1", "High")],
    }
    picked = [a["title"] for a in mail_portal.pick_issues(by_unit, _rank, lambda a, b: False, limit=4)]
    assert picked == ["가1", "가2", "나2", "다1"]


def test_pick_issues_drops_same_event():
    by_unit = {1: [_article("FCC 투표", "High")], 2: [_article("FCC, 투표", "High"), _article("다른 소식", "High")]}
    same = lambda a, b: a.startswith("FCC") and b.startswith("FCC")
    assert [a["title"] for a in mail_portal.pick_issues(by_unit, _rank, same)] == ["FCC 투표", "다른 소식"]


@pytest.fixture
def sent(monkeypatch):
    box = []

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *e): return False
        def starttls(self): pass
        def login(self, *a): pass

        def sendmail(self, sender, receivers, message):
            box.append(email.message_from_string(message))
            return {}

    monkeypatch.setattr(news_engine.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(news_engine, "SENDER_EMAIL", "sender@example.com")
    monkeypatch.setattr(news_engine, "GMAIL_PASSWORD", "x")
    for name in ("DISABLE_EMAIL", "SHADOW_RECEIVERS", "TTA_PORTAL_URL"):
        monkeypatch.delenv(name, raising=False)
    return box


def test_newsletter_adds_portal_box_and_keeps_existing_layout(sent):
    articles = [_article("낮은 기사", "Low"), _article("중요한 기사", "Critical")]
    assert news_engine.send_gmail_report("보고서", articles, "https://docs.example/d", [], receivers=["a@tta.or.kr"]) is True
    parts = {p.get_content_type(): p for p in sent[0].walk()}
    body = parts["text/html"].get_payload(decode=True).decode("utf-8")
    issues = body[body.index("오늘의 이슈</td>"):body.index('class="doc-link-section"')]
    assert issues.index("중요한 기사") < issues.index("낮은 기사")
    assert body.index("<h1>") < body.index("포털 열기") < body.index("https://docs.example/d")
    for kept in ('class="doc-link-button"', 'class="news-header"'):
        assert kept in body  # 기존 메일 형식은 그대로
    assert "INTELLIGENCE BRIEF" not in body and "분야별 분포" not in body  # 핵심 브리프 칸은 뺐다(2026-12-14)
    assert "a%40tta.or.kr" not in body and "a@tta.or.kr" not in body  # 수신자 주소를 링크에 넣지 않는다
    assert f"cid:{mail_portal.LOGO_CID}" in body
    assert parts["image/png"]["Content-ID"] == f"<{mail_portal.LOGO_CID}>"


def test_newsletter_uses_issues_from_all_units(sent):
    assert news_engine.send_gmail_report("보고서", [_article("전파단 기사")], None, [], receivers=["a@tta.or.kr"],
                                         portal_issues=[_article("타 단 기사", "Critical")]) is True
    html_part = next(p for p in sent[0].walk() if p.get_content_type() == "text/html")
    body = html_part.get_payload(decode=True).decode("utf-8")
    issues = body[body.index("오늘의 이슈</td>"):body.index('class="doc-link-section"')]
    assert "타 단 기사" in issues and "전파단 기사" not in issues


def test_pick_issues_keeps_one_article_per_quoted_event_name():
    by_unit = {1: [{"title": "'6G 비전 페스트 2026' 폐막…AI·통신 융합 기술 공개", "n": 3}],
               2: [{"title": "‘6G 비전 페스트 2026’ 폐막…정부 6G 연구개발 성과 첫 공개", "n": 2}],
               3: [{"title": "‘피지컬 AI’에 꽂힌 K-ICT", "n": 1}], 4: [{"title": "'피지컬 AI' 국제표준 착수", "n": 0}]}
    picked = mail_portal.pick_issues(by_unit, lambda a: a["n"], lambda a, b: False)
    assert [a["n"] for a in picked] == [3, 1, 0]
