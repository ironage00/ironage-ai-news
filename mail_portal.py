"""일일 동향 메일에서 포털(ICT Standards Times)로 들어가게 하는 조각들 (2026-12-14, 시안 E).

메일 프로그램은 flex·grid를 무시하는 곳이 많아(실제 수신 화면에서 번호·배지가 어긋났다)
여기서 만드는 HTML은 모두 표와 인라인 스타일만 쓴다. 로고는 본문에 함께 싣는다(cid) —
SVG는 메일에서 보이지 않고, 포털 저장소는 비공개라 외부 주소로 불러올 수 없다.
"""
from __future__ import annotations

import html
import os
import re
from pathlib import Path
from urllib.parse import quote

LOGO_PATH = Path(__file__).resolve().parent / "assets" / "mail_portal_logo.png"
LOGO_CID = "ict-standards-times-logo"
PORTAL_NAME = "ICT Standards Times"
ISSUE_LIMIT = 5
FONT = "font-family:'Malgun Gothic','Apple SD Gothic Neo','Noto Sans KR',sans-serif;"
_TABLE = 'role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"'
# "주파수(4건) — 사실1, 사실2"
_GROUP = re.compile(r"^\s*(.{1,30}?)\s*\((\d+)\s*건\)\s*[—–:-]+\s*(.+)$", re.DOTALL)


def portal_link(page: str = "", question: str = "") -> str:
    """포털 주소. question을 주면 질문형 분석실이 그 질문이 채워진 채 열린다(자동 실행은 안 됨)."""
    base = (os.environ.get("TTA_PORTAL_URL") or "https://tta-radar.streamlit.app").rstrip("/") + "/"
    if question:
        return f"{base}?page=qa&q={quote(question)}"
    return f"{base}?page={page}" if page else base


def _clean(value) -> str:
    return " ".join(html.unescape(str(value or "")).split())


def _text(value) -> str:
    return html.escape(_clean(value))


def _short(value, limit: int) -> str:
    text = _clean(value)
    return text if len(text) <= limit else text[:limit].rstrip(" .…") + "…"


def question_link(title) -> str:
    return html.escape(portal_link(question=f"{_short(title, 80)} 관련 동향과 표준화 시사점을 정리해줘"))


def issue_titles(articles: list, limit: int = ISSUE_LIMIT) -> list[str]:
    """이미 순위대로 정렬된 기사에서 제목만 앞에서부터(빈 제목·같은 제목 제외)."""
    titles: list[str] = []
    for article in articles:
        title = _clean(article.get("title"))
        if title and title not in titles:
            titles.append(title)
        if len(titles) == limit:
            break
    return titles


def pick_issues(by_unit: dict, rank, same_event, limit: int = ISSUE_LIMIT) -> list[dict]:
    """전체 단의 오늘 기사에서 이슈를 뽑는다: 단마다 1위 1건 + 남는 자리는 순위 순.

    포털 홈 '주요 이슈'와 같은 방식. 모든 단 메일에 같은 목록이 실린다.
    by_unit: {단: 기사 목록}, rank(기사) → 큰 값이 먼저, same_event(제목, 제목) → 같은 소식이면 True."""
    picked: list[dict] = []

    def take(articles: list, count: int) -> None:
        for article in sorted(articles, key=rank, reverse=True):
            if count <= 0 or len(picked) >= limit:
                return
            title = _clean(article.get("title"))
            if not title or any(title == _clean(p["title"]) or same_event(title, _clean(p["title"])) for p in picked):
                continue
            picked.append(article)
            count -= 1

    for articles in by_unit.values():
        take(articles, 1)
    take([article for articles in by_unit.values() for article in articles], limit)
    return sorted(picked, key=rank, reverse=True)


def brief_rows_html(groups: list) -> str:
    """핵심 브리프 줄. '주제(N건) — 사실' 꼴이 아니면 문장을 그대로 한 줄에 쓴다."""
    rows = []
    for index, group in enumerate(groups):
        line = "" if index == len(groups) - 1 else "border-bottom:1px solid #3d555d;"
        cell = f"padding:10px 0;vertical-align:top;{FONT}font-size:14px;line-height:1.65;color:#ffffff;{line}"
        match = _GROUP.match(_clean(group))
        if match:
            topic, count, facts = match.groups()
            rows.append(
                f'<tr><td width="118" style="{cell}padding-right:10px;"><b style="color:#fbbf4b;">{html.escape(topic)}</b> '
                f'<span style="font-size:13px;color:#cbd8dc;white-space:nowrap;">{count}건</span></td>'
                f'<td style="{cell}">{html.escape(facts)}</td></tr>')
        else:
            rows.append(f'<tr><td colspan="2" style="{cell}">{_text(group)}</td></tr>')
    return "".join(rows)


def brief_html(groups: list, narrative_block: str = "") -> str:
    return (
        f'<table {_TABLE} style="background-color:#1b333b;"><tr><td style="padding:24px 32px 16px;">'
        f'<span style="display:inline-block;background-color:#f59e0b;color:#1b1303;{FONT}font-size:13px;font-weight:700;'
        'border-radius:14px;padding:4px 14px;margin-bottom:8px;">오늘의 핵심 브리프</span>'
        f'{narrative_block}<table {_TABLE}>{brief_rows_html(groups)}</table></td></tr></table>')


