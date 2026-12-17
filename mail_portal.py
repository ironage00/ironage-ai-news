"""일일 동향 메일에서 포털(ICT Standards Times)로 들어가게 하는 조각들 (2026-12-14, 시안 E).

메일의 기존 형식은 그대로 두고 포털 칸 하나만 더한다.
메일 프로그램은 flex·grid를 무시하는 곳이 많아 여기서 만드는 HTML은 모두 표와 인라인 스타일만 쓴다. 로고는 본문에 함께 싣는다(cid) —
SVG는 메일에서 보이지 않고, 포털 저장소는 비공개라 외부 주소로 불러올 수 없다.
"""
from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

LOGO_PATH = Path(__file__).resolve().parent / "assets" / "mail_portal_logo.png"
LOGO_CID = "ict-standards-times-logo"
PORTAL_NAME = "ICT Standards Times"
ISSUE_LIMIT = 5
# 뉴스 검색이 제목에 넣어 주는 <b>…</b> 같은 태그
_TAG = re.compile(r"</?[a-zA-Z][^<>]*>")
FONT = "font-family:'Malgun Gothic','Apple SD Gothic Neo','Noto Sans KR',sans-serif;"
_TABLE = 'role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"'


def portal_link(page: str = "", article_id: int | None = None) -> str:
    """포털 주소. article_id를 주면 그 기사 화면이 열린다."""
    base = (os.environ.get("TTA_PORTAL_URL") or "https://tta-radar.streamlit.app").rstrip("/") + "/"
    if article_id:
        return f"{base}?article={int(article_id)}"
    return f"{base}?page={page}" if page else base


def _clean(value) -> str:
    return " ".join(_TAG.sub("", html.unescape(str(value or ""))).split())


_HANGUL = re.compile(r"[가-힣]")


def translated_title(article: dict) -> str:
    """외국어 제목이면 AI가 붙인 한국어 번역 제목(extracted_keywords 의 title_ko), 없으면 빈 문자열."""
    if _HANGUL.search(_clean(article.get("title"))):
        return ""
    try:
        korean = _clean(json.loads(article.get("extracted_keywords") or "{}").get("title_ko"))
    except (ValueError, TypeError, AttributeError):
        return ""
    return korean if _HANGUL.search(korean) else ""


def display_title(article: dict) -> str:
    """화면·메일에 보일 제목: 외국어 제목은 한국어 번역, 나머지는 원래 제목."""
    return translated_title(article) or _clean(article.get("title"))


def _one_line(title, width: int = 70) -> str:
    """메일 한 줄에 들어가는 제목(한글 2칸·영문 1칸). 이미 잘려 온 제목의 '[사이언...' 같은 꼬리는 뗀다."""
    text = _clean(title)
    if text.endswith(("...", "…")):
        text = re.sub(r"\s*[\[(][^\])]*(?:\.{3}|…)$", "", text) or text
    used = 0
    for index, char in enumerate(text):
        used += 1 if ord(char) < 0x1100 else 2
        if used > width:
            return text[:index].rstrip(" .…") + "…"
    return text


def issue_link(article: dict) -> str:
    """이슈 제목이 열 주소: 포털의 그 기사 화면. DB 번호를 모르면 원문 기사, 그것도 없으면 포털 첫 화면."""
    if article.get("article_id"):
        return portal_link(article_id=article["article_id"])
    link = str(article.get("link") or "")
    return link if link.startswith(("https://", "http://")) else portal_link()


def issue_articles(articles: list, limit: int = ISSUE_LIMIT) -> list[dict]:
    """이미 순위대로 정렬된 기사에서 앞에서부터(빈 제목·같은 제목 제외)."""
    picked: dict[str, dict] = {}
    for article in articles:
        title = _clean(article.get("title"))
        if title and title not in picked:
            picked[title] = article
        if len(picked) == limit:
            break
    return list(picked.values())


_QUOTED = re.compile(r"[\"'‘“「『《]([^\"'‘’“”「」『』《》]{6,40})[\"'’”」』》]")


def shares_quoted_name(a, b) -> bool:
    """두 제목이 같은 긴 이름(행사·사업명 등, 붙여 쓴 8자 이상)을 따옴표로 묶었으면 True.
    '피지컬 AI'처럼 흔한 짧은 말은 보지 않는다."""
    def names(title):
        found = (re.sub(r"[\s\W_]+", "", m).lower() for m in _QUOTED.findall(html.unescape(str(title or ""))))
        return {name for name in found if len(name) >= 8}
    return bool(names(a) & names(b))


