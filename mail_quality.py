"""단별 메일 기사 품질 점검: 금액 단위 오류·같은 소식 반복·유료 보도자료 (2026-12-17 메일 점검에서 확인)."""
from __future__ import annotations

import json
import re
from decimal import Decimal

_UNIT = {"trillion": 10**12, "tn": 10**12, "billion": 10**9, "bn": 10**9, "million": 10**6, "mn": 10**6, "m": 10**6}
_EN_AMOUNT = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)[ \- ]?(trillion|tn|billion|bn|million|mn|m)\b", re.IGNORECASE)
_EN_SHORT_B = re.compile(r"[$€£]\s?(\d[\d,]*(?:\.\d+)?)B\b")
_CURRENCY = r"(?:달러|유로|파운드)"
# 숫자 하나에 '억'만 붙었거나 단위가 아예 없는 외화 금액 ('1조 2억'·'2억 2,500만'의 일부는 제외)
_KO_SIMPLE = re.compile(rf"(?<![\d.,조억만])(?<![조억만]\s)(\d[\d,]*(?:\.\d+)?)(억)?(\**\s?{_CURRENCY})")
_KO_AMOUNT = re.compile(r"((?:\d[\d,]*(?:\.\d+)?\s?(?:조|억|만)\s?)+)(달러|유로|파운드|원|엔|위안)")
_LEADING_ZERO = re.compile(r"(?<![\d.,])0+(?=[1-9]\d*억)")

_MARKET_REPORT_TITLE = re.compile(
    r"\bmarket\b.*\b(?:outlook|size|share|report|analysis|forecasts?)\b.*20\d\d\s?[-–—]\s?20\d\d"
    r"|\b(?:outlook|size|share|report|analysis|forecasts?)\b.*\bmarket\b.*20\d\d\s?[-–—]\s?20\d\d", re.IGNORECASE)
_PAID_RELEASE = re.compile(
    r"this is a paid press release|has been added to ResearchAndMarkets\.com", re.IGNORECASE)


def _number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _korean_amount(value: Decimal) -> str:
    """15000000000 → '150억', 1200000000000 → '1조 2,000억'."""
    eok = value / 10**8
    jo, rest = divmod(eok, 10000)
    tail = f"{rest.normalize():,f}억" if rest else ""
    return " ".join(p for p in (f"{int(jo):,}조" if jo else "", tail) if p)


def fix_amount_units(analysis: str, source: str) -> str:
    """영어 기사의 billion(10억)을 '억'으로 옮기거나 단위를 빠뜨린 외화 금액을 바로잡는다.
    원문에 같은 숫자의 billion 이 있고, 적힌 금액이 원문 어디에도 없을 때만 고친다."""
    if not analysis:
        return analysis
    analysis = _LEADING_ZERO.sub("", analysis)
    source = source or ""
    amounts = [(_number(n), _UNIT[u.lower()]) for n, u in _EN_AMOUNT.findall(source)]
    amounts += [(_number(n), 10**9) for n in _EN_SHORT_B.findall(source)]
    billions = {n for n, unit in amounts if unit == 10**9}
    if not billions:
        return analysis
    stated = {n * unit for n, unit in amounts}

    def _fix(match):
        number, eok, currency = _number(match[1]), match[2], match[3]
        if number not in billions:
            return match[0]
        if eok:
            if number * 10**8 in stated or re.search(re.escape(match[1]) + r"억", source):
                return match[0]
        elif re.search(rf"[$€£]\s?{re.escape(match[1])}(?![\d.,]*\d|[ \- ]?(?:trillion|tn|billion|bn|million|mn|m|b)\b)",
                       source, re.IGNORECASE):
            return match[0]  # 원문에 정말 '$8'가 있는 경우
        elif re.search(rf"(?<![\d.,]){re.escape(match[1])}\s?{currency.strip('* ')}", source):
            return match[0]  # 한국어 원문에 '8달러'가 있는 경우
        gap = "" if eok or re.search(r"\s", currency) else " "
        return _korean_amount(number * 10**9) + gap + currency

    return _KO_SIMPLE.sub(_fix, analysis)


