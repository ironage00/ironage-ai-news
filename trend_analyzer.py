"""
IRONAGE AI Analytics System v5.0
주간/월간 트렌드 분석 모듈

변경 사항 (v4.4):
- 이슈 연속성 추적 (IssueTracker DB 연동)
- 표준화 갭 누적 저장 (StandardizationGap DB 연동)
- 보고서에 "연속 이슈 알림" 섹션 자동 추가

변경 사항 (v4.3):
- 개조식(ㅇ) 포맷 전면 적용
- 핵심이슈/트렌드/기술하이라이트 하단에 관련 뉴스 제목(링크) 포함
- 기술 하이라이트 주간/월간 모두 추가
- 2단계 AI 분석: GPT-4o 초안 → Claude 검증/보완 → 최종본
- 인사이트 항목 신규 추가
- 향후 전망 항목 강화
"""

import html
import json
import datetime
import re
from typing import List, Dict, Tuple, Optional
from collections import Counter, defaultdict

import mail_quality

# 구글 API 일시 오류(5xx·429) 때 googleapiclient 가 간격을 늘려 가며 다시 보내는 횟수.
# 2026-12-28 주간 보고서가 드라이브 503 한 번에 문서·메일을 모두 놓쳤다.
GOOGLE_API_RETRIES = 4
from news_engine import (
    log_info, log_warning, log_error,
    get_db_session, NewsArticle, IssueTracker, StandardizationGap,
    OPENAI_API_KEY,
    performance_monitor,
    get_openai_client,
    get_claude_client,
    OPENAI_MODEL_DEFAULT,
    openai_chat_params,
    CLAUDE_MODEL_DEFAULT,
    get_all_units,
)

# ==============================================================================
# --- 통계 데이터 생성 ---
# ==============================================================================

@performance_monitor
def generate_statistics_data(articles: List[Dict], period_days: int) -> Dict:
    """주간/월간 통계 데이터 생성"""
    log_info(f"📊 {period_days}일간 통계 데이터 생성 중...")

    total_articles = len(articles)

    daily_counts = defaultdict(int)
    for article in articles:
        date_str = article.get('published', article.get('collected_at', ''))
        if date_str:
            try:
                if isinstance(date_str, str):
                    date_obj = datetime.datetime.fromisoformat(date_str.replace('Z', '+00:00'))
                else:
                    date_obj = date_str
                daily_counts[date_obj.strftime('%Y-%m-%d')] += 1
            except Exception as e:
                log_error(f"일별 날짜 파싱 오류: {e}")

    source_counts = Counter([article.get('source', 'Unknown') for article in articles])

    keywords = []
    for article in articles:
        title = article.get('title', '')
        words = [w for w in title.split() if len(w) >= 2 and any('가' <= c <= '힣' for c in w)]
        keywords.extend(words)

    keyword_counts = Counter(keywords).most_common(30)

    quality_scores = [article.get('quality_score', 0) for article in articles if article.get('quality_score')]
    avg_quality = sum(quality_scores) / len(quality_scores) if quality_scores else 0

    daily_trend = [{'date': d, 'count': c} for d, c in sorted(daily_counts.items())]
    source_chart_data = [{'source': s, 'count': c} for s, c in source_counts.most_common(8)]
    keyword_cloud_data = [{'word': w, 'frequency': f} for w, f in keyword_counts[:30]]

    hour_distribution = defaultdict(int)
    for article in articles:
        date_str = article.get('published', article.get('collected_at', ''))
        if date_str:
            try:
                if isinstance(date_str, str):
                    date_obj = datetime.datetime.fromisoformat(date_str.replace('Z', '+00:00'))
                else:
                    date_obj = date_str
                hour_distribution[date_obj.hour] += 1
            except Exception as e:
                log_error(f"시간대 날짜 파싱 오류: {e}")

    statistics = {
        'total_articles': total_articles,
        'period_days': period_days,
        'daily_counts': dict(sorted(daily_counts.items())),
        'source_distribution': dict(source_counts.most_common(10)),
        'top_keywords': keyword_counts,
        'avg_quality_score': round(avg_quality, 2),
        'analyzed_articles': len([a for a in articles if a.get('is_analyzed')]),
        'chart_data': {
            'daily_trend': daily_trend,
            'source_distribution': source_chart_data,
            'keyword_cloud': keyword_cloud_data,
            'hour_distribution': dict(sorted(hour_distribution.items()))
        }
    }

    log_info("  ✅ 통계 생성 완료")
    return statistics


# ==============================================================================
# --- 2단계 AI 분석 공통 헬퍼 ---
# ==============================================================================

# 검색 강조용 태그만 지운다. <인터뷰> 같은 제목 속 꺾쇠는 남긴다.
_TITLE_MARKUP = re.compile(r'</?(?:b|strong|em|i|u|font|span|br)(?:\s[^<>]*)?/?>', re.IGNORECASE)


def _with_clean_titles(articles: List[Dict]) -> List[Dict]:
    """제목의 HTML 태그와 문자 참조(&amp; 등)를 없앤 사본을 돌려준다."""
    return [{**a, 'title': _TITLE_MARKUP.sub('', html.unescape(a.get('title') or '')).strip()}
            for a in articles]


def _build_title_link_map(articles: List[Dict]) -> Dict[str, str]:
    """기사 제목 → URL 매핑 딕셔너리 생성"""
    return {
        article.get('title', ''): article.get('link', '')
        for article in articles
        if article.get('title')
    }


def _stratified_daily_sample(
    articles: List[Dict],
    per_day_limit: int = 30,
    date_field: str = 'collected_at',
) -> List[Dict]:
    """날짜별로 최대 per_day_limit건씩 뽑아 특정 날짜(주로 최근) 편중을 막는다.

    articles는 date_field 기준 내림차순(최신 우선)으로 정렬돼 들어온다고 가정 —
    같은 날짜 내에서는 그 순서(최신 우선)를 그대로 유지한 채 앞에서부터 자른다.

    Why: load_news_from_db()가 collected_at DESC로 반환하는데, 기존엔
    articles[:100]으로 단순 truncate — 하루 100~180건씩 쌓이는 상황에서
    "최근 100건"이 사실상 최근 1일치뿐이라, 7일 전체를 봐야 할 "핵심 이슈"가
    최근 1~2일 뉴스에만 편중되는 회귀가 있었다(2026-08-03 발견).
    """
    by_day: Dict[str, List[Dict]] = defaultdict(list)
    order: List[str] = []  # 날짜 최초 등장 순서(최신 날짜부터) 보존
    for a in articles:
        raw = a.get(date_field) or a.get('published') or ''
        day = str(raw)[:10]
        if day not in by_day:
            order.append(day)
        by_day[day].append(a)

    sampled: List[Dict] = []
    for day in order:
        sampled.extend(by_day[day][:per_day_limit])
    return sampled


def _build_news_summaries(articles: List[Dict], enriched: set, snippet_len: int = 500) -> List[str]:
    """전체 기사를 번호 매겨 나열 — 어떤 기사도 목록에서 빠지지 않는다(제목 단위 전체 커버).
    enriched(주로 _stratified_daily_sample 결과의 id() 집합)에 포함된 기사만
    분석 스니펫(최대 500자)을 덧붙여 프롬프트 크기를 관리한다.

    Why: 날짜별 상한만으로 뉴스 목록 자체를 잘라내면(예전 articles[:100]과 동일한
    문제) 상한 밖 기사의 이슈가 아예 반영될 기회를 잃는다. 제목은 전부 보여주고
    분석 깊이만 선별하면 "빠지는 이슈 없음"과 "프롬프트 크기 관리"를 동시에 만족.
    """
    summaries = []
    for i, article in enumerate(articles, 1):
        summary = f"{i}. [{article.get('source', 'Unknown')}] {article.get('title', '')}"
        if snippet_len > 0 and id(article) in enriched and article.get('analysis_result'):
            summary += f"\n   분석: {article['analysis_result'][:snippet_len]}"
        summaries.append(summary)
    return summaries


# 2026-12-16 시험 보고서를 기사와 대조하니 수치는 맞았지만, 근거 기사에 그 수치가 없거나
# 제안 단계를 확정처럼 읽히게 쓴 문장이 있었다.
FIGURE_RULES = """- related_articles에는 본문에 쓴 수치가 실제로 나온 기사를 먼저 넣을 것
- 수치에는 기사에 적힌 대상·기간·범위를 함께 쓸 것 (예: 5개 사업자의 2025년 합계). 일부의 수치를 전체 수치처럼 쓰지 말 것
- 영어 금액은 1 million = 100만, 1 billion = 10억, 1 trillion = 1조로 옮길 것 (예: $15 billion → 150억 달러)
- 제안·권고·계획·목표는 그 단계를 밝히고, 확정되거나 시행된 일처럼 쓰지 말 것. 기업이 스스로 밝힌 성능은 기업 발표임을 밝힐 것"""

# GPT-4o 입력 한도(토큰). 입력 + 출력(max_tokens)이 이 값을 넘으면 400 오류로 분석 전체가 실패한다.
OPENAI_CONTEXT_TOKENS = 128000
PROMPT_SAFETY_TOKENS = 4000
SNIPPET_LENGTHS = (500, 350, 250, 150, 80, 0)


def _count_tokens(text: str) -> int:
    """GPT-4o 토큰 수. tiktoken이 없으면 글자 수로 센다(한국어는 실제보다 크게 잡혀 안전한 쪽)."""
    try:
        import tiktoken
        return len(tiktoken.get_encoding("o200k_base").encode(text))
    except Exception:
        return len(text)


def _fit_news_text(articles: List[Dict], enriched: set, build_prompt, budget_tokens: int,
                   count=_count_tokens) -> Tuple[str, int]:
    """프롬프트가 budget_tokens 안에 들도록 분석 스니펫 길이를 줄여 뉴스 목록을 만든다.

    Why: 주간 기사가 1,100건 안팎을 넘자 전체 제목 + 스니펫 290건×500자가 GPT-4o
    입력 한도(128k)를 넘어 분석이 통째로 실패했고, 보고서에 '트렌드 분석 중 오류'만
    남았다(2026-11-16·11-30 주간 보고서, 2026-11-30 발견). 제목은 끝까지 모두 넣고
    스니펫 길이만 500 → 0자로 줄인다. 제목만으로도 넘치면 뒤(오래된) 기사부터 뺀다.
    반환: (뉴스 목록 텍스트, 사용한 스니펫 길이; 제목을 뺐으면 -1)."""
    for snippet_len in SNIPPET_LENGTHS:
        text = "\n".join(_build_news_summaries(articles, enriched, snippet_len))
        if count(build_prompt(text)) <= budget_tokens:
            return text, snippet_len
    lines = _build_news_summaries(articles, enriched, 0)
    low, high = 0, len(lines)
    while low < high:  # 들어가는 최대 제목 수
        mid = (low + high + 1) // 2
        if count(build_prompt("\n".join(lines[:mid]))) <= budget_tokens:
            low = mid
        else:
            high = mid - 1
    return "\n".join(lines[:low]), -1


