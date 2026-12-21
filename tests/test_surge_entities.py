import json

from knowledge_graph import detect_surge_entities


def _art(companies=(), techs=()):
    return {'extracted_keywords': json.dumps(
        {'related_companies': list(companies), 'key_technologies': list(techs), 'target_countries': []},
        ensure_ascii=False)}


def test_new_name_needs_three_articles():
    cur = [_art(companies=['비자']), _art(companies=['비자'])]
    assert detect_surge_entities(cur, []) == []
    cur.append(_art(companies=['비자']))
    assert [s['name'] for s in detect_surge_entities(cur, [])] == ['비자']


def test_names_from_the_same_articles_count_once():
    cur = [_art(companies=['비자', '마스터카드', 'JP모건']) for _ in range(3)]
    names = [s['name'] for s in detect_surge_entities(cur, [])]
    assert len(names) == 1


def test_bigger_increase_ranks_first():
    prev = [_art(techs=['6G']) for _ in range(4)]
    cur = [_art(techs=['6G']) for _ in range(10)] + [_art(companies=['신생사']) for _ in range(3)]
    names = [s['name'] for s in detect_surge_entities(cur, prev)]
    assert names == ['6G', '신생사']


def test_one_article_listing_a_name_twice_counts_once():
    cur = [_art(companies=['삼성', '삼성'])] + [_art(companies=['삼성']) for _ in range(2)]
    res = detect_surge_entities(cur, [])
    assert res[0]['curr_count'] == 3
