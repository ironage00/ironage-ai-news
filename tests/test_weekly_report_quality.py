"""주간 리포트 품질: 저장된 분석의 금액 오류, 유료 보도자료·주식 기사, 문서에 남는 마크다운 기호."""
import datetime
import json
from unittest.mock import MagicMock

import auto_intel_report as air
import mail_quality as mq
import news_engine as ne
import trend_analyzer as ta

NOW = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def _row(title, analysis="", content="", keywords='{"related_companies": ["엔비디아"]}', when=NOW):
    return {"title": title, "link": title, "source": "s", "content": content, "unit_id": 1,
            "analysis_result": analysis, "extracted_keywords": keywords, "collected_at": when}


BAD = _row("Nvidia deal", "ㅇ 엔비디아가 **15억 달러**를 투자함.", "Nvidia will invest $15 billion.")


def test_load_fixes_stored_amounts_and_drops_unfit_articles(monkeypatch):
    rows = [BAD, _row("6G Market Size Report 2026-2031"), _row("키워드 없음", keywords=None),
            _row("지난주", when="2020-01-01 09:00")]
    monkeypatch.setattr(air, "load_news_from_db", lambda **k: rows)
    state = air.node_load_data(air.make_state())
    assert [a["title"] for a in state["news_current"]] == ["Nvidia deal", "지난주"]
    assert [a["title"] for a in state["news_prev"]] == ["지난주"]
    assert "150억 달러" in state["news_current"][0]["analysis_result"]
    assert "15억 달러" in BAD["analysis_result"]  # 불러온 원본은 바꾸지 않는다


def test_weekly_and_monthly_results_are_corrected(monkeypatch):
    reply = {"key_issues": [{"title": "투자", "article_count": 3, "description": ["ㅇ **15억 달러** 투자\nㅇ \"다음\""],
                             "related_articles": ["Nvidia deal"]}], "outlook": ["ㅇ 8달러 요금제"]}
    monkeypatch.setattr(ta, "get_all_units", lambda: [{"id": 1}])
    monkeypatch.setattr(ta, "_run_dual_ai_analysis", lambda **k: json.loads(json.dumps(reply)))
    monkeypatch.setattr(ta, "track_issue_continuity", lambda *a, **k: [])
    saved = []
    monkeypatch.setattr(ta, "save_standardization_gaps", lambda issues, **k: saved.append(issues))
    korean = _row("요금", content="월 8달러 요금제. An $8 billion fund.")
    for analyze in (ta.analyze_weekly_trends, ta.analyze_monthly_trends):
        out = analyze([BAD, korean])
        issue = out["key_issues"][0]
        assert issue["description"] == ["ㅇ 150억 달러 투자\nㅇ \"다음\""]
        assert issue["article_count"] == 3 and issue["related_articles"] == ["Nvidia deal"]
        assert out["outlook"] == ["ㅇ 8달러 요금제"]
        assert out["title_link_map"]["Nvidia deal"] == "Nvidia deal"
    assert "150억" in saved[0][0]["description"][0]


def test_amount_in_another_article_is_not_touched():
    other = _row("Other", content="A $1.5 billion plan")  # 15억 달러가 맞는 기사
    assert mq.fix_report({"a": "15억 달러"}, [BAD, other]) == {"a": "15억 달러"}


def test_surge_section_has_no_markdown_marks(monkeypatch):
    docs = MagicMock()
    monkeypatch.setattr(ne, "get_google_docs_service", lambda: (docs, None))
    state = air.make_state()
    state.update(doc_id="d", news_current=[BAD], surge_narrative="ㅇ **엔비디아** 15억 달러",
                 surges=[{"name": "엔비디아", "node_type": "company", "pct_change": 1.0, "prev_count": 1, "curr_count": 2}],
                 rag_context={"엔비디아": {"answer": "## 요약\n### 🌐 국제기구\n#### ITU-T\n"
                              "ㅇ 5G #1 [(출처, 2026-12-14)](https://a.b/c_(d)?x=1)\n\n\n\nㅇ 끝 [표준]"}})
    air.node_append_to_doc(state)
    assert not state["errors"]
    text = docs.documents().batchUpdate.call_args.kwargs["body"]["requests"][0]["insertText"]["text"]
    assert "ㅇ 엔비디아 150억 달러" in text
    assert "요약\n🌐 국제기구\nITU-T\nㅇ 5G #1 (출처, 2026-12-14)\n\nㅇ 끝 [표준]" in text
    assert not any(mark in text for mark in ("##", "**", "](", "https://"))