# 단별 최소 분석 스니펫 확보 건수(최근순)
WEEKLY_UNIT_MIN_ENRICHED = 20


def _unit_balanced_enriched_ids(
    articles: List[Dict],
    per_unit: int = WEEKLY_UNIT_MIN_ENRICHED,
    fill_per_day_limit: int = 30,
) -> set:
    """분석 스니펫을 붙일 기사 집합을 단별 안배로 고른다.

    1) 4개 단 각각에서 최근순으로 per_unit건씩 우선 확보한다.
    2) 남은 기사는 기존 _stratified_daily_sample(날짜별 상한)로 채운다.

    Why: _stratified_daily_sample만으로는 날짜 편중은 막아도 단 편중은 막지
    못한다 — 뉴스 절대량이 큰 단(AI융합표준단)이 날짜별 상한 안에서도 표본을
    독점해, 위성통신·6G처럼 특정 단(전파네트워크표준단)에 집중된 주제가 분석
    스니펫에서 배제되는 문제가 있었다(2026-08-10 발견). 제목 목록 자체는
    _build_news_summaries가 항상 전체를 보여주므로 이 함수는 "어떤 기사에
    분석 깊이를 더할지"만 결정한다.
    """
    unit_ids = [u['id'] for u in get_all_units()]

    by_unit: Dict[Optional[int], List[Dict]] = defaultdict(list)
    for a in articles:
        by_unit[a.get('unit_id')].append(a)

    selected: List[Dict] = []
    selected_obj_ids = set()
    for uid in unit_ids:
        for a in by_unit.get(uid, [])[:per_unit]:
            selected.append(a)
            selected_obj_ids.add(id(a))

    remaining = [a for a in articles if id(a) not in selected_obj_ids]
    selected.extend(_stratified_daily_sample(remaining, per_day_limit=fill_per_day_limit))

    return {id(a) for a in selected}


def _run_dual_ai_analysis(
    initial_prompt: str,
    validation_prompt_builder,
    initial_system: str,
    validation_system: str,
    max_tokens_initial: int = 2500,
    max_tokens_validation: int = 2500,
) -> Dict:
    """단일 모델 분석 (Claude 검증 단계 제거).

    응답이 잘리거나 형식이 깨지거나 핵심 이슈가 없으면 출력 한도를 두 배로 늘려 한 번 더 시도한다.
    두 번 다 실패하면 {} — 발송을 막는 것은 호출하는 쪽 몫이다.
    """
    for max_tokens in (max_tokens_initial, max_tokens_initial * 2):
        log_info(f"  {OPENAI_MODEL_DEFAULT} 분석 중...")
        try:
            client = get_openai_client()
            resp = client.chat.completions.create(
                model=OPENAI_MODEL_DEFAULT,
                messages=[
                    {"role": "system", "content": initial_system},
                    {"role": "user", "content": initial_prompt},
                ],
                **openai_chat_params(OPENAI_MODEL_DEFAULT, max_tokens=max_tokens, temperature=0.3),
            )
            text = (resp.choices[0].message.content or '').strip()
            if text.startswith('```'):
                text = re.sub(r'^```[a-z]*\n?', '', text).rstrip('`').strip()
            result = json.loads(text)
            if not result.get('key_issues'):
                raise ValueError('핵심 이슈가 없는 응답')
            result['_analysis_chain'] = OPENAI_MODEL_DEFAULT.split('/')[-1].replace('gpt', 'GPT')
            log_info("  ✅ 트렌드 분석 완료")
            return result
        except Exception as e:
            log_error(f"❌ 트렌드 분석 실패: {e}")
    return {}


# ==============================================================================
# --- 주간 트렌드 AI 분석 ---
# ==============================================================================

@performance_monitor
def analyze_weekly_trends(articles: List[Dict]) -> Dict:
    """주간 트렌드 2단계 AI 분석 (GPT-4o → Claude)"""
    log_info("🔍 주간 트렌드 AI 분석 시작...")

    if not articles:
        log_warning("⚠️ 분석할 뉴스가 없습니다.")
        return {'summary': '분석할 데이터가 없습니다.', 'key_issues': [], 'trends': []}

    articles = _with_clean_titles(articles)
    stats = generate_statistics_data(articles, period_days=7)
    title_link_map = _build_title_link_map(articles)

    # 전체 기사를 제목 단위로는 빠짐없이 나열하되(모든 이슈가 반영 기회를 갖도록),
    # 날짜별 최대 30건까지만 분석 스니펫을 덧붙여 프롬프트 크기를 관리한다.
    # (articles[:100] 단순 truncate는 최근 1~2일에 편중돼 그 이전 뉴스가 아예
    # 반영되지 않는 문제가 있었음 — _stratified_daily_sample/_build_news_summaries 참고)
    # 날짜 안배만으로는 뉴스 절대량이 큰 단(AI융합표준단)이 여전히 표본을
    # 독점해 위성통신·6G 등 특정 단(전파네트워크표준단) 주제가 배제되므로,
    # 단별 최소 확보를 먼저 하고 남는 슬롯만 날짜별 상한으로 채운다.
    enriched_ids = _unit_balanced_enriched_ids(articles)

    def build_initial_prompt(news_text: str) -> str:
        return f"""
당신은 TTA(한국정보통신기술협회) 수석 전략 컨설턴트입니다.
아래 주간 ICT 뉴스를 분석하여 보직자용 전략 인사이트 보고서 초안을 JSON으로 작성하십시오.

[분석 기간] 최근 7일  |  [기사 수] {stats['total_articles']}개
[주요 키워드] {', '.join([kw[0] for kw in stats['top_keywords'][:15]])}

[뉴스 목록]
{news_text}

아래 JSON 스키마를 정확히 따르십시오:
{{
  "one_line_summary": "이번 주 ICT 표준화 이슈는 [키워드1], [키워드2], [키워드3]을 중심으로 확대되었습니다.",
  "executive_summary": "ㅇ 핵심 전략 메시지 1\\nㅇ 핵심 전략 메시지 2\\nㅇ 핵심 전략 메시지 3",
  "key_issues": [
    {{
      "title": "이슈 제목",
      "summary": "이슈 한 줄 요약",
      "why_important": "이 이슈가 중요한 이유 (한 문장)",
      "article_count": 3,
      "related_entities": ["관련 기업명1", "관련 국가명1"],
      "standardization_keywords": ["표준화 키워드1", "표준화 키워드2"],
      "description": ["ㅇ 현황 설명", "ㅇ 주요 플레이어 동향", "ㅇ 기술적 특이사항"],
      "impact_level": "상/중/하",
      "standardization_gap": "표준화 공백 또는 선점 필요 영역",
      "tta_action_item": "TTA 구체적 대응 방향",
      "related_articles": ["뉴스 목록의 기사 제목 그대로 복사 1", "기사 제목 2"]
    }}
  ],
  "surge_keywords": ["급등 키워드1", "급등 키워드2", "급등 키워드3", "급등 키워드4", "급등 키워드5", "급등 키워드6"],
  "new_entities": {{
    "companies": ["신규 등장 기업1", "신규 등장 기업2"],
    "countries": ["신규 등장 국가1"],
    "technologies": ["신규 등장 기술1", "신규 등장 기술2"]
  }},
  "country_trends": [
    {{"country": "미국", "trend": "해당 국가의 주요 ICT 동향 한 줄"}},
    {{"country": "중국", "trend": "해당 국가의 주요 ICT 동향 한 줄"}},
    {{"country": "한국", "trend": "해당 국가의 주요 ICT 동향 한 줄"}}
  ],
  "company_activities": [
    {{"company": "기업명", "activity": "주요 활동 한 줄"}},
    {{"company": "기업명2", "activity": "주요 활동 한 줄"}}
  ],
  "trends": [
    {{
      "trend": "트렌드 제목",
      "description": ["ㅇ 트렌드 설명", "ㅇ 표준화 영향"],
      "related_articles": ["기사 제목 1", "기사 제목 2"]
    }}
  ],
  "technology_highlights": [
    {{
      "technology": "기술명",
      "description": ["ㅇ 기술 현황", "ㅇ 국내외 동향"],
      "related_articles": ["기사 제목 1"]
    }}
  ],
  "insights": ["ㅇ 핵심 인사이트 1", "ㅇ 핵심 인사이트 2", "ㅇ 핵심 인사이트 3"],
  "next_week_watch": ["다음 주 관찰 포인트 1", "다음 주 관찰 포인트 2", "다음 주 관찰 포인트 3"],
  "outlook": ["ㅇ 차주 예상 동향 1", "ㅇ 모니터링 리스크 1", "ㅇ 대응 권고 1"]
}}

규칙:
- 모든 description/insights/outlook 서술은 "ㅇ"로 시작하는 개조식으로 작성
- related_articles는 반드시 위 뉴스 목록에 실제로 존재하는 제목만 기재 (최대 3개)
{FIGURE_RULES}
- key_issues는 반드시 정확히 5개를 도출하십시오 (기사가 적더라도 관련 이슈를 묶어서 5개 채울 것)
- key_issues의 description은 반드시 5개 이상 항목을 작성하고, 각 항목에 구체적 기업명·수치·기술명을 포함할 것
  예) ㅇ Ericsson이 발표한 6G 프리커서 테스트베드에서 1Tbps 전송 속도 달성
- key_issues의 why_important는 표준화·정책·시장 관점에서 구체적 이유를 2~3문장으로 서술
- impact_level '상' 이슈를 앞에 배치
- technology_highlights는 반드시 4개, 각 description 4개 이상 항목 포함
- trends는 반드시 4개, 각 description 3개 이상 항목 포함
- surge_keywords: 이번 주 기사 빈도가 급증한 키워드 최대 8개
- country_trends: 기사에 언급된 국가만 포함, 최대 6개국, trend는 2문장 이상
- company_activities: 기사에 등장한 실제 기업만, 최대 10개, activity는 구체적 행동·수치 포함
- next_week_watch: 다음 주 모니터링이 필요한 구체적 사안 최대 6개, 각 항목은 모니터링 이유까지 포함
- insights는 반드시 5개 이상, 각 항목은 구체적 전략 방향 포함
- outlook은 반드시 5개 이상, 각 항목에 구체적 기업·기술·정책 언급
"""

    weekly_max_tokens = 10000
    initial_system = "당신은 ICT/통신 업계 전문 애널리스트입니다. JSON 형식으로만 응답하세요."
    budget = OPENAI_CONTEXT_TOKENS - weekly_max_tokens - PROMPT_SAFETY_TOKENS - _count_tokens(initial_system)
    news_text, snippet_len = _fit_news_text(articles, enriched_ids, build_initial_prompt, budget)
    initial_prompt = build_initial_prompt(news_text)
    if snippet_len != 500:
        log_warning(f"⚠️ 주간 프롬프트를 입력 한도에 맞춤: 기사 {len(articles)}건, 스니펫 {snippet_len}자"
                    f"{' (제목 일부 제외)' if snippet_len < 0 else ''}, 약 {_count_tokens(initial_prompt):,}토큰")

    def build_validation_prompt(initial: Dict) -> str:
        return f"""
당신은 ICT 표준화 전략 전문가입니다.
아래는 GPT-4o가 생성한 주간 ICT 트렌드 보고서 초안입니다.
내용의 정확성, 완결성, 개조식 표현의 일관성을 검토하고 최종본을 동일한 JSON 스키마로 반환하십시오.

[검토 기준]
1. 모든 description/insights/outlook 서술은 "ㅇ"로 시작하는 개조식인지 확인
2. related_articles가 실제 기사 제목과 일치하는지 검토
3. one_line_summary가 이번 주 핵심 키워드를 자연스러운 한 문장으로 담고 있는지 확인
4. key_issues의 summary/why_important가 명확하고 간결한지, article_count가 타당한지 검토
5. surge_keywords가 실제 기사 빈도를 반영하는지 확인
6. country_trends와 company_activities가 기사에 실제 등장한 내용인지 검토
7. next_week_watch가 구체적이고 실행 가능한 관찰 포인트인지 보완
8. insights와 outlook이 구체적이고 실행 가능한지 보완
9. technology_highlights가 누락된 핵심 기술은 없는지 확인
10. 중복 내용 제거, 논리적 일관성 확보

[GPT-4o 초안]
{json.dumps(initial, ensure_ascii=False, indent=2)}

동일한 JSON 스키마로 최종본만 반환하십시오.
"""

    validation_system = "당신은 ICT 표준화 전략 전문가입니다. 검증 후 JSON 형식으로만 응답하세요."

    analysis_result = _run_dual_ai_analysis(
        initial_prompt=initial_prompt,
        validation_prompt_builder=build_validation_prompt,
        initial_system=initial_system,
        validation_system=validation_system,
        max_tokens_initial=weekly_max_tokens,
        max_tokens_validation=8000,
    )

    if not analysis_result:
        return {
            'one_line_summary': '트렌드 분석 중 오류가 발생했습니다.',
            'executive_summary': '트렌드 분석 중 오류가 발생했습니다.',
            'key_issues': [], 'surge_keywords': [],
            'new_entities': {'companies': [], 'countries': [], 'technologies': []},
            'country_trends': [], 'company_activities': [],
            'trends': [], 'technology_highlights': [],
            'insights': [], 'next_week_watch': [], 'outlook': [],
            'statistics': stats
        }

    analysis_result = mail_quality.fix_report(analysis_result, articles)
    analysis_result['statistics'] = stats
    analysis_result['title_link_map'] = title_link_map

    # 이슈 연속성 추적 + 표준화 갭 저장
    recurring = track_issue_continuity(
        analysis_result.get('key_issues', []), title_link_map, report_type='weekly'
    )
    save_standardization_gaps(analysis_result.get('key_issues', []), report_type='weekly')
    analysis_result['recurring_issues'] = recurring

    log_info(f"  ✅ 분석 완료: {len(analysis_result.get('key_issues', []))}개 핵심 이슈")
    return analysis_result