def pick_issues(by_unit: dict, rank, same_event, limit: int = ISSUE_LIMIT, old=lambda article: False) -> list[dict]:
    """전체 단의 오늘 기사에서 이슈를 뽑는다: 단마다 1위 1건 + 남는 자리는 순위 순.

    포털 홈 '주요 이슈'와 같은 방식. 모든 단 메일에 같은 목록이 실린다.
    by_unit: {단: 기사 목록}, rank(기사) → 큰 값이 먼저, same_event(제목, 제목) → 같은 소식이면 True.
    old(기사) → 지난 소식이면 True: 이슈에서 뺀다. 새 소식이 하나도 없는 날만 그대로 쓴다."""
    fresh = {unit: [a for a in articles if not old(a)] for unit, articles in by_unit.items()}
    by_unit = fresh if any(fresh.values()) else by_unit
    picked: list[dict] = []

    def take(articles: list, count: int) -> None:
        for article in sorted(articles, key=rank, reverse=True):
            if count <= 0 or len(picked) >= limit:
                return
            title = _clean(article.get("title"))
            if not title or any(title == _clean(p["title"]) or shares_quoted_name(title, _clean(p["title"]))
                                or same_event(title, _clean(p["title"])) for p in picked):
                continue
            picked.append(article)
            count -= 1

    for articles in by_unit.values():
        take(articles, 1)
    take([article for articles in by_unit.values() for article in articles], limit)
    return sorted(picked, key=rank, reverse=True)


def portal_strip_html(articles: list) -> str:
    """메일 제목 바로 아래 포털 칸(낮은 높이): 윗줄 로고·메뉴·포털 열기, 아래 오늘의 이슈 제목."""
    home = html.escape(portal_link())
    logo = (f'<img src="cid:{LOGO_CID}" width="190" alt="{PORTAL_NAME}" style="display:block;border:0;width:190px;max-width:100%;'
            'height:auto;font-size:18px;font-weight:700;color:#16181d;">'
            if LOGO_PATH.exists() else f'<b style="font-size:18px;color:#16181d;">{PORTAL_NAME}</b>')
    menu = "&ensp;".join(
        f'<a href="{html.escape(portal_link(page))}" target="_blank" style="color:#16181d;{FONT}font-size:13px;'
        f'text-decoration:underline;white-space:nowrap;">{label}</a>'
        for page, label in (("trends", "키워드 레이더"), ("weekly", "주간 브리핑"), ("qa", "질문형 분석실")))
    issues = "".join(
        f'<div style="{FONT}font-size:14px;line-height:1.35;padding:2px 0;">'
        f'<a href="{html.escape(issue_link(article))}" target="_blank" style="color:#16181d;text-decoration:none;">'
        f'{html.escape(_one_line(display_title(article)))}</a></div>'
        for article in issue_articles(articles))
    issue_row = (
        f'<table {_TABLE} style="margin-top:8px;"><tr>'
        f'<td width="86" style="vertical-align:top;{FONT}font-size:14px;line-height:1.35;font-weight:700;color:#a3271f;'
        f'padding:2px 0;white-space:nowrap;">오늘의 이슈</td><td style="vertical-align:top;">{issues}</td></tr></table>') if issues else ""
    return (
        f'<table {_TABLE} style="background-color:#fff7e0;border-bottom:1px solid #ecd9a4;">'
        f'<tr><td style="padding:10px 32px;"><table {_TABLE}><tr>'
        f'<td style="vertical-align:middle;"><a href="{home}" target="_blank" style="text-decoration:none;">{logo}</a></td>'
        f'<td align="right" style="vertical-align:middle;padding-left:12px;">{menu}</td>'
        '<td width="92" align="right" style="vertical-align:middle;padding-left:12px;">'
        f'<a href="{home}" target="_blank" style="display:inline-block;background-color:#16181d;color:#ffffff;{FONT}'
        'font-size:13px;font-weight:700;text-decoration:none;border-radius:5px;padding:7px 14px;white-space:nowrap;">포털 열기</a></td>'
        f'</tr></table>{issue_row}</td></tr></table>')
