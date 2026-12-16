"""Perplexity 임베딩용 새 표를 만들고 모든 기사를 다시 임베딩한다 (2026-12-16).

- 옛 표(article_embeddings, overseas_policy_embeddings)는 읽지도 고치지도 않는다.
- 여러 번 돌려도 된다: 새 표에 없는 기사(해외는 내용이 바뀐 기사 포함)만 만든다.
- 색인은 국내 기사를 모두 넣은 뒤에 만든다.

실행: DATABASE_URL=... PERPLEXITY_API_KEY=... python scripts/migrate_embeddings_v2.py
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine, text  # noqa: E402

BATCH = 400
DDL = """
CREATE TABLE IF NOT EXISTS article_embeddings_v2 (
    article_id   INTEGER PRIMARY KEY REFERENCES news_articles (id) ON DELETE CASCADE,
    embedding    halfvec(1024) NOT NULL,
    embedded_at  TIMESTAMP DEFAULT NOW(),
    model_name   VARCHAR(100)
);
CREATE TABLE IF NOT EXISTS overseas_policy_embeddings_v2 (
    link          TEXT PRIMARY KEY REFERENCES overseas_policy_articles (link) ON DELETE CASCADE,
    embedding     halfvec(1024) NOT NULL,
    content_hash  TEXT NOT NULL,
    model_name    TEXT NOT NULL,
    embedded_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""
# 저장 글 구성은 rag_search.embed_unprocessed_articles 와 같다(제목 + 분석 결과 앞 500자).
DOMESTIC = """
SELECT n.id, coalesce(n.title, '') || E'\\n' || left(coalesce(nullif(CASE WHEN n.is_analyzed THEN n.analysis_result END, ''), n.content, ''), 500)
FROM news_articles n LEFT JOIN article_embeddings_v2 e ON e.article_id = n.id
WHERE e.article_id IS NULL AND n.id > :after ORDER BY n.id LIMIT :n"""
# 해외는 포털 scripts/sync_overseas_articles.py 의 embedding_text 와 같다(제목, 요약, 태그).
OVERSEAS = """
SELECT a.link, concat_ws(E'\\n', coalesce(nullif(a.title_ko, ''), nullif(a.title_org, '')), nullif(a.summary, ''),
                         nullif(array_to_string(a.tags, ', '), '')), a.content_hash
FROM overseas_policy_articles a LEFT JOIN overseas_policy_embeddings_v2 e ON e.link = a.link
WHERE e.content_hash IS DISTINCT FROM a.content_hash AND a.link > :after ORDER BY a.link LIMIT :n"""


def backfill(engine, embed, model, name, select, insert, after):
    done = 0
    while True:
        with engine.connect() as conn:
            rows = conn.execute(text(select), {'after': after, 'n': BATCH}).fetchall()
        if not rows:
            return print(f'- {name}: {done}건 완료', flush=True)
        after = rows[-1][0]
        parts = [rows[i:i + 100] for i in range(0, len(rows), 100)]
        with ThreadPoolExecutor(4) as pool:
            vectors = [v for part in pool.map(lambda p: embed([r[1] for r in p]), parts) for v in part]
        if len(vectors) != len(rows):
            raise RuntimeError(f'{name} 임베딩 수 불일치 {len(vectors)} != {len(rows)}')
        with engine.begin() as conn:
            # 한 문장으로 넣는다: 한 건씩 보내면 DB 왕복 시간만 1시간이 넘는다
            conn.execute(text(insert), {'keys': [r[0] for r in rows], 'vectors': [str(v) for v in vectors], 'model': model,
                                        'hashes': [r[2] if len(r) > 2 else None for r in rows]})
        done += len(rows)


def main():
    url = os.environ['DATABASE_URL'].replace('postgresql://', 'postgresql+psycopg2://', 1)
    engine = create_engine(url, pool_pre_ping=True)
    started = time.time()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '10s'"))
        conn.execute(text(DDL))
        # 접근 보호(RLS) 설정은 옛 표와 같게 맞춘다
        for table in ('article_embeddings', 'overseas_policy_embeddings'):
            row = conn.execute(text(
                "SELECT relrowsecurity, (SELECT count(*) FROM pg_policies WHERE tablename = :t) FROM pg_class "
                "WHERE oid = to_regclass(:t)"), {'t': table}).first()
            print(f'- {table}: RLS {row[0]}, 정책 {row[1]}개', flush=True)
            if row[0]:
                conn.execute(text(f'ALTER TABLE {table}_v2 ENABLE ROW LEVEL SECURITY'))
    # 표를 만든 뒤에 import 한다: news_engine 이 없는 표를 글자 열로 만들어 버리지 않게.
    from rag_search import EMBEDDING_MODEL, _embed_texts

    backfill(engine, _embed_texts, EMBEDDING_MODEL, '국내 기사', DOMESTIC,
             'INSERT INTO article_embeddings_v2 (article_id, embedding, model_name) '
             'SELECT k, CAST(v AS halfvec), :model FROM unnest(CAST(:keys AS int[]), CAST(:vectors AS text[])) AS t(k, v) '
             'ON CONFLICT (article_id) DO NOTHING', 0)
    backfill(engine, _embed_texts, EMBEDDING_MODEL, '해외 기사', OVERSEAS,
             'INSERT INTO overseas_policy_embeddings_v2 (link, embedding, content_hash, model_name) '
             'SELECT k, CAST(v AS halfvec), h, :model '
             'FROM unnest(CAST(:keys AS text[]), CAST(:vectors AS text[]), CAST(:hashes AS text[])) AS t(k, v, h) '
             'ON CONFLICT (link) DO UPDATE SET '
             'embedding = EXCLUDED.embedding, content_hash = EXCLUDED.content_hash, '
             'model_name = EXCLUDED.model_name, embedded_at = NOW()', '')
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '15min'"))
        conn.execute(text('CREATE INDEX IF NOT EXISTS idx_article_embeddings_v2_hnsw ON article_embeddings_v2 '
                          'USING hnsw (embedding halfvec_cosine_ops)'))
        conn.execute(text('ANALYZE article_embeddings_v2'))
        for label, sql in (
                ('국내 기사 / 새 임베딩', 'SELECT (SELECT count(*) FROM news_articles) || \' / \' || (SELECT count(*) FROM article_embeddings_v2)'),
                ('해외 기사 / 새 임베딩', 'SELECT (SELECT count(*) FROM overseas_policy_articles) || \' / \' || (SELECT count(*) FROM overseas_policy_embeddings_v2)'),
                ('새 표 크기(색인 포함)', "SELECT pg_size_pretty(pg_total_relation_size('article_embeddings_v2') + pg_total_relation_size('overseas_policy_embeddings_v2'))"),
                ('DB 크기', 'SELECT pg_size_pretty(pg_database_size(current_database()))')):
            print(f'- {label}: {conn.execute(text(sql)).scalar()}', flush=True)
    print(f'- 걸린 시간 {time.time() - started:.0f}초')


if __name__ == '__main__':
    main()