# ==============================================================================
# --- 월간 트렌드 AI 분석 ---
# ==============================================================================

@performance_monitor
def analyze_monthly_trends(articles: List[Dict]) -> Dict:
    """월간 트렌드 2단계 AI 분석 (GPT-4o → Claude)"""
    log_info("🔍 월간 트렌드 AI 분석 시작...")

    if not articles:
        log_warning("⚠️ 분석할 뉴스가 없습니다.")
        return {'summary': '분석할 데이터가 없습니다.', 'key_issues': [], 'trends': []}

    articles = _with_clean_titles(articles)
    stats = generate_statistics_data(articles, period_days=30)
    title_link_map = _build_title_link_map(articles)

    articles_by_week = defaultdict(list)
    for article in articles:
        date_str = article.get('published', article.get('collected_at', ''))
        if date_str:
            try:
                if isinstance(date_str, str):
                    date_obj = datetime.datetime.fromisoformat(date_str.replace('Z', '+00:00'))
                else:
                    date_obj = date_str
                if date_obj.tzinfo is not None:
                    date_obj = date_obj.replace(tzinfo=None)
                week_num = (datetime.datetime.now() - date_obj).days // 7
                if week_num < 4:
                    articles_by_week[week_num].append(article)
            except Exception as e:
                log_error(f"월간 주차 날짜 파싱 오류: {e}")

    weekly_summaries = []
    for week in range(4):
        week_articles = articles_by_week.get(week, [])
        if week_articles:
            top_titles = [a['title'] for a in week_articles[:3]]
            weekly_summaries.append(
                f"Week {week+1}: {len(week_articles)}개 기사 | {', '.join(top_titles)}"
            )

    sampled = articles[:100] if len(articles) > 100 else articles
    news_summaries = [
        f"{i}. [{a.get('source', 'Unknown')}] {a.get('title', '')}"
        for i, a in enumerate(sampled, 1)
    ]

    news_text = "\n".join(news_summaries)
    weekly_text = "\n".join(weekly_summaries)

    initial_prompt = f"""
당신은 TTA(한국정보통신기술협회) 수석 전략 컨설턴트입니다.
아래 월간 ICT 뉴스를 분석하여 보직자용 월간 전략 인사이트 보고서 초안을 JSON으로 작성하십시오.

[분석 기간] 최근 30일  |  [기사 수] {stats['total_articles']}개
[주요 키워드] {', '.join([kw[0] for kw in stats['top_keywords'][:15]])}
[주차별 동향] {weekly_text}

[대표 뉴스 (상위 100건)]
{news_text[:8000]}

아래 JSON 스키마를 정확히 따르십시오:
{{
  "executive_summary": "ㅇ 월간 핵심 전략 메시지 1\\nㅇ 핵심 전략 메시지 2\\nㅇ 핵심 전략 메시지 3\\nㅇ 핵심 전략 메시지 4",
  "key_issues": [
    {{
      "title": "핵심 이슈 제목",
      "description": ["ㅇ 현황 분석", "ㅇ 주요 플레이어 동향", "ㅇ 인과관계 분석"],
      "impact_level": "상/중/하",
      "weekly_evolution": "ㅇ 한 달간 이슈 전개 추이",
      "tta_strategic_direction": "ㅇ TTA 중장기 대응 방향",
      "related_articles": ["기사 제목 1", "기사 제목 2", "기사 제목 3"]
    }}
  ],
  "trends": [
    {{
      "trend": "트렌드 제목",
      "description": ["ㅇ 트렌드 설명", "ㅇ ICT 생태계 영향"],
      "prediction": ["ㅇ 익월 전망", "ㅇ 분기별 시장 전망"],
      "related_articles": ["기사 제목 1", "기사 제목 2"]
    }}
  ],
  "technology_highlights": [
    {{
      "technology": "기술명",
      "description": ["ㅇ 기술 현황", "ㅇ 국내외 동향", "ㅇ 표준화 기회"],
      "related_articles": ["기사 제목 1", "기사 제목 2"]
    }}
  ],
  "standardization_focus": [
    {{
      "area": "집중 표준화 영역",
      "reason": ["ㅇ 이유 1", "ㅇ 이유 2"]
    }}
  ],
  "insights": ["ㅇ 핵심 인사이트 1", "ㅇ 핵심 인사이트 2", "ㅇ 핵심 인사이트 3", "ㅇ 핵심 인사이트 4"],
  "market_insights": ["ㅇ 시장 거시 지표 분석 1", "ㅇ 경쟁 구도 변화 1"],
  "outlook": ["ㅇ 익월 핵심 모니터링 포인트 1", "ㅇ 전략 수립 시 고려 사항 1", "ㅇ 대응 권고 1"]
}}

규칙:
- 모든 서술은 "ㅇ"로 시작하는 개조식
- related_articles는 위 뉴스 목록에 실제로 존재하는 제목만 (최대 3개)
{FIGURE_RULES}
- impact_level '상' 이슈 우선 배치, 최대 7개
- technology_highlights 최대 5개
"""

    def build_validation_prompt(initial: Dict) -> str:
        return f"""
당신은 ICT 표준화 전략 전문가입니다.
아래는 GPT-4o가 생성한 월간 ICT 트렌드 보고서 초안입니다.
내용의 정확성, 완결성, 개조식 표현의 일관성을 검토하고 최종본을 동일한 JSON 스키마로 반환하십시오.

[검토 기준]
1. 모든 설명이 "ㅇ"로 시작하는 개조식인지 확인 및 수정
2. related_articles가 실제 기사 제목과 일치하는지 검토
3. insights/outlook이 구체적이고 실행 가능한지 보완
4. technology_highlights에 누락된 핵심 기술 보완
5. standardization_focus 영역이 현실적이고 타당한지 검토
6. market_insights와 insights가 중복되지 않도록 조정

[GPT-4o 초안]
{json.dumps(initial, ensure_ascii=False, indent=2)}

동일한 JSON 스키마로 최종본만 반환하십시오.
"""

    initial_system = "당신은 ICT/통신 업계 시니어 애널리스트입니다. JSON 형식으로만 응답하세요."
    validation_system = "당신은 ICT 표준화 전략 전문가입니다. 검증 후 JSON 형식으로만 응답하세요."

    analysis_result = _run_dual_ai_analysis(
        initial_prompt=initial_prompt,
        validation_prompt_builder=build_validation_prompt,
        initial_system=initial_system,
        validation_system=validation_system,
        max_tokens_initial=3500,
        max_tokens_validation=8000,
    )

    if not analysis_result:
        return {
            'executive_summary': '트렌드 분석 중 오류가 발생했습니다.',
            'key_issues': [], 'trends': [], 'technology_highlights': [],
            'insights': [], 'market_insights': [], 'outlook': [],
            'statistics': stats
        }

    analysis_result = mail_quality.fix_report(analysis_result, articles)
    analysis_result['statistics'] = stats
    analysis_result['title_link_map'] = title_link_map

    # 이슈 연속성 추적 + 표준화 갭 저장
    recurring = track_issue_continuity(
        analysis_result.get('key_issues', []), title_link_map, report_type='monthly'
    )
    save_standardization_gaps(analysis_result.get('key_issues', []), report_type='monthly')
    analysis_result['recurring_issues'] = recurring

    log_info(f"  ✅ 분석 완료: {len(analysis_result.get('key_issues', []))}개 핵심 이슈")
    return analysis_result


# ==============================================================================
# --- 공통 유틸 ---
# ==============================================================================

def _resolve_article_links(titles: List[str], title_link_map: Dict[str, str]) -> List[Dict]:
    """
    AI가 반환한 기사 제목 목록을 {title, link} 형태로 변환.
    정확 매칭 우선, 부분 매칭 fallback.
    """
    result = []
    keyed = None
    for title in titles:
        link = title_link_map.get(title, '')
        if not link:
            if keyed is None:
                keyed = [(_title_match_key(t), l) for t, l in title_link_map.items() if l]
            link = _best_link_by_title(title, keyed)
        result.append({'title': title, 'link': link})
    return result


