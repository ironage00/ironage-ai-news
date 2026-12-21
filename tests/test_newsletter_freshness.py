"""메일 점검(2026-12-17)에서 찾은 문제: 지난 소식·외국어 제목·대괄호 문장·빠진 중요 기사."""
import datetime
import json
import uuid

import mail_portal
import news_engine as ne

TODAY = datetime.date(2026, 12, 17)


def _article(title, n=0, level="High", **keywords):
    return {"title": title, "link": f"https://news.example/{n}", "source": "출처", "published": "2026-12-17",
            "impact_level": level, "extracted_keywords": json.dumps(keywords, ensure_ascii=False)}


def test_old_event_is_old_news_but_unknown_date_is_not():
    assert ne.is_old_news(_article("위성 철수", event_date="2026-12-01"), TODAY)
    assert not ne.is_old_news(_article("어제 발표", event_date="2026-12-16"), TODAY)
    assert not ne.is_old_news(_article("내년 시행", event_date="2027-12-11"), TODAY)
    for unknown in ("", None, "YYYY-MM-DD", "12월 1일"):
        assert not ne.is_old_news(_article("날짜 모름", event_date=unknown), TODAY)
    for broken in (None, "{", "[]"):
        assert not ne.is_old_news({"title": "가", "extracted_keywords": broken}, TODAY)


def test_pick_issues_skips_old_news_unless_nothing_else():
    by_unit = {1: [{"title": "지난 소식", "n": 9}, {"title": "새 소식", "n": 1}], 2: [{"title": "지난 소식 둘", "n": 8}]}
    pick = lambda units: [a["title"] for a in mail_portal.pick_issues(
        units, lambda a: a["n"], lambda a, b: False, old=lambda a: a["title"].startswith("지난"))]
    assert pick(by_unit) == ["새 소식"]
    assert pick({2: by_unit[2]}) == ["지난 소식 둘"]


def _upsert(item, recent_titles=()):
    return ne._upsert_analyzed_article(item, unit_id=1, is_selected=False, ai_model="gemini", recent_titles=list(recent_titles))


def test_upsert_marks_articles_already_reported_on_an_earlier_day():
    link = f"https://news.example/{uuid.uuid4().hex}"
    item = lambda: {"title": f"제목 {link[-8:]}", "link": link, "content": "본문", "analysis_result": "분석"}
    first, again = item(), item()
    article_id = _upsert(first)
    _upsert(again)
    assert not ne.is_old_news(first) and not ne.is_old_news(again)  # 같은 날 다시 돌린 실행
    with ne.get_db_session() as s:
        s.query(ne.NewsArticle).filter_by(id=article_id).one().collected_at -= datetime.timedelta(days=1)
        s.commit()
    later = item()
    _upsert(later)
    assert ne.is_old_news(later)
    other_link = {**item(), "link": link + "-2"}
    assert _upsert(other_link, [(item()["title"], article_id)]) == article_id
    assert ne.is_old_news(other_link)


def test_foreign_title_is_shown_in_korean():
    greek = _article("6G με AI: Οι ΗΠΑ ...", title_ko="미국, 6G 새 주파수 개방")
    assert mail_portal.display_title(greek) == "미국, 6G 새 주파수 개방"
    assert mail_portal.display_title(_article("한국어 <b>6G</b> 제목", title_ko="다른 제목")) == "한국어 6G 제목"
    for useless in ("", None, "Still English"):
        assert mail_portal.display_title(_article("English title", title_ko=useless)) == "English title"
    assert mail_portal.display_title({"title": "English title", "extracted_keywords": "{"}) == "English title"
    assert "미국, 6G 새 주파수 개방" in mail_portal.portal_strip_html([greek])


def test_whole_line_brackets_are_removed_only():
    text = ("### **1. 주요 내용 요약**\nㅇ [국회에서 **정책 토론회**가 개최됨]\nㅇ [단독] 새 규격 공개됨\n"
            "ㅇ 본문 [참고] 문장\n- [링크 글자가 충분히 긴 경우](https://e.org)\n[JSON 형식]\n")
    out = ne._strip_line_brackets(text)
    assert "ㅇ 국회에서 **정책 토론회**가 개최됨\n" in out
    for kept in ("ㅇ [단독] 새 규격 공개됨", "ㅇ 본문 [참고] 문장", "- [링크 글자가 충분히 긴 경우](https://e.org)", "[JSON 형식]"):
        assert kept in out


def test_unit_pick_filters_and_preview_compares():
    items = [_article("6G 표준", 1), _article("낮은 기사", 2, level="Medium"), _article("AI 안전 규제", 3)]
    items[0]["extracted_keywords"] = json.dumps({"keywords": [{"term": "6G"}]})
    items[2]["extracted_keywords"] = json.dumps({"keywords": [{"term": "AI 규제"}]})
    cache = {a["link"]: a for a in items}
    current = ne._pick_unit_articles(items[:2], cache, 3, "High", "단")
    proposed = ne._pick_unit_articles(items, cache, 3, "High", "단")
    assert [a["title"] for a in current] == ["6G 표준"]
    assert {a["title"] for a in proposed} == {"6G 표준", "AI 안전 규제"}
    text = "\n".join(ne.extra_preview_lines({3: (current, proposed)}, {3: "AI융합표준단"}, "shadow"))
    assert "**AI융합표준단** 1건 → 2건" in text and "- ➕ AI 안전 규제" in text and "아직 반영 안 됨" in text
    assert ne.extra_preview_lines({}, {}, "off") == []


def test_extra_articles_go_into_mail_by_default():
    assert ne.CONFIG.get("newsletter_ai_extra", "shadow") == "active"


def _kw(article, *terms):
    article["extracted_keywords"] = json.dumps({"keywords": [{"term": t} for t in terms]}, ensure_ascii=False)
    return article


def test_extras_never_push_out_existing_articles():
    current = [_kw(_article(f"기존 {i}", i, level="High"), f"주제{i}") for i in range(3)]
    extras = [_kw(_article(f"보충 {i}", 100 + i, level="Critical"), f"보충주제{i}") for i in range(8)]
    out = ne._append_unit_extras(current, extras)
    assert out[:3] == current  # 등급이 높아도 기존 기사 앞으로 가지 않는다
    assert [a["title"] for a in out[3:]] == [f"보충 {i}" for i in range(5)]  # 최대 5건


def test_extras_fill_only_up_to_twenty_and_skip_same_topic():
    full = [_kw(_article(f"기존 {i}", i), f"주제{i}") for i in range(18)]
    extras = [_kw(_article("같은 주제", 200), "주제0"), _kw(_article("새 소식 1", 201), "새1"),
              _kw(_article("새 소식 2", 202), "새2"), _kw(_article("새 소식 3", 203), "새3")]
    out = ne._append_unit_extras(full, extras)
    assert len(out) == 20 and [a["title"] for a in out[18:]] == ["새 소식 1", "새 소식 2"]
    assert ne._append_unit_extras(full + full[:2], extras) == full + full[:2]
    assert ne._append_unit_extras(full, []) == full
