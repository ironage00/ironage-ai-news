"""
IRONAGE AI Analytics System v5.0
자율 인텔리전스 리포트 오케스트레이터 (Phase 4)

LangGraph 개념의 상태 기계(state machine)를 순수 Python으로 구현.
각 노드는 State dict를 받아 변환하고 반환한다.

노드 흐름:
  load_data → detect_surges → rag_retrieve → gen_narrative
            → build_report → append_to_doc → send_report

실제 LangGraph 마이그레이션 시 각 node_* 함수를 그대로 add_node()에 등록하면 됨.
"""

import datetime
import json
import re
import pytz
from typing import Any, Callable, Dict, List, Optional

_KST_TZ = pytz.timezone('Asia/Seoul')


def _now_kst() -> datetime.datetime:
    return datetime.datetime.now(_KST_TZ)

from sqlalchemy import text

import mail_quality
from news_engine import (
    load_news_from_db,
    _is_mail_excluded,
    get_openai_client,
    OPENAI_MODEL_DEFAULT,
    openai_chat_params,
    log_info,
    log_warning,
    log_error,
    get_weekly_subscribers,
    get_db_session,
    _ops_alert,
)

# 2026-07-03 auto_intel_report.py 전환(PR #12) 당시 known-issue로 명시됐던 "무음 미발송"
# 리스크와는 별개로, 실제로는 수신자 목록 자체가 전역 GMAIL_SENDER 1명으로 조용히
# 축소되는 훨씬 심각한 회귀가 발생함(2026-07-06 첫 주간 실행에서 발견 — 45명 → 1명).
# 원인: node_send_report가 send_trend_report_email()을 receivers 인자 없이 호출해
# 레거시 run_weekly_report()가 쓰던 get_weekly_subscribers() 취합 로직이 누락됨.
# 재발 방지를 위해 여기서 구독자 목록을 명시적으로 계산해 전달하고, 목록이
# 비정상적으로 작으면(관리자 1인 폴백 수준) 즉시 운영 알림을 보낸다.
_MIN_EXPECTED_SUBSCRIBERS = 5

# ==============================================================================
# --- 상태 타입 ---
# ==============================================================================