def _title_match_key(title: str) -> str:
    """제목 비교용 키: ' - 매체명' 꼬리, 기호·공백을 지우고 소문자로."""
    text = re.sub(r'\s+[-|–]\s+[^-|–]{1,25}$', '', str(title or '')).lower()
    return re.sub(r'[^0-9a-z가-힣]', '', text)


def _best_link_by_title(title: str, keyed: List[Tuple[str, str]], threshold: float = 0.6) -> str:
    """AI가 다시 쓴 기사 제목(말줄임·문장부호·매체명 차이)에 가장 가까운 원 기사 링크.
    예전엔 앞 20자 포함 여부만 봐서 3번째 이슈부터 링크가 자주 비었다(2026-11-27).
    1) 정규화 키 일치 2) 한쪽이 다른 쪽을 포함(8자 이상) 3) 유사도 threshold 이상 중 최고점."""
    from difflib import SequenceMatcher

    key = _title_match_key(title)
    if len(key) < 6:
        return ''
    best_link, best_score = '', 0.0
    for other, link in keyed:
        if len(other) < 6:
            continue
        if other == key:
            return link
        if min(len(key), len(other)) >= 8 and (key in other or other in key):
            score = 0.95
        else:
            score = SequenceMatcher(None, key, other).ratio()
        if score > best_score:
            best_link, best_score = link, score
    return best_link if best_score >= threshold else ''


def _bullet_lines(value) -> List[str]:
    """
    문자열 또는 리스트를 개조식 라인 목록으로 정규화.
    이미 "ㅇ"로 시작하면 그대로, 아니면 앞에 "ㅇ " 붙임.
    """
    if isinstance(value, str):
        lines = [v.strip() for v in value.split('\n') if v.strip()]
    elif isinstance(value, list):
        lines = [str(v).strip() for v in value if str(v).strip()]
    else:
        return []
    return [l if l.startswith('ㅇ') else f'ㅇ {l}' for l in lines]


# ==============================================================================
# --- 구글 문서 생성 ---
# ==============================================================================

@performance_monitor
def generate_trend_report_doc(analysis_result: Dict, report_type: str = 'weekly') -> Tuple[str, str]:
    """트렌드 분석 결과를 구글 문서로 생성 (개조식 포맷)"""
    from news_engine import get_google_docs_service

    period_name = "주간" if report_type == 'weekly' else "월간"
    today = datetime.datetime.now().strftime('%Y년 %m월 %d일')
    report_title = f"[TTA] {period_name} ICT 트렌드 분석 리포트 ({today})"

    log_info(f"📝 구글 문서 생성 중: {report_title}")

    try:
        from news_engine import REPORT_FOLDER_ID
        docs_service, drive_service = get_google_docs_service()
        # 공유 드라이브 폴더에 직접 생성
        _f = drive_service.files().create(
            body={
                'name': report_title,
                'mimeType': 'application/vnd.google-apps.document',
                'parents': [REPORT_FOLDER_ID],
            },
            supportsAllDrives=True,
            fields='id',
        ).execute(num_retries=GOOGLE_API_RETRIES)
        doc_id = _f['id']
        doc_url = f"https://docs.google.com/document/d/{doc_id}/edit"

        title_link_map = analysis_result.get('title_link_map', {})
        stats = analysis_result.get('statistics', {})
        chain = analysis_result.get('_analysis_chain', 'AI 자동 분석')

        # ── 문서 내용 블록 구성 (역순 삽입이므로 아래서부터 쌓임) ─────────────
        blocks = []

        def add(text: str):
            blocks.append({'insertText': {'location': {'index': 1}, 'text': text}})

        # 푸터
        add(
            "\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "한국정보통신기술협회(TTA)\n"
            f"분석 체계: {chain}\n"
            "본 보고서는 IRONAGE AI Analytics System으로 자동 생성되었습니다.\n"
        )

        # 다음 주 관찰 포인트 (주간 전용)
        if report_type == 'weekly':
            next_watch = analysis_result.get('next_week_watch', [])
            if next_watch:
                nw_text = "📅 다음 주 관찰 포인트\n\n"
                for item in next_watch:
                    nw_text += f"  • {item}\n"
                nw_text += "\n"
                add(nw_text)

        # 향후 전망
        outlook = _bullet_lines(analysis_result.get('outlook', []))
        if outlook:
            add("🔮 향후 전망\n\n" + "\n".join(outlook) + "\n\n")

        # 인사이트
        insights = _bullet_lines(analysis_result.get('insights', []))
        if insights:
            add("💡 인사이트\n\n" + "\n".join(insights) + "\n\n")

        # 월간 전용 섹션
        if report_type == 'monthly':
            # 표준화 집중 영역
            sf_list = analysis_result.get('standardization_focus', [])
            if sf_list:
                sf_text = "📐 표준화 집중 영역\n\n"
                for sf in sf_list:
                    sf_text += f"■ {sf.get('area', '')}\n"
                    for line in _bullet_lines(sf.get('reason', [])):
                        sf_text += f"  {line}\n"
                    sf_text += "\n"
                add(sf_text)

            # 시장 인사이트
            market = _bullet_lines(analysis_result.get('market_insights', []))
            if market:
                add("💼 시장 인사이트\n\n" + "\n".join(market) + "\n\n")

        # 트렌드 분석
        trends = analysis_result.get('trends', [])
        if trends:
            trend_text = "📍 트렌드 분석\n\n"
            for i, trend in enumerate(trends, 1):
                trend_text += f"{i}. {trend.get('trend', '')}\n"
                for line in _bullet_lines(trend.get('description', [])):
                    trend_text += f"   {line}\n"
                for line in _bullet_lines(trend.get('prediction', [])):
                    trend_text += f"   {line}\n"
                related = _resolve_article_links(trend.get('related_articles', []), title_link_map)
                if related:
                    trend_text += "   [관련 뉴스]\n"
                    for art in related:
                        link_str = f" ({art['link']})" if art['link'] else ""
                        trend_text += f"   - {art['title']}{link_str}\n"
                trend_text += "\n"
            add(trend_text)

        # 연속 이슈 알림 섹션
        recurring = analysis_result.get('recurring_issues', [])
        if recurring:
            rec_text = "⚠️ 연속 등장 이슈 (주의 필요)\n\n"
            for r in recurring:
                arrow = {'상승': '📈', '유지': '➡️', '하락': '📉', '신규': '🆕'}.get(
                    r.get('trend_direction', ''), '•')
                rec_text += (
                    f"  • {r['title']} "
                    f"[{r['occurrence_count']}회 연속 / 중요도: {r['impact_level']} / "
                    f"추세: {arrow}{r.get('trend_direction','')} / "
                    f"최초: {r.get('first_seen','')}]\n"
                )
            rec_text += "\n"
            add(rec_text)

        # 핵심 이슈
        issues = analysis_result.get('key_issues', [])
        if issues:
            issue_text = "🔥 핵심 이슈 TOP 5\n\n"
            for i, issue in enumerate(issues, 1):
                level = issue.get('impact_level', issue.get('importance', '하'))
                level_mark = "🔴" if level == '상' else "🟡" if level == '중' else "🟢"
                issue_text += f"{i}. {level_mark} {issue.get('title', '')} [영향도: {level}]\n"
                if issue.get('summary'):
                    issue_text += f"   ▶ {issue['summary']}\n"
                if issue.get('why_important'):
                    issue_text += f"   ㅇ [중요한 이유] {issue['why_important']}\n"
                if issue.get('article_count'):
                    issue_text += f"   ㅇ [관련 기사 수] {issue['article_count']}건\n"
                if issue.get('related_entities'):
                    issue_text += f"   ㅇ [관련 기업/국가] {', '.join(issue['related_entities'])}\n"
                if issue.get('standardization_keywords'):
                    issue_text += f"   ㅇ [표준화 키워드] {', '.join(issue['standardization_keywords'])}\n"
                for line in _bullet_lines(issue.get('description', [])):
                    issue_text += f"   {line}\n"
                if issue.get('standardization_gap'):
                    issue_text += f"   ㅇ [표준화 공백] {issue['standardization_gap']}\n"
                if issue.get('tta_action_item'):
                    issue_text += f"   ㅇ [TTA 대응] {issue['tta_action_item']}\n"
                if issue.get('weekly_evolution'):
                    issue_text += f"   ㅇ [이슈 추이] {issue['weekly_evolution']}\n"
                if issue.get('tta_strategic_direction'):
                    issue_text += f"   ㅇ [전략 방향] {issue['tta_strategic_direction']}\n"
                related = _resolve_article_links(issue.get('related_articles', []), title_link_map)
                if related:
                    issue_text += "   [관련 뉴스]\n"
                    for art in related:
                        link_str = f" ({art['link']})" if art['link'] else ""
                        issue_text += f"   - {art['title']}{link_str}\n"
                issue_text += "\n"
            add(issue_text)

        # 주요 기업 활동 (주간 전용)
        if report_type == 'weekly':
            company_acts = analysis_result.get('company_activities', [])
            if company_acts:
                ca_text = "🏢 주요 기업 활동\n\n"
                for ca in company_acts:
                    ca_text += f"  • {ca.get('company', '')}: {ca.get('activity', '')}\n"
                ca_text += "\n"
                add(ca_text)

        # 국가별 동향 (주간 전용)
        if report_type == 'weekly':
            ct_list = analysis_result.get('country_trends', [])
            if ct_list:
                ct_text = "🌏 국가별 동향\n\n"
                for ct in ct_list:
                    ct_text += f"  • {ct.get('country', '')}: {ct.get('trend', '')}\n"
                ct_text += "\n"
                add(ct_text)

        # 급등 키워드 (주간 전용)
        if report_type == 'weekly':
            surge_kw = analysis_result.get('surge_keywords', [])
            if surge_kw:
                add("📈 급등 키워드\n\n" + "\n".join(f"  • {kw}" for kw in surge_kw) + "\n\n")

        # 통계
        stats_text = (
            "📈 주요 통계\n\n"
            f"ㅇ 전체 기사 수: {stats.get('total_articles', 0)}개\n"
            f"ㅇ 분석 완료: {stats.get('analyzed_articles', 0)}개\n"
            f"ㅇ 평균 품질 점수: {stats.get('avg_quality_score', 0)}\n"
            f"ㅇ 주요 출처: {', '.join(list(stats.get('source_distribution', {}).keys())[:5])}\n\n"
        )
        add(stats_text)

        # Executive Summary + 한 줄 요약
        one_line = analysis_result.get('one_line_summary', '')
        summary_lines = _bullet_lines(analysis_result.get('executive_summary', ''))
        summary_text = "📊 Executive Summary\n\n"
        if one_line:
            summary_text += f"▶ {one_line}\n\n"
        summary_text += "\n".join(summary_lines) + "\n\n"
        add(summary_text)

        # 제목 헤더
        add(f"{period_name} ICT 트렌드 분석 리포트\n{today}\n\n")

        # 역순 삽입 실행
        docs_service.documents().batchUpdate(
            documentId=doc_id,
            body={'requests': blocks[::-1]}
        ).execute(num_retries=GOOGLE_API_RETRIES)

        # 공유 설정 (공유 드라이브 파일은 supportsAllDrives=True 필수)
        try:
            drive_service.permissions().create(
                fileId=doc_id,
                body={'type': 'anyone', 'role': 'reader'},
                supportsAllDrives=True,
            ).execute(num_retries=GOOGLE_API_RETRIES)
        except Exception as pe:
            log_warning(f"  ⚠️ 공유 설정 실패 (문서는 생성됨): {pe}")

        log_info("  ✅ 공유 드라이브 폴더에 구글 문서 생성 완료")
        return doc_url, report_title

    except Exception as e:
        log_error(f"❌ 구글 문서 생성 실패: {e}")
        return None, None


