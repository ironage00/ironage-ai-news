"""증권사 전망·실적·주가처럼 투자 정보가 중심인 기사 제목 판별 (2026-12-16).

제목에 '피지컬 AI' 같은 ICT 단어가 있어도 메일·포털 주요 이슈에 올리지 않는다.
포털 저장소 dashboard/stock_titles.py 와 같은 내용이다 — 한쪽을 고치면 다른 쪽도 고친다.
"""
from __future__ import annotations

import html
import re

_STOCK_TITLE = re.compile(
    r"\[GAM\]|슈퍼\s?사이클|목표\s?주가|(?<![가-힣])주가(?![가-힣]*되)|증시|코스피|코스닥|시가총액|(?<![가-힣])시총"
    r"|(?<!토큰)증권(?=\s*[\"“”'‘’:,\]…])|증권가|투자의견|순매수|순매도"
    r"|영업익|영업이익|영업손실|순이익|순손실|(?<![가-힣])(?:흑자|적자)(?!생존)|어닝"
    r"|(?:분기|연간|상반기|하반기)\s?실적|실적\s?(?:우려|발표(?!회)|호조|개선|부진|전망|쇼크|시즌|서프라이즈|반등|기대)"
    r"|(?:관련|수혜|테마|대장|급등|반도체|기술|통신|방산)주(?![가-힣])|배당금|배당주|(?<![A-Za-z])ETF(?![A-Za-z])"
    r"|특징주|목표가(?=\s*(?:\d|[↑↓⋯…]|상향|하향|유지|제시|올려|내려))|[上下]한가|(?<![가-힣])[상하]한가(?![가-힣]*\s?(?:규제|제도))|프리마켓|주식마감|(?:투자|[가-힣A-Z]{2,4})證|나스닥|수혜주"
    r"|\((?:NYSE|NASDAQ|ASX|SEHK|TSX|LSE)(?:[A-Z]*)\s?:"
    r"|\([A-Z]{2,5}\).*\b(?:stock|(?:over|under)valued|investment story)\b"
    r"|\b(?:price target|earnings|stock price|stocks?\s+(?:to buy|rises?|falls?|jumps?|soars?|surges?|drops?|slides?)"
    r"|shares\s+(?:rise|fall|jump|soar|surge|drop|slide)|quarterly results)\b",
    re.IGNORECASE,
)


def is_stock_title(title) -> bool:
    return bool(_STOCK_TITLE.search(html.unescape(str(title or ""))))