def make_state(
    period: str = 'weekly',
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """초기 State dict 생성."""
    days = 7 if period == 'weekly' else 30
    return {
        'period':         period,
        'days':           days,
        'news_current':   [],
        'news_prev':      [],
        'surges':         [],
        'rag_context':    {},    # {entity_name: {'answer': str, 'sources': list}}
        'surge_narrative': '',
        'analysis_result': {},
        'doc_url':        None,
        'doc_id':         None,
        'report_title':   '',
        'email_sent':     False,
        'log':            [],
        'errors':         [],
        '_progress_cb':   progress_cb or (lambda msg: None),
    }


def _log(state: Dict, msg: str):
    state['log'].append(msg)
    state['_progress_cb'](msg)
    log_info(msg)


# ==============================================================================
# --- 노드 함수들 ---
# ==============================================================================

def _usable_articles(articles: List[Dict]) -> List[Dict]:
    """주식·실적 기사와 유료 보도자료를 빼고, 저장된 분석의 외화 금액 오류를 원문과 대조해 고친다.
    2026-12-17 이전에 저장된 분석에는 '$15 billion → 15억 달러' 같은 오류가 남아 있다."""
    return [{**a, 'analysis_result': mail_quality.fix_amount_units(
                 a.get('analysis_result'), mail_quality.source_text([a]))}
            for a in articles if a.get('extracted_keywords') and not _is_mail_excluded(a)]


def node_load_data(state: Dict) -> Dict:
    """현재 기간 + 이전 기간 뉴스 로드."""
    days = state['days']
    _log(state, f"[1/7] 뉴스 데이터 로드 중 (최근 {days}일 + 이전 {days}일)...")

    news_current = _usable_articles(load_news_from_db(days=days, is_analyzed=True))

    cutoff = _now_kst() - datetime.timedelta(days=days)
    news_all_prev = load_news_from_db(days=days * 2, is_analyzed=True)
    news_prev = [
        n for n in _usable_articles(news_all_prev)
        if _before(n.get('collected_at'), cutoff)
    ]

    state['news_current'] = news_current
    state['news_prev'] = news_prev
    _log(state, f"  ✅ 현재: {len(news_current)}개 / 이전: {len(news_prev)}개")
    return state


def _before(ts_val, cutoff: datetime.datetime) -> bool:
    if ts_val is None:
        return False
    try:
        if isinstance(ts_val, datetime.datetime):
            return ts_val < cutoff
        return str(ts_val) < str(cutoff)
    except Exception:
        return False


def node_detect_surges(state: Dict) -> Dict:
    """이전 기간 대비 급등 엔티티 감지."""
    _log(state, "[2/7] 급등 엔티티 감지 중...")
    try:
        from knowledge_graph import detect_surge_entities
        surges = detect_surge_entities(
            news_current=state['news_current'],
            news_prev=state['news_prev'],
            threshold=0.5,
            min_current=2,
        )
        state['surges'] = surges[:6]   # 최대 6개
        if surges:
            names = ', '.join(s['name'] for s in state['surges'])
            _log(state, f"  ✅ 급등 엔티티 {len(state['surges'])}개: {names}")
        else:
            _log(state, "  ℹ️  급등 엔티티 없음 (이전 기간 데이터 부족 가능)")
    except Exception as e:
        log_warning(f"급등 감지 실패: {e}")
        state['errors'].append(f"surge_detect: {e}")
    return state


def _articles_about(name: str, articles: List[Dict]) -> List[Dict]:
    """이 엔티티가 추출된 기사만 고른다. 급등을 셀 때 쓴 기사와 같다."""
    from knowledge_graph import _parse_entities
    return [a for a in articles if any(name in group for group in _parse_entities(a))]


def _cut_at_line(text: str, limit: int) -> str:
    """limit 안에 온전히 들어가는 줄까지만 남긴다. 첫 줄부터 길면 글자 수로 자른다."""
    if len(text) <= limit:
        return text
    return text[:limit + 1].rpartition('\n')[0].rstrip() or text[:limit].rstrip() + '…'


def node_rag_retrieve(state: Dict) -> Dict:
    """급등 엔티티별 RAG 검색으로 관련 기사 컨텍스트 수집."""
    if not state['surges']:
        _log(state, "[3/7] 급등 엔티티 없음 — RAG 검색 건너뜀")
        return state

    _log(state, f"[3/7] 급등 엔티티 {len(state['surges'])}개 RAG 검색 중...")
    try:
        from rag_search import answer_with_rag, embed_unprocessed_articles
        embed_unprocessed_articles(limit=50)   # 미임베딩 기사 처리

        for surge in state['surges']:
            name = surge['name']
            query = f"{name} 관련 최신 동향 및 표준화 시사점"
            try:
                result = answer_with_rag(
                    query, top_k=3, articles=_articles_about(name, state['news_current']))
                if result.get('failed'):  # 오류 문구가 보고서에 실리지 않게 한다
                    raise RuntimeError('답변 생성 실패')
                state['rag_context'][name] = result
                _log(state, f"  ✅ [{name}] RAG 답변 생성")
            except Exception as e:
                log_warning(f"RAG 실패 [{name}]: {e}")
                state['rag_context'][name] = {'answer': '', 'sources': [], 'query': query}

    except ImportError as e:
        log_warning(f"RAG 모듈 없음: {e}")
        state['errors'].append(f"rag_import: {e}")

    return state


def node_gen_narrative(state: Dict) -> Dict:
    """GPT-4o로 급등 엔티티 통합 내러티브 생성."""
    if not state['surges']:
        _log(state, "[4/7] 급등 엔티티 없음 — 내러티브 생성 건너뜀")
        return state

    _log(state, "[4/7] AI 급등 내러티브 생성 중...")
    try:
        client = get_openai_client()

        surge_lines = []
        for s in state['surges']:
            pct = s['pct_change']
            pct_str = f"+{pct*100:.0f}%" if pct != float('inf') else "신규 등장"
            rag = state['rag_context'].get(s['name'], {})
            answer = rag.get('answer', '').strip()
            surge_lines.append(
                f"- [{s['name']}] ({s['node_type']}) {pct_str} "
                f"({s['prev_count']}→{s['curr_count']}회)\n  RAG 분석: {answer[:300] if answer else '없음'}"
            )

        period_name = "주간" if state['period'] == 'weekly' else "월간"
        prompt = f"""당신은 TTA(한국정보통신기술협회) ICT 트렌드 분석 전문가입니다.

이번 {period_name} 급등 엔티티 목록과 RAG 분석 결과를 바탕으로,
TTA 표준화 관점에서의 시사점을 포함한 종합 분석을 작성하세요.

[급등 엔티티 현황]
{chr(10).join(surge_lines)}

[작성 규칙]
- 개조식(ㅇ) 형식으로 3~5개 핵심 포인트 작성
- 각 포인트에 엔티티 이름을 명시
- TTA 표준화 시사점 포함
- 한국어, 300자 이내

[출력 형식]
ㅇ (내용)
ㅇ (내용)
...
"""
        resp = client.chat.completions.create(
            model=OPENAI_MODEL_DEFAULT,
            messages=[{"role": "user", "content": prompt}],
            **openai_chat_params(OPENAI_MODEL_DEFAULT, max_tokens=600, temperature=0.3),
        )
        state['surge_narrative'] = resp.choices[0].message.content.strip()
        _log(state, "  ✅ 급등 내러티브 생성 완료")

    except Exception as e:
        log_warning(f"내러티브 생성 실패: {e}")
        state['errors'].append(f"narrative: {e}")
        # 폴백: 단순 목록으로 대체
        lines = []
        for s in state['surges']:
            pct = s['pct_change']
            pct_str = f"+{pct*100:.0f}%" if pct != float('inf') else "신규 등장"
            lines.append(f"ㅇ {s['name']} ({pct_str}) — 집중 모니터링 필요")
        state['surge_narrative'] = '\n'.join(lines)

    return state


def node_build_report(state: Dict) -> Dict:
    """기존 트렌드 분석 파이프라인으로 베이스 리포트 생성."""
    _log(state, "[5/7] 베이스 트렌드 리포트 생성 중...")
    try:
        period = state['period']
        articles = state['news_current']

        if not articles:
            state['errors'].append("build_report: 뉴스 없음")
            return state

        if period == 'weekly':
            from trend_analyzer import analyze_weekly_trends, generate_trend_report_doc, send_trend_report_email
            analysis = analyze_weekly_trends(articles)
        else:
            from trend_analyzer import analyze_monthly_trends, generate_trend_report_doc, send_trend_report_email
            analysis = analyze_monthly_trends(articles)

        # 분석이 실패하면 이슈가 빈 결과가 온다. 문서를 만들지 않으면 메일도 나가지 않는다.
        if not analysis or not analysis.get('key_issues'):
            state['errors'].append("build_report: 분석 결과 없음")
            _ops_alert(
                f"{'주간' if period == 'weekly' else '월간'} 리포트 미발송",
                ["AI 트렌드 분석이 두 번 실패해 보고서를 만들지 않았고, 구독자에게도 보내지 않았습니다.",
                 "실행 로그에서 원인을 확인한 뒤 다시 실행해 주세요."],
                severity='critical',
            )
            return state

        state['analysis_result'] = analysis
        doc_url, report_title = generate_trend_report_doc(analysis, report_type=period)
        state['doc_url'] = doc_url
        state['report_title'] = report_title

        # doc_id 추출
        if doc_url:
            m = re.search(r'/d/([a-zA-Z0-9_-]+)', doc_url)
            if m:
                state['doc_id'] = m.group(1)

        _log(state, "  ✅ 베이스 리포트 생성 완료" if doc_url else "  ⚠️ 베이스 리포트 문서 생성 실패")

    except Exception as e:
        log_error(f"베이스 리포트 생성 실패: {e}")
        state['errors'].append(f"build_report: {e}")

    return state


def node_append_to_doc(state: Dict) -> Dict:
    """생성된 Google Doc에 급등 엔티티 심층 분석 섹션 추가."""
    if not state.get('doc_id') or not state['surges']:
        _log(state, "[6/7] 문서 추가 건너뜀 (doc_id 없거나 급등 엔티티 없음)")
        return state

    _log(state, "[6/7] 급등 엔티티 심층 분석 섹션 추가 중...")
    try:
        from news_engine import get_google_docs_service
        from trend_analyzer import GOOGLE_API_RETRIES
        docs_service, _ = get_google_docs_service()

        # 급등 섹션 텍스트 구성
        type_label = {'company': '기업', 'tech': '기술', 'country': '국가'}
        surge_lines = []
        for s in state['surges']:
            pct = s['pct_change']
            pct_str = f"+{pct*100:.0f}%" if pct != float('inf') else "신규 등장"
            label = type_label.get(s['node_type'], '')
            surge_lines.append(
                f"  • {s['name']} ({label}, {pct_str}): "
                f"{s['prev_count']}→{s['curr_count']}회"
            )

        source = mail_quality.source_text(state['news_current'])
        rag_detail_lines = []
        for s in state['surges']:
            rag = state['rag_context'].get(s['name'], {})
            answer = mail_quality.fix_amount_units(
                mail_quality.plain_markdown(rag.get('answer', '')), source)
            if answer:
                rag_detail_lines.append(f"\n[{s['name']}]\n{_cut_at_line(answer, 600)}")

        section_text = (
            "\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "📈 급등 엔티티 심층 분석 (자율 인텔리전스)\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "【 이번 기간 급등 엔티티 】\n"
            + '\n'.join(surge_lines)
            + "\n\n【 AI 종합 분석 】\n"
            + mail_quality.fix_amount_units(mail_quality.plain_markdown(state['surge_narrative']), source)
            + ("\n\n【 엔티티별 RAG 심층 분석 】\n" + '\n'.join(rag_detail_lines) if rag_detail_lines else "")
            + "\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "본 섹션은 IRONAGE AI Analytics System v5.0 자율 인텔리전스 모듈이 자동 생성\n"
        )

        # 문서 끝에 삽입 (index 1 = 문서 앞에 삽입하는 Docs API 방식)
        docs_service.documents().batchUpdate(
            documentId=state['doc_id'],
            body={
                'requests': [
                    {
                        'insertText': {
                            'location': {'index': 1},
                            'text': section_text,
                        }
                    }
                ]
            }
        ).execute(num_retries=GOOGLE_API_RETRIES)

        _log(state, "  ✅ 급등 분석 섹션 Google Doc에 추가 완료")

    except Exception as e:
        log_warning(f"Google Doc 추가 실패: {e}")
        state['errors'].append(f"append_doc: {e}")

    return state


def node_send_report(state: Dict) -> Dict:
    """이메일 발송 (급등 섹션 포함)."""
    if not state.get('doc_url'):
        _log(state, "[7/7] doc_url 없음 — 이메일 건너뜀")
        return state

    _log(state, "[7/7] 이메일 발송 중...")
    try:
        from trend_analyzer import send_trend_report_email
        analysis = state['analysis_result']

        # 급등 요약을 analysis_result에 주입 (이메일 subject line용)
        if state['surges']:
            top = state['surges'][0]
            pct = top['pct_change']
            pct_str = f"+{pct*100:.0f}%" if pct != float('inf') else "신규"
            analysis['_surge_summary'] = f"급등: {top['name']} ({pct_str})"

        subscribers = get_weekly_subscribers()
        _log(state, f"  📧 구독자: {len(subscribers)}명")
        if len(subscribers) < _MIN_EXPECTED_SUBSCRIBERS:
            _ops_alert(
                f"{'주간' if state['period'] == 'weekly' else '월간'} 리포트 수신자 목록 이상",
                [
                    f"구독자 {len(subscribers)}명만 조회됨 (정상 시 수십 명 예상) — {', '.join(subscribers) or '없음'}",
                    "get_weekly_subscribers()가 단별 email_recipients를 못 찾고 전역 관리자 폴백을 쓰고 있을 가능성이 높습니다.",
                    "대시보드에서 단별 이메일 수신자 설정을 확인해주세요.",
                ],
                severity='critical',
            )

        send_trend_report_email(
            state['report_title'],
            analysis,
            state['doc_url'],
            report_type=state['period'],
            receivers=subscribers,
        )
        state['email_sent'] = True
        _log(state, "  ✅ 이메일 발송 완료")

    except Exception as e:
        log_warning(f"이메일 발송 실패: {e}")
        state['errors'].append(f"send_email: {e}")

    return state


# ==============================================================================
# --- 오케스트레이터 ---
# ==============================================================================

def _register_report_artifact(state: Dict) -> None:
    """생성된 리포트를 report_artifacts에 등록 (포털 '보고서 보관함' 탭 자동 갱신).
    2026-07-08까지 이 단계가 없어 리포트는 매주 생성돼도 보관함엔 사람이 손으로
    CSV를 고쳐야만 반영됐음(build-plan-graphrag-v2-20260708.md Phase 0-1).
    report_artifacts 테이블이 없는 환경(로컬 SQLite 등)에서는 조용히 건너뜀."""
    if not state.get('doc_url'):
        return
    try:
        days = state['days']
        period_end = _now_kst().date()
        period_start = period_end - datetime.timedelta(days=days - 1)
        with get_db_session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO report_artifacts (
                        report_type, title, period_start, period_end,
                        google_doc_url, source_article_count, generated_at,
                        owner, visibility, status, notes
                    ) VALUES (
                        :report_type, :title, :period_start, :period_end,
                        :google_doc_url, :source_article_count, NOW(),
                        :owner, :visibility, :status, :notes
                    )
                    ON CONFLICT (report_type, title, period_start) DO UPDATE SET
                        period_end = EXCLUDED.period_end,
                        google_doc_url = EXCLUDED.google_doc_url,
                        source_article_count = EXCLUDED.source_article_count,
                        generated_at = EXCLUDED.generated_at,
                        status = EXCLUDED.status,
                        notes = EXCLUDED.notes
                    """
                ),
                {
                    "report_type": state['period'],
                    "title": state['report_title'],
                    "period_start": period_start,
                    "period_end": period_end,
                    "google_doc_url": state['doc_url'],
                    "source_article_count": len(state['news_current']),
                    "owner": "표준화본부",
                    "visibility": "tta_internal",
                    "status": "published" if state['email_sent'] else "draft",
                    "notes": f"auto_intel_report 자동 생성 (급등 엔티티 {len(state['surges'])}건)",
                },
            )
        _log(state, "  📋 report_artifacts 등록 완료")
    except Exception as e:
        log_warning(f"report_artifacts 등록 실패 (테이블 부재 환경일 수 있음): {e}")
        state['errors'].append(f"register_artifact: {e}")


_PIPELINE = [
    node_load_data,
    node_detect_surges,
    node_rag_retrieve,
    node_gen_narrative,
    node_build_report,
    node_append_to_doc,
    node_send_report,
]


def run_auto_intel_report(
    period: str = 'weekly',
    progress_cb: Optional[Callable[[str], None]] = None,
    skip_email: bool = False,
) -> Dict[str, Any]:
    """
    자율 인텔리전스 리포트 전체 파이프라인 실행.

    Args:
        period:      'weekly' | 'monthly'
        progress_cb: 진행 상황 콜백 (Streamlit st.write 등)
        skip_email:  True이면 이메일 발송 건너뜀 (테스트용)

    Returns:
        최종 State dict
    """
    state = make_state(period=period, progress_cb=progress_cb)
    pipeline = _PIPELINE[:-1] if skip_email else _PIPELINE

    for node_fn in pipeline:
        try:
            state = node_fn(state)
        except Exception as e:
            log_error(f"노드 {node_fn.__name__} 치명적 오류: {e}")
            state['errors'].append(f"{node_fn.__name__}: {e}")
            break   # 후속 노드 실행 중단

    # ✅ 로컬 마크다운 파일 저장 (results/ 폴더 및 규약 적용)
    if state.get('analysis_result'):
        try:
            from trend_analyzer import save_report_to_markdown
            md_path = save_report_to_markdown(
                analysis_result=state['analysis_result'],
                report_type=period,
                auto_intel_state=state
            )
            if md_path:
                _log(state, f"  💾 [로컬 저장 완료] {md_path}")
            else:
                _log(state, "  ⚠️ [로컬 저장 실패] 마크다운 파일이 저장되지 않았습니다.")
        except Exception as e:
            log_warning(f"로컬 마크다운 저장 중 예외 발생: {e}")
            state['errors'].append(f"local_markdown_save: {e}")

    # 📋 report_artifacts 등록 (포털 보고서 보관함 자동 갱신)
    _register_report_artifact(state)

    # 결과 요약 로그
    _log(state, f"\n{'='*50}")
    _log(state, f"✅ 자율 인텔리전스 리포트 완료")
    _log(state, f"   급등 엔티티: {len(state['surges'])}개")
    _log(state, f"   문서: {'생성됨' if state.get('doc_url') else '없음'}")
    _log(state, f"   이메일 발송: {'✅' if state['email_sent'] else '건너뜀'}")
    if state['errors']:
        _log(state, f"   경고/오류: {', '.join(state['errors'])}")
    _log(state, f"{'='*50}")

    return state


if __name__ == '__main__':
    import sys
    import io
    
    # Windows 한글 출력 인코딩 방어
    if sys.platform.startswith('win'):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

    log_info("🚀 자율 인텔리전스 리포트 CLI 실행기 기동")
    
    import argparse
    parser = argparse.ArgumentParser(description="IRONAGE AI 자율 인텔리전스 리포트 CLI")
    parser.add_argument('--period', type=str, default='weekly', choices=['weekly', 'monthly'], help="리포트 기간 (weekly 또는 monthly)")
    parser.add_argument('--skip-email', action='store_true', help="이메일 발송 단계 생략 (테스트용)")
    args = parser.parse_args()
    
    log_info(f"👉 설정: 기간={args.period}, 이메일생략={args.skip_email}")
    _state = run_auto_intel_report(period=args.period, skip_email=args.skip_email)
    if not _state.get('doc_url'):  # 보고서를 못 만들었으면 실행 기록도 실패로 남긴다
        sys.exit(1)