# ==============================================================================
# --- 이메일 발송 ---
# ==============================================================================

@performance_monitor
def send_trend_report_email(
    report_title: str,
    analysis_result: Dict,
    doc_url: str,
    report_type: str = 'weekly',
    receivers: list = None,
):
    """트렌드 보고서 HTML 이메일 발송 (개조식, 링크 포함)"""
    from news_engine import SENDER_EMAIL, GMAIL_PASSWORD, RECEIVER_EMAIL
    import os
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formatdate

    log_info("📧 트렌드 보고서 이메일 발송 중...")

    portal_url = os.environ.get("TTA_PORTAL_URL", "https://tta-radar.streamlit.app")

    period_name = "주간" if report_type == 'weekly' else "월간"
    stats = analysis_result.get('statistics', {})
    title_link_map = analysis_result.get('title_link_map', {})
    chain = analysis_result.get('_analysis_chain', 'AI 자동 분석')

    end_date = datetime.datetime.now()
    days = stats.get('period_days', 7)
    start_date = end_date - datetime.timedelta(days=days)
    period_text = f"{start_date.strftime('%Y.%m.%d')} - {end_date.strftime('%Y.%m.%d')}"

    # ── 헬퍼: 개조식 리스트 → HTML <ul> ─────────────────────────────────────
    def bullets_to_html(value, cls: str = '') -> str:
        lines = _bullet_lines(value)
        if not lines:
            return ''
        cls_attr = f' class="{cls}"' if cls else ''
        items = ''.join(f'<li{cls_attr}>{l[2:] if l.startswith("ㅇ ") else l}</li>' for l in lines)
        return f'<ul class="bullet-list">{items}</ul>'

    def related_articles_html(titles: List[str]) -> str:
        if not titles:
            return ''
        items = []
        for art in _resolve_article_links(titles, title_link_map):
            if art['link']:
                items.append(
                    f'<li><a href="{art["link"]}" target="_blank" class="news-link">'
                    f'{art["title"]}</a></li>'
                )
            else:
                items.append(f'<li class="news-link-plain">{art["title"]}</li>')
        return (
            '<div class="related-news">'
            '<span class="related-label">📰 관련 뉴스</span>'
            f'<ul>{"".join(items)}</ul>'
            '</div>'
        )

    # ── CSS ─────────────────────────────────────────────────────────────────
    css = """
        body { font-family:'Malgun Gothic','Segoe UI',sans-serif; line-height:1.7; color:#333;
               max-width:820px; margin:0 auto; padding:20px; background:#f5f7fa; }
        .header { background:linear-gradient(135deg,#667eea,#764ba2); color:white;
                  padding:40px 30px; border-radius:15px; text-align:center; margin-bottom:30px; }
        .header h1 { margin:0; font-size:26px; font-weight:700; }
        .header .period { margin-top:8px; font-size:14px; opacity:.9; }
        .header .chain { margin-top:6px; font-size:12px; opacity:.75; font-style:italic; }
        .stats-row { display:table; width:100%; border-collapse:separate; border-spacing:10px;
                     background:white; border-radius:12px; padding:15px; margin:20px 0;
                     box-shadow:0 2px 8px rgba(0,0,0,.07); }
        .stat-cell { display:table-cell; text-align:center; background:#f0f4ff;
                     border-radius:10px; padding:14px 10px; width:25%; }
        .stat-label { font-size:12px; color:#6c757d; font-weight:500; margin-bottom:4px; }
        .stat-value { font-size:28px; font-weight:700; color:#667eea; }
        .summary-box { background:#fff8e1; border:2px solid #ffc107; border-radius:12px;
                       padding:22px; margin:20px 0; }
        .summary-box h2 { margin:0 0 12px; font-size:17px; color:#e65100; }
        .bullet-list { margin:6px 0 6px 18px; padding:0; }
        .bullet-list li { margin-bottom:5px; font-size:14px; line-height:1.7; }
        .section { background:white; border-radius:12px; padding:22px; margin:20px 0;
                   box-shadow:0 2px 8px rgba(0,0,0,.07); }
        .section-title { font-size:19px; font-weight:700; color:#2c3e50; margin:0 0 16px;
                         padding-bottom:8px; border-bottom:3px solid #667eea; }
        .issue-card { border-radius:10px; padding:18px; margin:12px 0;
                      box-shadow:0 1px 6px rgba(0,0,0,.07); }
        .issue-card.high { border-left:5px solid #dc3545; }
        .issue-card.medium { border-left:5px solid #ffc107; }
        .issue-card.low { border-left:5px solid #28a745; }
        .issue-title { font-size:16px; font-weight:700; color:#2c3e50; margin-bottom:10px; }
        .meta-row { display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; padding-top:10px;
                    border-top:1px solid #e9ecef; }
        .meta-tag { font-size:12px; background:#f0f4ff; border-radius:20px;
                    padding:3px 10px; color:#555; }
        .trend-card { background:#f0f4ff; border-left:4px solid #667eea; border-radius:8px;
                      padding:16px; margin:10px 0; }
        .trend-title { font-size:15px; font-weight:700; color:#1a237e; margin-bottom:8px; }
        .tech-card { background:#f1f8e9; border-left:4px solid #43a047; border-radius:8px;
                     padding:14px; margin:10px 0; }
        .tech-title { font-size:14px; font-weight:700; color:#2e7d32; margin-bottom:6px; }
        .related-news { margin-top:10px; padding:10px 12px; background:#fafafa;
                        border-radius:6px; border:1px solid #e0e0e0; }
        .related-label { font-size:12px; font-weight:600; color:#667eea; }
        .related-news ul { margin:4px 0 0 16px; padding:0; }
        .related-news li { font-size:12px; margin-bottom:3px; }
        .news-link { color:#667eea; text-decoration:none; }
        .news-link:hover { text-decoration:underline; }
        .news-link-plain { color:#555; }
        .insight-box { background:#e8f5e9; border-radius:10px; padding:18px; margin:16px 0; }
        .outlook-box { background:#fce4ec; border-radius:10px; padding:18px; margin:16px 0; }
        .doc-btn { display:inline-block; background:linear-gradient(135deg,#667eea,#764ba2);
                   color:white; padding:14px 32px; text-decoration:none; border-radius:25px;
                   font-weight:600; margin:25px 8px; box-shadow:0 4px 14px rgba(102,126,234,.4); }
        .portal-btn { display:inline-block; background:#ffffff; color:#667eea;
                      border:2px solid #667eea; padding:12px 30px; text-decoration:none;
                      border-radius:25px; font-weight:600; margin:25px 8px; }
        .footer { margin-top:40px; padding:25px; background:linear-gradient(135deg,#2c3e50,#34495e);
                  border-radius:12px; text-align:center; color:white; font-size:13px; }
        .one-line-summary { background:rgba(255,255,255,.15); border-radius:8px;
                            padding:10px 16px; margin-top:12px; font-size:15px;
                            font-weight:600; letter-spacing:-.3px; }
        .keyword-wrap { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }
        .keyword-tag { background:#e8eaf6; color:#3949ab; border-radius:20px;
                       padding:4px 14px; font-size:13px; font-weight:600; }
        .country-row { display:flex; align-items:flex-start; padding:8px 0;
                       border-bottom:1px solid #f0f0f0; font-size:14px; }
        .country-name { min-width:60px; font-weight:700; color:#2c3e50; margin-right:12px; }
        .company-row { display:flex; align-items:flex-start; padding:7px 0;
                       border-bottom:1px solid #f0f0f0; font-size:14px; }
        .company-name { min-width:100px; font-weight:700; color:#1565c0; margin-right:12px; }
        .watch-list { list-style:none; padding:0; margin:0; }
        .watch-list li { padding:7px 0 7px 24px; position:relative; font-size:14px;
                         border-bottom:1px dashed #e0e0e0; }
        .watch-list li::before { content:"👁"; position:absolute; left:0; }
        .issue-summary { font-size:14px; font-weight:600; color:#333; margin-bottom:4px; }
        .issue-why { font-size:13px; color:#555; margin-bottom:6px; padding:6px 10px;
                     background:#fffde7; border-left:3px solid #ffc107; border-radius:4px; }
        .issue-meta-badges { display:flex; flex-wrap:wrap; gap:6px; margin:6px 0; }
        .badge { font-size:12px; border-radius:4px; padding:2px 8px; }
        .badge-count { background:#e3f2fd; color:#1565c0; }
        .badge-entity { background:#f3e5f5; color:#6a1b9a; }
        .badge-stdkw { background:#e8f5e9; color:#2e7d32; }
    """

    # ── 급등 키워드 HTML (주간 전용) ─────────────────────────────────────────
    def surge_keywords_html() -> str:
        if report_type != 'weekly':
            return ''
        kws = analysis_result.get('surge_keywords', [])
        if not kws:
            return ''
        tags = ''.join(f'<span class="keyword-tag">{kw}</span>' for kw in kws)
        return (
            '<div class="section">'
            '<div class="section-title">📈 급등 키워드</div>'
            f'<div class="keyword-wrap">{tags}</div>'
            '</div>'
        )

    # ── 국가별 동향 HTML (주간 전용) ─────────────────────────────────────────
    def country_trends_html() -> str:
        if report_type != 'weekly':
            return ''
        ct = analysis_result.get('country_trends', [])
        if not ct:
            return ''
        rows = ''.join(
            f'<div class="country-row">'
            f'<span class="country-name">{c.get("country","")}</span>'
            f'<span>{c.get("trend","")}</span>'
            f'</div>'
            for c in ct
        )
        return (
            '<div class="section">'
            '<div class="section-title">🌏 국가별 동향</div>'
            f'{rows}'
            '</div>'
        )

    # ── 주요 기업 활동 HTML (주간 전용) ──────────────────────────────────────
    def company_activities_html() -> str:
        if report_type != 'weekly':
            return ''
        ca = analysis_result.get('company_activities', [])
        if not ca:
            return ''
        rows = ''.join(
            f'<div class="company-row">'
            f'<span class="company-name">{c.get("company","")}</span>'
            f'<span>{c.get("activity","")}</span>'
            f'</div>'
            for c in ca
        )
        return (
            '<div class="section">'
            '<div class="section-title">🏢 주요 기업 활동</div>'
            f'{rows}'
            '</div>'
        )

    # ── 다음 주 관찰 포인트 HTML (주간 전용) ─────────────────────────────────
    def next_week_watch_html() -> str:
        if report_type != 'weekly':
            return ''
        nw = analysis_result.get('next_week_watch', [])
        if not nw:
            return ''
        items = ''.join(f'<li>{item}</li>' for item in nw)
        return (
            '<div class="section" style="border-left:4px solid #43a047;">'
            '<div class="section-title" style="border-bottom:3px solid #43a047;">📅 다음 주 관찰 포인트</div>'
            f'<ul class="watch-list">{items}</ul>'
            '</div>'
        )

    # ── 연속 이슈 HTML ──────────────────────────────────────────────────────
    def recurring_html() -> str:
        recurring = analysis_result.get('recurring_issues', [])
        if not recurring:
            return ''
        rows = ''
        for r in recurring:
            arrow = {'상승': '📈', '유지': '➡️', '하락': '📉', '신규': '🆕'}.get(
                r.get('trend_direction', ''), '')
            rows += (
                f'<tr>'
                f'<td style="padding:6px 10px;border-bottom:1px solid #e0e0e0;">{r["title"]}</td>'
                f'<td style="padding:6px 10px;border-bottom:1px solid #e0e0e0;text-align:center;">'
                f'{r["occurrence_count"]}회</td>'
                f'<td style="padding:6px 10px;border-bottom:1px solid #e0e0e0;text-align:center;">'
                f'{r["impact_level"]}</td>'
                f'<td style="padding:6px 10px;border-bottom:1px solid #e0e0e0;text-align:center;">'
                f'{arrow} {r.get("trend_direction","")}</td>'
                f'<td style="padding:6px 10px;border-bottom:1px solid #e0e0e0;text-align:center;color:#888;">'
                f'{r.get("first_seen","")}</td>'
                f'</tr>'
            )
        return (
            '<div class="section" style="border-left:5px solid #ff9800;">'
            '<div class="section-title" style="border-bottom:3px solid #ff9800;">⚠️ 연속 등장 이슈</div>'
            '<table style="width:100%;border-collapse:collapse;font-size:13px;">'
            '<thead><tr style="background:#fff3e0;">'
            '<th style="padding:6px 10px;text-align:left;">이슈</th>'
            '<th style="padding:6px 10px;">등장 횟수</th>'
            '<th style="padding:6px 10px;">중요도</th>'
            '<th style="padding:6px 10px;">추세</th>'
            '<th style="padding:6px 10px;">최초 감지</th>'
            '</tr></thead>'
            f'<tbody>{rows}</tbody>'
            '</table></div>'
        )

    # ── 핵심 이슈 HTML ───────────────────────────────────────────────────────
    def issues_html() -> str:
        html = ''
        for i, issue in enumerate(analysis_result.get('key_issues', [])[:7], 1):
            level = issue.get('impact_level', issue.get('importance', '하'))
            level_cls = 'high' if level == '상' else 'medium' if level == '중' else 'low'
            level_mark = '🔴' if level == '상' else '🟡' if level == '중' else '🟢'

            # 요약 + 중요한 이유
            summary_html = (
                f'<div class="issue-summary">{issue["summary"]}</div>'
                if issue.get('summary') else ''
            )
            why_html = (
                f'<div class="issue-why">💡 {issue["why_important"]}</div>'
                if issue.get('why_important') else ''
            )

            # 배지: 기사수 / 기업·국가 / 표준화 키워드
            badges = ''
            if issue.get('article_count'):
                badges += f'<span class="badge badge-count">📰 관련 기사 {issue["article_count"]}건</span>'
            for ent in (issue.get('related_entities') or [])[:4]:
                badges += f'<span class="badge badge-entity">{ent}</span>'
            for kw in (issue.get('standardization_keywords') or [])[:3]:
                badges += f'<span class="badge badge-stdkw">🔖 {kw}</span>'
            badges_html = f'<div class="issue-meta-badges">{badges}</div>' if badges else ''

            # 기존 메타 태그 (TTA 대응, 표준화 공백)
            meta_parts = []
            if issue.get('tta_action_item'):
                meta_parts.append(f'<span class="meta-tag">💼 {issue["tta_action_item"][:40]}…</span>')
            if issue.get('standardization_gap'):
                meta_parts.append(f'<span class="meta-tag">📋 {issue["standardization_gap"][:40]}…</span>')
            if issue.get('tta_strategic_direction'):
                meta_parts.append(f'<span class="meta-tag">🎯 {issue["tta_strategic_direction"][:40]}…</span>')
            meta_html = f'<div class="meta-row">{"".join(meta_parts)}</div>' if meta_parts else ''

            html += (
                f'<div class="issue-card {level_cls}">'
                f'<div class="issue-title">{i}. {level_mark} {issue.get("title","")} <small style="color:#888;font-size:13px;">[영향도: {level}]</small></div>'
                f'{summary_html}'
                f'{why_html}'
                f'{badges_html}'
                f'{bullets_to_html(issue.get("description",[]))}'
                f'{meta_html}'
                f'{related_articles_html(issue.get("related_articles",[]))}'
                f'</div>'
            )
        return html

    # ── 트렌드 HTML ──────────────────────────────────────────────────────────
    def trends_html() -> str:
        html = ''
        for i, trend in enumerate(analysis_result.get('trends', [])[:5], 1):
            prediction_html = bullets_to_html(trend.get('prediction', []))
            html += (
                f'<div class="trend-card">'
                f'<div class="trend-title">Trend {i}. {trend.get("trend","")}</div>'
                f'{bullets_to_html(trend.get("description",[]))}'
                f'{prediction_html}'
                f'{related_articles_html(trend.get("related_articles",[]))}'
                f'</div>'
            )
        return html

    # ── 월간 전용 HTML ───────────────────────────────────────────────────────
    def monthly_extra_html() -> str:
        if report_type != 'monthly':
            return ''
        html = ''
        sf = analysis_result.get('standardization_focus', [])
        if sf:
            items = ''.join(
                f'<li><strong>{s.get("area","")}</strong><br>{bullets_to_html(s.get("reason",[]))}</li>'
                for s in sf
            )
            html += (
                '<div class="section">'
                '<div class="section-title">📐 표준화 집중 영역</div>'
                f'<ul style="padding-left:18px;">{items}</ul>'
                '</div>'
            )
        market = analysis_result.get('market_insights', [])
        if market:
            html += (
                '<div class="section">'
                '<div class="section-title">💼 시장 인사이트</div>'
                f'{bullets_to_html(market)}'
                '</div>'
            )
        return html

    # ── 전체 HTML 조립 ────────────────────────────────────────────────────────
    html_body = f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><style>{css}</style></head>
