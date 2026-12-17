"""단별 메일 점검(2026-12-17)에서 찾은 문제: 금액 단위·같은 소식 반복·유료 보도자료·문서의 ** 표시."""
import json

import pytest

import mail_quality as mq
import news_engine as ne


@pytest.mark.parametrize("source, wrong, right", [
    ("eyeing up to $15 billion in investment", "최대 15억 달러 규모", "최대 150억 달러 규모"),
    ("approves $8bn deal; $8 billion acquisition", "**8달러 규모 위성 사업자", "**80억 달러 규모 위성 사업자"),
    ("$19.6 billion on licences, $11.6 billion", "(19.6억 달러) 및 (11.6억 달러)", "(196억 달러) 및 (116억 달러)"),
    ("raises $11.55 billion", "**11.55억** 달러", "**115.5억** 달러"),
    ("a $1,200 billion plan", "1,200억 달러", "1조 2,000억 달러"),
    ("worth €3B", "3억 유로", "30억 유로"),
    ("USD 0.92 billion in 2025", "09억 2천만 달러", "9억 2천만 달러"),
])
def test_billion_amounts_are_corrected(source, wrong, right):
    assert mq.fix_amount_units(wrong, source) == right


@pytest.mark.parametrize("source, text", [
    ("$15 billion plan", "150억 달러"),
    ("$1.5 billion plan", "15억 달러"),
    ("$8 billion and another $800 million", "8억 달러 투자"),
    ("€225 million call, 9 billion total", "2억 2,500만 유로"),
    ("$2.5 billion and $2 billion", "1조 2억 달러, 2조 5천억 달러, 12억 달러"),
    ("a $8 fee on the $8 billion deal", "8달러 요금"),
    ("$5 billion", "5억 명, 5억 원, 5억 대"),
    ("한국 기사: 8억 달러를 투자", "8억 달러"),
    ("", "8억 달러"),
])
def test_correct_amounts_are_left_alone(source, text):
    assert mq.fix_amount_units(text, source) == text


def _article(n, title, bullets, companies=(), terms=(), countries=(), content=""):
    return {"title": title, "link": f"https://news.example/q{n}", "impact_level": "High", "content": content,
            "analysis_result": "### **1. 주요 내용 요약**\n" + "\n".join(f"ㅇ {b}" for b in bullets)
                               + "\n\n### **2. 시사점 및 전망**\nㅇ 전망",
            "extracted_keywords": json.dumps({
                "keywords": [{"term": t} for t in terms], "related_companies": list(companies),
                "target_countries": list(countries)}, ensure_ascii=False)}


EU = [
    _article(1, "Europe commits €225m to 6G", ["SNS JU는 **6G 연구개발에 2억 2,500만 유로를 투자**하기로 결정함."], ["SNS JU"], ["6G", "ISAC"], ["유럽연합"]),
    _article(2, "EU to start call", ["핵심 6G 연구 프로그램이 **총 2억 2,500만 유로 규모의 EU 자금 지원**을 발표함."], [], ["6G", "연구 공모"], ["유럽연합"]),
]
ROCKET = [
    _article(3, "FCC approves Rocket Lab's $8bn deal", ["로켓 랩의 **80억 달러 규모 위성 사업자 이리듐 인수 승인**을 발표함."], ["로켓 랩", "이리듐"], ["D2D"], ["미국"]),
    _article(4, "FCC clears Rocket Lab", ["**로켓 랩의 이리듐 인수 승인**을 발표함.", "로켓 랩의 80억 달러 규모 인수를 승인함."], ["로켓랩", "이리듐 커뮤니케이션즈"], ["위성통신"], ["미국"]),
]


def test_same_event_is_kept_once_in_rank_order():
    assert [a["title"] for a in mq.drop_same_event([ROCKET[0], EU[0], ROCKET[1], EU[1]])] == [ROCKET[0]["title"], EU[0]["title"]]


def test_same_round_amount_of_other_companies_is_not_the_same_event():
    other = _article(5, "Other", ["다른 회사가 80억 달러를 투자함."], ["인텔"], ["D2D", "위성통신"], ["미국"])
    assert len(mq.drop_same_event([ROCKET[0], other])) == 2


def test_same_company_other_news_is_kept():
    other = _article(6, "Rocket Lab launch", ["로켓 랩이 위성을 발사함."], ["로켓 랩"], ["D2D"], ["미국"])
    broken = {"title": "가", "link": "x", "analysis_result": None, "extracted_keywords": "[]"}
    assert len(mq.drop_same_event([ROCKET[0], other, broken, dict(broken)])) == 4


def test_paid_market_reports_are_excluded_from_unit_mail():
    ad = _article(7, "<b>Agentic AI</b> for Sustainability Operations Software | Global Market Outlook 2026-2031", ["시장 성장"])
    news = _article(8, "EU opens single market for telecoms in 2027", ["시장 통합"])
    assert mq.is_paid_market_report(ad)
    assert mq.is_paid_market_report({"title": "Agentic AI", "content": "This is a paid press release. Contact"})
    assert not mq.is_paid_market_report(news)
    items = [{"link": a["link"]} for a in (ad, news)]
    picked = ne._pick_unit_articles(items, {a["link"]: a for a in (ad, news)}, 3, "High", "단")
    assert [a["title"] for a in picked] == [news["title"]]


def test_split_bold_uses_utf16_positions():
    plain, spans = mq.split_bold("📌 가 **나다** 라 **마**\n깨진 ** 표시")
    assert plain == "📌 가 나다 라 마\n깨진  표시"
    raw = plain.encode("utf-16-le")
    assert [raw[s * 2:e * 2].decode("utf-16-le") for s, e in spans] == ["나다", "마"]


def test_google_doc_shows_bold_instead_of_asterisks(monkeypatch):
    from unittest.mock import MagicMock
    docs, drive = MagicMock(), MagicMock()
    drive.files().create().execute.return_value = {"id": "doc"}
    monkeypatch.setattr(ne, "get_google_docs_service", lambda: (docs, drive))
    monkeypatch.setattr(ne, "_get_or_create_subfolder", lambda *a: "folder")
    article = {**ROCKET[0], "source": "출처", "published": "2026-12-17", "tta_action_item": "**검토** 필요"}
    assert ne.generate_google_doc_report([article], "x", "단")[0]
    text, bold = " ", set()  # 문서 위치는 1부터 시작
    for call in docs.documents().batchUpdate.call_args_list:
        for request in call.kwargs["body"]["requests"]:
            if "insertText" in request:
                insert = request["insertText"]
                at = insert["location"]["index"] * 2
                raw = text.encode("utf-16-le")
                assert at == len(raw)
                text += insert["text"]
            elif "bold" in request.get("updateTextStyle", {}).get("fields", "") and request["updateTextStyle"]["textStyle"]["bold"]:
                span = request["updateTextStyle"]["range"]
                bold.add(text.encode("utf-16-le")[span["startIndex"] * 2:span["endIndex"] * 2].decode("utf-16-le"))
    assert "**" not in text
    assert "80억 달러 규모 위성 사업자 이리듐 인수 승인" in bold
    assert f"© {ne._now_kst().year} TTA" in text