def is_paid_market_report(article: dict) -> bool:
    """시장조사 보고서를 파는 유료 보도자료인지."""
    return bool(_MARKET_REPORT_TITLE.search(str(article.get("title") or ""))
                or _PAID_RELEASE.search(str(article.get("content") or "")[:3000]))


def _amounts(text: str) -> set:
    found = set()
    for body, currency in _KO_AMOUNT.findall(text):
        value = sum(_number(n) * {"조": 10**12, "억": 10**8, "만": 10**4}[u]
                    for n, u in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s?(조|억|만)", body))
        if value >= 10**8:
            found.add((value, currency))
    return found


def _event_facts(article: dict) -> tuple:
    """(첫 글머리의 금액, 요약 전체의 금액, 기업, 기업·기술·키워드·국가)"""
    text = str(article.get("analysis_result") or "").replace("**", "")
    body = re.split(r"2\.\s*시사점 및 전망", text)[0]
    bullets = [line for line in body.splitlines() if line.lstrip().startswith("ㅇ")]
    try:
        data = json.loads(article.get("extracted_keywords") or "{}")
        data = data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        data = {}
    names = lambda values: {re.sub(r"\s", "", v).lower() for v in values or [] if isinstance(v, str) and v.strip()}
    companies = names(data.get("related_companies"))
    terms = companies | names(data.get("key_technologies")) | names(data.get("target_countries"))
    terms |= names([k.get("term") for k in data.get("keywords") or [] if isinstance(k, dict)])
    return _amounts(bullets[0] if bullets else ""), _amounts("\n".join(bullets)), companies, terms


def _same_event(a: tuple, b: tuple) -> bool:
    """한 기사의 핵심 금액이 다른 기사에도 나오고 주체가 겹치면 같은 소식으로 본다.
    80억처럼 흔한 어림수는 같은 기업이, 2억 2,500만처럼 세밀한 수는 공통 용어 2개가 있어야 한다."""
    for value, _ in (a[0] & b[1]) | (b[0] & a[1]):
        if any(x in y or y in x for x in a[2] for y in b[2] if min(len(x), len(y)) >= 2):
            return True
        if len(str(int(value)).rstrip("0")) >= 3 and len(a[3] & b[3]) >= 2:
            return True
    return False


def drop_same_event(articles: list) -> list:
    """제목·키워드로는 못 잡은 같은 소식(다른 언어·다른 표현)을 앞 순위 1건만 남긴다."""
    kept, facts = [], []
    for article in articles:
        fact = _event_facts(article)
        if any(_same_event(fact, other) for other in facts):
            continue
        kept.append(article)
        facts.append(fact)
    return kept


def source_text(articles: list) -> str:
    """금액을 대조할 원문: 기사 제목과 본문."""
    return "\n".join(f"{a.get('title') or ''}\n{a.get('content') or ''}" for a in articles)


def fix_report(report: dict, articles: list) -> dict:
    """보고서의 모든 문장에서 ** 표시를 떼고 외화 금액 단위를 원문과 대조해 고친다."""
    text = json.dumps(report, ensure_ascii=False).replace("**", "")
    return json.loads(fix_amount_units(text, source_text(articles)))


def plain_markdown(text: str) -> str:
    """구글 문서에 그대로 넣으면 기호로 보이는 마크다운(## 제목, **강조**, [글](주소))을 보통 글로 바꾼다."""
    text = re.sub(r"\[([^\[\]]+)\]\(https?://(?:[^()\s]|\([^()\s]*\))*\)", r"\1", text or "")
    text = re.sub(r"^[ \t]*#{1,6}[ \t]+", "", text, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", text.replace("**", "")).strip()


def split_bold(text: str) -> tuple:
    """'**강조**' 표시를 뗀 글과 굵게 할 구간 [(시작, 끝)](구글 문서용 UTF-16 위치)."""
    width = lambda s: len(s.encode("utf-16-le")) // 2
    plain, spans = "", []
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        part = part.replace("**", "")
        if i % 2 and part:
            spans.append((width(plain), width(plain) + width(part)))
        plain += part
    return plain, spans
