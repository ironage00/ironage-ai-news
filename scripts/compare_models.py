"""같은 기사를 여러 모델로 분석해 비교한다(임시 평가용).

운영 DB·메일은 쓰지 않는다. 로그에는 집계만 남긴다(저장소가 공개라서).
기사별 결과는 compare_result.json에 쓰고, 워크플로가 암호화해 올린다.
"""
import json
import logging
import os
import re
import statistics as st
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
assert not os.environ.get('DATABASE_URL'), '운영 DB를 연결한 채 실행하지 않는다'
import news_engine as ne  # noqa: E402

N, REPEAT = int(os.environ.get('N', '30')), int(os.environ.get('REPEAT', '2'))
MODELS = [('gpt-4o', 'openai', 2.50, 10.0), ('gpt-6-luna', 'openai', 0.10, 0.50),
          ('gemini-3.5-flash-lite', 'gemini', 0.30, 2.50)]
if os.environ.get('ONLY'):  # 절차 점검용: 한 모델만
    MODELS = [m for m in MODELS if m[0] == os.environ['ONLY']]
QUERIES = ['표준화', 'ITU', '주파수', '6G', '위성통신', '3GPP', '인공지능 표준', 'AI 기본법', 'AI 안전',
           '사이버보안', '디지털 정책', 'ICT 규제', '양자', '로봇', '자율주행', '데이터센터', '디지털 트윈',
           '모빌리티', '반도체', '블록체인']
_tl = threading.local()
_orig_info = ne.log_info


def _capture(msg, *a, **k):
    m = re.search(r'입력: (\d+), 출력: (\d+)', str(msg))
    if m:
        _tl.tokens = (int(m[1]), int(m[2]))


def set_model(name, vendor):
    if vendor == 'openai':
        ne.OPENAI_MODEL_DEFAULT = name
    else:
        ne.GEMINI_MODEL_DEFAULT = name
        ne._clients_cache.clear()
    ne._MODEL_FALLBACK_ORDER = [vendor]


def err(e):
    return re.sub(r'(sk-|AIza)\S+', '<key>', f'{type(e).__name__}: {e}')[:220]


def probe(name, vendor):
    """호출이 되는지, 문서에 없는 인자를 받는지 확인한다."""
    client, out = ne.get_ai_client(vendor), {}
    if vendor == 'gemini':
        client.generate_content('hi', generation_config={'temperature': 0.3, 'max_output_tokens': 50})
        return {'기본': 'ok'}
    base = dict(model=name, messages=[{'role': 'user', 'content': 'JSON {"a":1}만 출력'}])
    cases = {'기본': ne.openai_chat_params(name, max_tokens=50, temperature=0.3),
             'json_object': {**ne.openai_chat_params(name, max_tokens=50),
                             'response_format': {'type': 'json_object'}}}
    if not name.startswith('gpt-4'):
        cases['temperature'] = {**ne.openai_chat_params(name, max_tokens=50), 'temperature': 0.3}
    for label, extra in cases.items():
        try:
            client.chat.completions.create(**base, **extra)
            out[label] = 'ok'
        except Exception as e:
            out[label] = err(e)
    return out


def numbers(text):
    return {n.replace(',', '').rstrip('.') for n in re.findall(r'\d[\d,.]*', text or '')}


def analyze(item, name, vendor):
    it = {k: item[k] for k in ('title', 'link', 'source', 'published', 'content') if k in item}
    _tl.tokens, t = None, time.time()
    text = ne.analyze_news_with_ai(it, ai_model=vendor)
    sec = time.time() - t
    ok = ne.is_valid_analysis(text)
    if ok:
        src = numbers(item['title'] + ' ' + item['content'])
        new = {n for n in numbers(text) if n not in src and len(n) > 1}
    return {'model': name, 'ok': ok, 'sec': round(sec, 2), 'tokens': _tl.tokens, 'text': text,
            'impact': it.get('impact_level'), 'reason': it.get('impact_reason'),
            'tta': it.get('tta_action_item'), 'gap': it.get('standardization_gap'),
            'n_kw': len(json.loads(it.get('extracted_keywords') or '{}').get('keywords', [])),
            'retry': bool(it.get('_phase5_retried')), 'new_numbers': sorted(new) if ok else []}