<body>

<div class="header">
  <h1>📊 {period_name} ICT 트렌드 분석 리포트</h1>
  <div class="period">분석 기간: {period_text}</div>
  <div class="chain">분석 체계: {chain}</div>
  {f'<div class="one-line-summary">{analysis_result.get("one_line_summary","")}</div>' if analysis_result.get("one_line_summary") else ''}
</div>

<div class="stats-row">
  <div class="stat-cell"><div class="stat-label">전체 기사</div><div class="stat-value">{stats.get('total_articles',0)}</div></div>
  <div class="stat-cell"><div class="stat-label">분석 완료</div><div class="stat-value">{stats.get('analyzed_articles',0)}</div></div>
  <div class="stat-cell"><div class="stat-label">분석 기간</div><div class="stat-value">{stats.get('period_days',0)}일</div></div>
  <div class="stat-cell"><div class="stat-label">평균 품질</div><div class="stat-value">{stats.get('avg_quality_score',0)}</div></div>
</div>

<div class="summary-box">
  <h2>📌 Executive Summary</h2>
  {bullets_to_html(analysis_result.get('executive_summary',''))}
</div>

{surge_keywords_html()}

<div class="section">
  <div class="section-title">🔥 핵심 이슈 TOP 5</div>
  {issues_html()}
</div>

{recurring_html()}

{country_trends_html()}

{company_activities_html()}

<div class="section">
  <div class="section-title">📍 트렌드 분석</div>
  {trends_html()}
</div>

{monthly_extra_html()}

<div class="insight-box">
  <div class="section-title" style="border-bottom:2px solid #43a047;">🧠 인사이트</div>
  {bullets_to_html(analysis_result.get('insights',[]))}
</div>

{next_week_watch_html()}

<div class="outlook-box">
  <div class="section-title" style="border-bottom:2px solid #e91e63;">🔮 향후 전망</div>
  {bullets_to_html(analysis_result.get('outlook',[]))}
</div>

<div style="text-align:center;">
  <a href="{doc_url}" class="doc-btn" target="_blank">📄 전체 보고서 보기 (Google Docs)</a>
  <a href="{portal_url}" class="portal-btn" target="_blank">📡 TTA Radar 포털에서 보기</a>
</div>

<div class="footer">
  <strong>한국정보통신기술협회(TTA)</strong><br>
  본 리포트는 IRONAGE AI Analytics System (v5.0)을 통해 자동 생성되었습니다.<br>
  © {datetime.datetime.now().year} TTA. All rights reserved.
</div>