def portal_strip_html(articles: list) -> str:
    """브리프 바로 아래 포털 칸: 로고·포털 열기·오늘의 이슈 제목·메뉴 링크."""
    link = f"color:#16181d;{FONT}text-decoration:underline;"
    issues = "".join(
        f'<tr><td style="padding:8px 0;border-top:1px solid #ecd9a4;{FONT}font-size:15px;line-height:1.5;">'
        f'<a href="{question_link(title)}" target="_blank" style="color:#16181d;text-decoration:none;font-weight:700;">'
        f'{html.escape(_short(title, 60))}</a></td></tr>'
        for title in issue_titles(articles))
    issue_block = (
        f'<tr><td colspan="2" style="padding-top:18px;"><div style="{FONT}font-size:15px;font-weight:700;color:#a3271f;'
        f'padding-bottom:6px;">오늘의 이슈</div><table {_TABLE}>{issues}</table>'
        f'<div style="{FONT}font-size:13px;line-height:1.6;color:#5b5236;padding:8px 0 0;border-top:1px solid #ecd9a4;">'
        '제목을 누르면 포털 질문형 분석실에서 관련 기사를 찾아볼 수 있습니다.</div></td></tr>') if issues else ""
    menu = "&emsp;".join(
        f'<a href="{html.escape(portal_link(page))}" target="_blank" style="{link}font-size:14px;font-weight:700;white-space:nowrap;">{label}</a>'
        for page, label in (("trends", "키워드 레이더"), ("weekly", "주간 브리핑"), ("qa", "질문형 분석실")))
    logo = (f'<img src="cid:{LOGO_CID}" width="270" alt="{PORTAL_NAME}" style="display:block;border:0;width:270px;max-width:100%;'
            'height:auto;font-size:22px;font-weight:700;color:#16181d;">'
            if LOGO_PATH.exists() else f'<b style="font-size:22px;color:#16181d;">{PORTAL_NAME}</b>')
    home = html.escape(portal_link())
    return (
        f'<table {_TABLE} style="background-color:#fff7e0;border-top:4px solid #f59e0b;border-bottom:1px solid #ecd9a4;">'
        f'<tr><td style="padding:22px 32px 18px;"><table {_TABLE}>'
        f'<tr><td style="vertical-align:middle;"><a href="{home}" target="_blank" style="text-decoration:none;">{logo}</a>'
        f'<div style="{FONT}font-size:14px;line-height:1.6;color:#16181d;padding-top:8px;">전체 순위와 지난 기사, 주간 브리핑은 포털에서 볼 수 있습니다.</div></td>'
        '<td width="128" align="right" style="vertical-align:middle;padding-left:12px;">'
        f'<a href="{home}" target="_blank" style="display:inline-block;background-color:#16181d;color:#ffffff;{FONT}'
        'font-size:15px;font-weight:700;text-decoration:none;border-radius:6px;padding:13px 20px;white-space:nowrap;">포털 열기</a></td></tr>'
        f'{issue_block}<tr><td colspan="2" style="padding-top:14px;">{menu}</td></tr></table></td></tr></table>')


def other_units_html(units: list, colors: dict) -> str:
    """타 단 동향 요약: 단마다 한 칸."""
    width = f"{100 // max(len(units), 1)}%"
    heads = bodies = ""
    for unit in units:
        data = unit.get("data", {})
        color = colors.get(unit.get("name", ""), "#475569")
        heads += (f'<td width="{width}" style="background-color:{color};color:#ffffff;{FONT}font-size:13px;padding:8px 12px;'
                  f'border:1px solid #dbe3ee;"><b>{_text(unit.get("display", ""))}</b> {data.get("total", 0)}건</td>')
        facts = "".join(f'<div style="padding:5px 0;">{_text(g)}</div>' for g in data.get("groups", [])[:3]) or "분석 결과 없음"
        bodies += (f'<td width="{width}" style="vertical-align:top;{FONT}font-size:13px;line-height:1.6;color:#374151;'
                   f'padding:6px 12px;border:1px solid #dbe3ee;">{facts}</td>')
    return (f'<table {_TABLE}><tr><td style="padding:24px 32px 4px;"><div style="{FONT}font-size:16px;font-weight:700;'
            f'color:#16181d;padding-bottom:10px;">타 단 동향 요약</div>'
            f'<table {_TABLE} style="border-collapse:collapse;table-layout:fixed;"><tr>{heads}</tr><tr>{bodies}</tr></table></td></tr></table>')


def doc_link_html(doc_url) -> str:
    style = f"{FONT}font-size:14px;color:#16181d;text-align:center;padding:4px 32px 26px;"
    if not doc_url:
        return f'<div style="{style}">Google Docs 문서를 만들지 못했습니다. 위 본문을 확인하세요.</div>'
    return (f'<div style="{style}">문서로 보관하려면 <a href="{html.escape(str(doc_url))}" target="_blank" '
            'style="color:#16181d;text-decoration:underline;">Google Docs 전체 보고서</a></div>')
