import pytest

from stock_titles import is_stock_title


@pytest.mark.parametrize("title", [
    "SK증권 &quot;아우토크립트, 보안 수요 피지컬 AI로 확산…내년 영업익 흑자...",
    "[마켓인사이드] 실적 우려 씻은 오라클…AI 클라우드 성장으로 반전 시...",
    "코스피 AI 반도체주 급등",
    "[GAM]AI 데이터센터가 키우는 中 ESS 시장① 2027년 '슈퍼사이클' 기대",
    "삼성전자 목표주가 상향…6G 수혜",
    "SKT 3분기 실적 발표",
    "Oracle shares jump on AI cloud growth",
])
def test_stock_titles_are_excluded(title):
    assert is_stock_title(title)


@pytest.mark.parametrize("title", [
    "우주가 열린다…저궤도 위성통신 표준 경쟁",
    "반도체주권 확보 위한 국제표준 전략",
    "토큰증권, 분산원장 국제표준 제정",
    "6G 관련 주파수 분배 WRC-27 논의",
    "AI-RAN 실증 실적 공개…3GPP 기고 확대",
    "Rocket Lab-Iridium $8 billion merger gets FCC approval",
    "InterDigital Engineers Elected to Leadership Roles in ETSI 6G",
    "정부, AI 데이터센터 투자 확대",
    "통신주파수 재할당 정책 발표",
])
def test_ict_titles_are_kept(title):
    assert not is_stock_title(title)