</body></html>"""

    # ── 발송 ─────────────────────────────────────────────────────────────────
    msg = MIMEMultipart("alternative")
    msg["Subject"] = report_title
    msg["From"] = SENDER_EMAIL
    actual_receivers = list(receivers) if receivers else list(RECEIVER_EMAIL)
    msg["To"] = ", ".join(actual_receivers)
    msg["Date"] = formatdate(localtime=True)
    msg.attach(MIMEText(html_body, 'html', 'utf-8'))

    try:
        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(SENDER_EMAIL, GMAIL_PASSWORD)
        server.sendmail(SENDER_EMAIL, actual_receivers, msg.as_string())
        server.quit()
        log_info(f"  ✅ 이메일 발송 완료: {len(actual_receivers)}명")
    except Exception as e:
        log_error(f"❌ 이메일 발송 실패: {e}")


# ==============================================================================
# --- 이슈 연속성 추적 ---
# ==============================================================================

def _normalize_issue_key(title: str) -> str:
    """이슈 제목에서 비교용 키 추출 (공백·특수문자 제거, 소문자화)"""
    key = re.sub(r'[^\w가-힣]', '', title).lower()
    return key[:80]


@performance_monitor
def track_issue_continuity(
    current_issues: List[Dict],
    title_link_map: Dict[str, str],
    report_type: str = 'weekly',
) -> List[Dict]:
    """
    현재 이슈 목록을 IssueTracker DB에 기록하고,
    과거에 이미 등장한 이슈(연속 이슈)를 감지하여 반환한다.

    Returns:
        List[Dict]: 연속 등장 이슈 목록 (occurrence_count >= 2)
    """
    log_info("📌 이슈 연속성 추적 중...")
    now = datetime.datetime.now(datetime.timezone.utc)
    week_num = now.isocalendar()[1]
    escalated = []

    try:
        with get_db_session() as session:
            for issue in current_issues:
                key = _normalize_issue_key(issue.get('title', ''))
                if not key:
                    continue

                related_json = json.dumps(
                    _resolve_article_links(issue.get('related_articles', []), title_link_map),
                    ensure_ascii=False
                )
                level = issue.get('impact_level', issue.get('importance', '하'))

                existing = session.query(IssueTracker).filter_by(
                    issue_key=key
                ).order_by(IssueTracker.last_seen.desc()).first()

                if existing:
                    # 같은 주에 이미 기록됐으면 중복 방지
                    if existing.week_number == week_num and existing.report_type == report_type:
                        continue
                    existing.occurrence_count += 1
                    existing.last_seen = now
                    existing.week_number = week_num
                    existing.impact_level = level
                    existing.title = issue.get('title', existing.title)
                    existing.related_articles_json = related_json
                    existing.tta_action = issue.get('tta_action_item', existing.tta_action)

                    # 중요도 변화에 따른 추세 방향
                    _level_score = {'상': 3, '중': 2, '하': 1}
                    old_score = _level_score.get(existing.impact_level or '하', 1)
                    new_score = _level_score.get(level, 1)
                    existing.trend_direction = (
                        '상승' if new_score > old_score else
                        '하락' if new_score < old_score else '유지'
                    )

                    if existing.occurrence_count >= 2:
                        escalated.append({
                            'title': existing.title,
                            'occurrence_count': existing.occurrence_count,
                            'first_seen': existing.first_seen.strftime('%Y-%m-%d') if existing.first_seen else '',
                            'impact_level': level,
                            'trend_direction': existing.trend_direction,
                        })
                else:
                    session.add(IssueTracker(
                        issue_key=key,
                        title=issue.get('title', ''),
                        description=str(issue.get('description', '')),
                        impact_level=level,
                        report_type=report_type,
                        report_date=now,
                        week_number=week_num,
                        occurrence_count=1,
                        first_seen=now,
                        last_seen=now,
                        related_articles_json=related_json,
                        tta_action=issue.get('tta_action_item', ''),
                        trend_direction='신규',
                    ))

        log_info(f"  ✅ 이슈 추적 완료 — 연속 이슈 {len(escalated)}개 감지")
    except Exception as e:
        log_error(f"❌ 이슈 연속성 추적 실패: {e}")

    return escalated


def load_recurring_issues(min_count: int = 2, limit: int = 20) -> List[Dict]:
    """DB에서 반복 등장 이슈 목록 조회 (대시보드용)"""
    try:
        with get_db_session() as session:
            rows = (
                session.query(IssueTracker)
                .filter(IssueTracker.occurrence_count >= min_count)
                .order_by(IssueTracker.occurrence_count.desc(), IssueTracker.last_seen.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    'title': r.title,
                    'impact_level': r.impact_level,
                    'occurrence_count': r.occurrence_count,
                    'first_seen': r.first_seen.strftime('%Y-%m-%d') if r.first_seen else '',
                    'last_seen': r.last_seen.strftime('%Y-%m-%d') if r.last_seen else '',
                    'trend_direction': r.trend_direction,
                    'tta_action': r.tta_action,
                }
                for r in rows
            ]
    except Exception as e:
        log_error(f"❌ 반복 이슈 조회 실패: {e}")
        return []


# ==============================================================================
# --- 표준화 갭 누적 저장 ---
# ==============================================================================

@performance_monitor
def _naive_utc(value):
    """시간대가 있으면 UTC로 바꾼 뒤 시간대를 떼고, 없으면 UTC로 보고 그대로 둔다."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def save_standardization_gaps(key_issues: List[Dict], report_type: str = 'weekly'):
    """
    핵심 이슈에서 표준화 공백(standardization_gap) 정보를 추출하여
    StandardizationGap 테이블에 누적 저장한다.
    """
    log_info("📐 표준화 갭 저장 중...")
    # DateTime 칼럼은 시간대 없이(UTC 기준) 저장·조회된다. 예전엔 시간대 있는 now에서
    # 조회한 naive first_detected를 빼다 TypeError가 나 그 회차 저장이 통째로 취소됐다
    # (기존 공백 영역이 하나라도 다시 나오면 매번 실패, 2026-11-30 발견).
    now = _naive_utc(datetime.datetime.now(datetime.timezone.utc))
    saved = 0

    try:
        with get_db_session() as session:
            for issue in key_issues:
                gap_text = issue.get('standardization_gap', '').strip()
                if not gap_text or gap_text == 'N/A':
                    continue

                gap_key = re.sub(r'[^\w가-힣]', '', gap_text).lower()[:80]

                existing = session.query(StandardizationGap).filter(
                    StandardizationGap.area.like(f'%{gap_text[:30]}%')
                ).first()

                if existing:
                    existing.last_updated = now
                    existing.months_open = max(
                        0,
                        (now - (_naive_utc(existing.first_detected) or now)).days // 30
                    )
                    # 중요도 격상 시 업데이트
                    _prio = {'상': 3, '중': 2, '하': 1}
                    new_prio = issue.get('impact_level', '하')
                    if _prio.get(new_prio, 0) > _prio.get(existing.priority, 0):
                        existing.priority = new_prio
                else:
                    session.add(StandardizationGap(
                        area=gap_text[:300],
                        description=str(issue.get('description', '')),
                        source_issue_title=issue.get('title', '')[:500],
                        report_type=report_type,
                        report_date=now,
                        status='미해결',
                        priority=issue.get('impact_level', '중'),
                        months_open=0,
                        first_detected=now,
                        last_updated=now,
                    ))
                    saved += 1

        log_info(f"  ✅ 표준화 갭 저장 완료 — 신규 {saved}개")
    except Exception as e:
        log_error(f"❌ 표준화 갭 저장 실패: {e}")


def load_standardization_gaps(status: str = None, limit: int = 50) -> List[Dict]:
    """DB에서 표준화 갭 목록 조회 (대시보드용)"""
    try:
        with get_db_session() as session:
            q = session.query(StandardizationGap)
            if status:
                q = q.filter(StandardizationGap.status == status)
            rows = q.order_by(
                StandardizationGap.priority.desc(),
                StandardizationGap.months_open.desc()
            ).limit(limit).all()
            return [
                {
                    'id': r.id,
                    'area': r.area,
                    'priority': r.priority,
                    'status': r.status,
                    'months_open': r.months_open,
                    'source_issue': r.source_issue_title,
                    'first_detected': r.first_detected.strftime('%Y-%m-%d') if r.first_detected else '',
                    'last_updated': r.last_updated.strftime('%Y-%m-%d') if r.last_updated else '',
                    'resolution_note': r.resolution_note or '',
                }
                for r in rows
            ]
    except Exception as e:
        log_error(f"❌ 표준화 갭 조회 실패: {e}")
        return []


def update_gap_status(gap_id: int, status: str, resolution_note: str = ''):
    """표준화 갭 상태 업데이트"""
    try:
        with get_db_session() as session:
            gap = session.query(StandardizationGap).get(gap_id)
            if gap:
                gap.status = status
                gap.resolution_note = resolution_note
                gap.last_updated = datetime.datetime.now(datetime.timezone.utc)
        log_info(f"  ✅ 갭 #{gap_id} 상태 업데이트: {status}")
    except Exception as e:
        log_error(f"❌ 갭 상태 업데이트 실패: {e}")


# ==============================================================================
# --- 로컬 마크다운 보고서 저장 ---
# ==============================================================================