def main():
    logging.disable(logging.CRITICAL)
    ne.log_info = _capture
    print('## 호출 확인', flush=True)
    live = []
    for name, vendor, pi, po in MODELS:
        set_model(name, vendor)
        try:
            res = probe(name, vendor)
        except Exception as e:
            res = {'기본': err(e)}
        print(f'- {name}: {res}', flush=True)
        if res['기본'] == 'ok':
            live.append((name, vendor, pi, po))
    if len(live) < len(MODELS):
        print('::error::호출되지 않는 모델이 있어 비교를 시작하지 않았습니다.')
        sys.exit(1)

    pool = ne.get_news_data(rss_urls=ne.GOOGLE_ALERTS_RSS_URLS, naver_queries=QUERIES)
    step = max(1, len(pool) // (N * 3))
    items = []
    for it in pool[::step]:
        if len(items) == N:
            break
        it = dict(it)
        it['content'] = ne.get_article_content(it['link'])
        if not ne._is_extraction_failed(it['content']) and len(it['content']) >= 400:
            items.append(it)
    print(f'\n후보 {len(pool)}건에서 {len(items)}건을 골라 {REPEAT}회씩 분석', flush=True)

    result = {'articles': [{k: i.get(k) for k in ('title', 'link', 'source', 'content')} for i in items],
              'runs': [], 'selection': {}}
    print('\n| 모델 | 성공 | Critical | High | Medium | Low | 두 번 등급 일치 | 키워드 | 출력토큰 | 초(중앙) '
          '| 본문에 없는 숫자/건 | 100건 비용 |\n|---|---|---|---|---|---|---|---|---|---|---|---|', flush=True)
    for name, vendor, pi, po in live:
        set_model(name, vendor)
        jobs = [(a, r) for r in range(REPEAT) for a in range(len(items))]
        with ThreadPoolExecutor(5) as ex:
            rows = list(ex.map(lambda j: {**analyze(items[j[0]], name, vendor), 'article': j[0], 'repeat': j[1]}, jobs))
        result['runs'] += rows
        ok = [r for r in rows if r['ok']]
        c = Counter(r['impact'] for r in ok)
        by = {}
        for r in ok:
            by.setdefault(r['article'], []).append(r['impact'])
        pairs = [v for v in by.values() if len(v) > 1]
        tok = [r['tokens'] for r in ok if r['tokens']]
        cost = st.mean(a * pi + b * po for a, b in tok) / 1e6 * 100 if tok else 0
        if ok:
            print(f"| {name} | {len(ok)}/{len(rows)} | {c['Critical']} | {c['High']} | {c['Medium']} | {c['Low']} "
                  f"| {sum(len(set(v)) == 1 for v in pairs)}/{len(pairs)} | {st.mean(r['n_kw'] for r in ok):.1f} "
                  f"| {st.mean(b for _, b in tok):.0f} | {st.median(r['sec'] for r in ok):.1f} "
                  f"| {st.mean(len(r['new_numbers']) for r in ok):.1f} | ${cost:.2f} |", flush=True)

    print('\n## 전역 선별(최대 250건 → 125건)', flush=True)
    cand = pool[:250]
    for name, vendor, *_ in live:
        set_model(name, vendor)
        ne.CONFIG['selection_openai_model'] = name if vendor == 'openai' else ''
        t = time.time()
        try:
            sel = ne.ai_select_articles(cand, ai_model=vendor, target_count=125)
            result['selection'][name] = sel
            print(f"- {name}: {len(sel)}건, {time.time() - t:.0f}초, 점수 {dict(Counter(s['score'] for s in sel))}", flush=True)
        except Exception as e:
            print(f'- {name}: 실패 {err(e)}', flush=True)
    result['candidates'] = [i['title'] for i in cand]
    Path('compare_result.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    main()