@performance_monitor
def save_report_to_markdown(
    analysis_result: Dict,
    report_type: str = 'weekly',
    auto_intel_state: Optional[Dict] = None
) -> Optional[str]:
    """
    트렌드 분석 결과를 마크다운 파일로 로컬 results/ 폴더에 저장한다.
    파일명 형식: results/[YYMMDD]_[보고서종류].md
    예: 260522_주간트렌드분석.md
    """
    import os
    from typing import Optional
    
    log_info("💾 로컬 마크다운 보고서 저장 중...")
    try:
        # 1. 디렉토리 생성
        output_dir = "results"
        os.makedirs(output_dir, exist_ok=True)
        
        # 2. 파일명 결정 ([YYMMDD]_[보고서종류].md)
        today_str = datetime.datetime.now().strftime('%y%m%d')  # YYMMDD
        
        if auto_intel_state:
            report_kind = "자율인텔리전스_주간" if report_type == 'weekly' else "자율인텔리전스_월간"
        else:
            report_kind = "주간트렌드분석" if report_type == 'weekly' else "월간인텔리전스"
            
        file_name = f"{today_str}_{report_kind}.md"
        file_path = os.path.join(output_dir, file_name)
        
        # 3. 마크다운 본문 구성
        period_name = "주간" if report_type == 'weekly' else "월간"
        today_full = datetime.datetime.now().strftime('%Y년 %m월 %d일')
        
        title_link_map = analysis_result.get('title_link_map', {})
        stats = analysis_result.get('statistics', {})
        chain = analysis_result.get('_analysis_chain', 'AI 자동 분석')
        
        md_lines = []
        md_lines.append(f"# [TTA] {period_name} ICT 트렌드 분석 보고서 ({today_full})")
        md_lines.append(f"\n- **분석 체계:** {chain}")
        
        if auto_intel_state and auto_intel_state.get('doc_url'):
            md_lines.append(f"- **구글 문서 링크:** [{auto_intel_state.get('doc_url')}]({auto_intel_state.get('doc_url')})")
        
        md_lines.append("\n---")
        
        # Executive Summary
        md_lines.append("\n## 📊 Executive Summary")
        summary_lines = _bullet_lines(analysis_result.get('executive_summary', ''))
        for line in summary_lines:
            md_lines.append(line)
            
        # 통계
        md_lines.append("\n## 📈 주요 통계")
        md_lines.append(f"- **전체 기사 수:** {stats.get('total_articles', 0)}개")
        md_lines.append(f"- **분석 완료 기사 수:** {stats.get('analyzed_articles', 0)}개")
        md_lines.append(f"- **평균 품질 점수:** {stats.get('avg_quality_score', 0)}")
        source_dist = stats.get('source_distribution', {})
        if source_dist:
            md_lines.append(f"- **주요 출처:** {', '.join(list(source_dist.keys())[:5])}")
            
        # 자율 인텔리전스 - 급등 엔티티 분석 추가
        if auto_intel_state and auto_intel_state.get('surges'):
            md_lines.append("\n## 📈 급등 엔티티 심층 분석 (자율 인텔리전스)")
            md_lines.append("\n### 【 이번 기간 급등 엔티티 】")
            type_label = {'company': '기업', 'tech': '기술', 'country': '국가'}
            for s in auto_intel_state['surges']:
                pct = s['pct_change']
                pct_str = f"+{pct*100:.0f}%" if pct != float('inf') else "신규 등장"
                label = type_label.get(s['node_type'], '')
                md_lines.append(f"- **{s['name']}** ({label}, {pct_str}): {s['prev_count']} → {s['curr_count']}회")
                
            if auto_intel_state.get('surge_narrative'):
                md_lines.append("\n### 【 AI 종합 분석 】")
                md_lines.append(auto_intel_state['surge_narrative'])
                
            if auto_intel_state.get('rag_context'):
                md_lines.append("\n### 【 엔티티별 RAG 심층 분석 】")
                for s in auto_intel_state['surges']:
                    rag = auto_intel_state['rag_context'].get(s['name'], {})
                    answer = rag.get('answer', '').strip()
                    if answer:
                        md_lines.append(f"\n#### **{s['name']}**")
                        md_lines.append(answer)
            md_lines.append("\n---")
            
        # 핵심 이슈
        md_lines.append("\n## 🔥 핵심 이슈")
        issues = analysis_result.get('key_issues', [])
        for i, issue in enumerate(issues, 1):
            level = issue.get('impact_level', issue.get('importance', '하'))
            level_mark = "🔴" if level == '상' else "🟡" if level == '중' else "🟢"
            md_lines.append(f"\n### {i}. {level_mark} {issue.get('title', '')} [영향도: {level}]")
            for line in _bullet_lines(issue.get('description', [])):
                md_lines.append(f"  {line}")
            if issue.get('standardization_gap'):
                md_lines.append(f"  - **[표준화 공백]** {issue['standardization_gap']}")
            if issue.get('tta_action_item'):
                md_lines.append(f"  - **[TTA 대응]** {issue['tta_action_item']}")
            if issue.get('weekly_evolution'):
                md_lines.append(f"  - **[이슈 추이]** {issue['weekly_evolution']}")
            if issue.get('tta_strategic_direction'):
                md_lines.append(f"  - **[전략 방향]** {issue['tta_strategic_direction']}")
            related = _resolve_article_links(issue.get('related_articles', []), title_link_map)
            if related:
                md_lines.append("  - **[관련 뉴스]**")
                for art in related:
                    link_str = f" ([링크]({art['link']}))" if art['link'] else ""
                    md_lines.append(f"    - {art['title']}{link_str}")
                    
        # 연속 이슈 알림 섹션
        recurring = analysis_result.get('recurring_issues', [])
        if recurring:
            md_lines.append("\n## ⚠️ 연속 등장 이슈 (주의 필요)")
            for r in recurring:
                arrow = {'상승': '📈', '유지': '➡️', '하락': '📉', '신규': '🆕'}.get(
                    r.get('trend_direction', ''), '•')
                md_lines.append(
                    f"- **{r['title']}** "
                    f"({r['occurrence_count']}회 연속 | 중요도: {r['impact_level']} | "
                    f"추세: {arrow} {r.get('trend_direction','')} | "
                    f"최초 감지: {r.get('first_seen','')})"
                )
                
        # 트렌드 분석
        trends = analysis_result.get('trends', [])
        if trends:
            md_lines.append("\n## 📍 트렌드 분석")
            for i, trend in enumerate(trends, 1):
                md_lines.append(f"\n### Trend {i}. {trend.get('trend', '')}")
                for line in _bullet_lines(trend.get('description', [])):
                    md_lines.append(f"  {line}")
                for line in _bullet_lines(trend.get('prediction', [])):
                    md_lines.append(f"  {line}")
                related = _resolve_article_links(trend.get('related_articles', []), title_link_map)
                if related:
                    md_lines.append("  - **[관련 뉴스]**")
                    for art in related:
                        link_str = f" ([링크]({art['link']}))" if art['link'] else ""
                        md_lines.append(f"    - {art['title']}{link_str}")
                        
        # 월간 전용 섹션
        if report_type == 'monthly':
            # 표준화 집중 영역
            sf_list = analysis_result.get('standardization_focus', [])
            if sf_list:
                md_lines.append("\n## 📐 표준화 집중 영역")
                for sf in sf_list:
                    md_lines.append(f"\n### ■ {sf.get('area', '')}")
                    for line in _bullet_lines(sf.get('reason', [])):
                        md_lines.append(f"  {line}")
                        
            # 시장 인사이트
            market = _bullet_lines(analysis_result.get('market_insights', []))
            if market:
                md_lines.append("\n## 💼 시장 인사이트")
                for line in market:
                    md_lines.append(line)
                    
        # 인사이트
        insights = _bullet_lines(analysis_result.get('insights', []))
        if insights:
            md_lines.append("\n## 💡 인사이트")
            for line in insights:
                md_lines.append(line)
                
        # 향후 전망
        outlook = _bullet_lines(analysis_result.get('outlook', []))
        if outlook:
            md_lines.append("\n## 🔮 향후 전망")
            for line in outlook:
                md_lines.append(line)
                
        # 푸터
        md_lines.append("\n---")
        md_lines.append("\n**한국정보통신기술협회(TTA)**  ")
        md_lines.append("본 보고서는 IRONAGE AI Analytics System (v5.0)으로 자동 생성되었습니다.  ")
        
        # 파일 저장
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(md_lines))
            
        log_info(f"  ✅ 로컬 마크다운 보고서 저장 완료: {file_path}")
        return file_path
        
    except Exception as e:
        log_error(f"❌ 로컬 마크다운 보고서 저장 실패: {e}")
        return None


# ==============================================================================
# --- 로컬 심층분석 마크다운 보고서 저장 ---
# ==============================================================================

@performance_monitor
def save_analyzed_news_to_markdown(analyzed_data: List[Dict]) -> Optional[str]:
    """
    수동 뉴스 심층 분석 결과를 마크다운 파일로 로컬 results/ 폴더에 저장한다.
    파일명 형식: results/[YYMMDD]_심층분석보고서.md
    """
    import os
    from typing import Optional
    
    log_info("💾 로컬 심층분석 마크다운 보고서 저장 중...")
    try:
        # 1. 디렉토리 생성
        output_dir = "results"
        os.makedirs(output_dir, exist_ok=True)
        
        # 2. 파일명 결정
        today_str = datetime.datetime.now().strftime('%y%m%d')  # YYMMDD
        file_name = f"{today_str}_심층분석보고서.md"
        file_path = os.path.join(output_dir, file_name)
        
        # 3. 마크다운 본문 구성
        today_full = datetime.datetime.now().strftime('%Y년 %m월 %d일')
        
        md_lines = []
        md_lines.append(f"# 전파·이동통신 동향 보고서 ({today_full})")
        md_lines.append(f"\n- **작성일:** {datetime.datetime.now().strftime('%Y년 %m월 %d일 %H:%M')}")
        md_lines.append("- **작성 기관:** 한국정보통신기술협회(TTA)")
        md_lines.append("\n---")
        
        # 안내사항
        md_lines.append("\n## 📌 안내사항")
        md_lines.append("> 본 보고서는 IRONAGE AI Analytics System이 자동으로 생성한 분석 보고서입니다. AI가 수집한 뉴스를 기반으로 작성되었습니다.")
        
        # Phase 7: 전주 대비 급등 키워드 TOP 5 섹션
        try:
            from knowledge_graph import detect_surge_entities
            _now = datetime.datetime.now()
            _prev_start = _now - datetime.timedelta(days=14)
            _prev_end = _now - datetime.timedelta(days=7)
            
            # DB 세션
            from news_engine import get_db_session, NewsArticle
            with get_db_session() as _db:
                _prev_rows = _db.query(NewsArticle).filter(
                    NewsArticle.collected_at >= _prev_start,
                    NewsArticle.collected_at < _prev_end
                ).all()
                _prev_data = [
                    {
                        'title': a.title or '',
                        'analysis_result': a.analysis_result or '',
                        'extracted_keywords': a.extracted_keywords or '',
                    }
                    for a in _prev_rows
                ]
            _surge_entities = detect_surge_entities(analyzed_data, _prev_data)[:5]
            if _surge_entities:
                md_lines.append("\n## 📈 전주 대비 급등 키워드 TOP 5")
                for _rank, _ent in enumerate(_surge_entities, 1):
                    _name = _ent.get('name', '')
                    _ntype = _ent.get('node_type', '')
                    _prev_c = _ent.get('prev_count', 0)
                    _curr_c = _ent.get('curr_count', 0)
                    _pct = _ent.get('pct_change', 0)
                    if _pct == float('inf'):
                        _pct_str = "신규 등장"
                    else:
                        _pct_str = f"+{_pct*100:.0f}%" if _pct >= 0 else f"{_pct*100:.0f}%"
                    md_lines.append(f"- **{_name}** ({_ntype}) | 전주 {_prev_c}회 → 이번주 {_curr_c}회 ({_pct_str})")
        except Exception as _e:
            log_warning(f"급등 키워드 섹션 생성 실패: {_e}")
            
        # 목차
        md_lines.append("\n## 📋 목차")
        for i, data in enumerate(analyzed_data[:10], 1):
            md_lines.append(f"{i}. {data['title'][:60]}...")
            
        # 영향도 요약 섹션 (Critical / High)
        from news_engine import _get_impact_info, IMPACT_LEVEL_ICON, IMPACT_LEVEL_ORDER
        critical_high = [
            (d, _get_impact_info(d))
            for d in analyzed_data
            if _get_impact_info(d)['impact_level'] in ('Critical', 'High')
        ]
        critical_high.sort(key=lambda x: IMPACT_LEVEL_ORDER.get(x[1]['impact_level'], 2))
        
        if critical_high:
            md_lines.append("\n## 🔔 주요 조치 필요 항목 (Critical / High)")
            for art, info in critical_high:
                icon = IMPACT_LEVEL_ICON.get(info['impact_level'], '📋')
                level = info['impact_level']
                tta = info['tta_action_item'] or '추가 모니터링 필요'
                md_lines.append(f"- {icon} **[{level}]** {art['title'][:80]}  \n  → **TTA 검토과제:** {tta}")
                
        # 각 뉴스 아이템 상세 분석
        md_lines.append("\n## 📰 상세 뉴스 분석")
        for i, data in enumerate(analyzed_data, 1):
            md_lines.append(f"\n### 【 {i} 】 {data['title']}")
            md_lines.append(f"- **출처:** {data['source']} | **발행일:** {data['published']}")
            md_lines.append(f"- **원문 링크:** [{data['link']}]({data['link']})")
            
            impact_info = _get_impact_info(data)
            impact_level = impact_info['impact_level']
            impact_icon = IMPACT_LEVEL_ICON.get(impact_level, '📋')
            md_lines.append(f"- **{impact_icon} 영향도:** {impact_level}")
            
            if impact_info.get('tta_action_item'):
                md_lines.append(f"- **💼 TTA 검토과제:** {impact_info['tta_action_item']}")
            if impact_info.get('standardization_gap'):
                md_lines.append(f"- **📐 표준화 공백 영역:** {impact_info['standardization_gap']}")
                
            md_lines.append("\n**📝 AI 분석 내용:**")
            analysis_text = data.get('analysis_result', '').strip()
            if analysis_text:
                md_lines.append(analysis_text)
            else:
                md_lines.append("상세 분석 내용이 없습니다.")
            md_lines.append("\n---")
            
        # 파일 저장
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(md_lines))
            
        log_info(f"  ✅ 로컬 심층분석 마크다운 보고서 저장 완료: {file_path}")
        return file_path
        
    except Exception as e:
        log_error(f"❌ 로컬 심층분석 마크다운 보고서 저장 실패: {e}")
        return None
