"""토스 상품 엄격 매칭 + 쿠팡 폴백 + 게시 직전 안전장치 (2026-12-21).

실제 재현: 20261221-183317s '지퍼백' 글(냉장고 냄새)에 물티슈의 keywords('냉장고')만
걸려 '블루나 본 물티슈'가 첫 댓글에 붙었다. 이제는 이런 오매칭을 막고 쿠팡 지퍼백으로 폴백한다.
"""
import json

import pytest

WIPES_URL = "https://toss.shopping/_m/BHsa6fby"
WIPES = {
    "name": "블루나 본 물티슈 퓨어 캡형 저자극 대용량, 100매, 10팩",
    "url": WIPES_URL,
    "keywords": ["물티슈", "청소", "닦", "먼지", "행주", "주방", "욕실", "곰팡이", "유리",
                 "창문", "수납", "정리", "냉장고"],
    "uses": 0,
}
DEODORIZER = {
    "name": "수뜰리에 퍼퓸 고체 탈취제, 데이지향, 310g, 2개",
    "url": "https://toss.shopping/_m/dOSYq7pf",
    "keywords": ["냄새", "탈취", "방향", "냉장고", "냉동실", "곰팡이", "욕실", "신발", "실내",
                 "세탁기", "건조기", "에어컨", "김치냉장고"],
    "uses": 0,
}
KETTLE_URL = "https://toss.shopping/_m/kettle01"
KETTLE_SIMILAR = {  # 상품명에 '전기포트'가 아니라 '무선 전기 주전자'로 적혀 있음
    "name": "필립스 3000 시리즈 무선 전기 주전자",
    "url": KETTLE_URL,
    "keywords": ["전기포트", "주전자", "보온"],
    "uses": 0,
}
RAMEN = {
    "name": "맥스 앤 맥스 전자레인지 라면 용기, 아이보리 1L 2개 + 뚜껑",
    "url": "https://toss.shopping/_m/tjmhvQ8D",
    "keywords": ["전자레인지", "라면", "용기", "주방", "밥솥", "보관"],
    "uses": 0,
}
ZONE = {"name": "토스쇼핑 쇼핑 홈", "url": "https://toss.shopping/_m/tv1Vb0pp", "uses": 0}
ZONE2 = {"name": "토스쇼핑 선착순특가", "url": "https://toss.shopping/_m/TBKNREYm", "uses": 0}
POOL = {
    "updated_at": "2026-12-17T23:59:00+09:00",
    "notice": "",
    "links": [WIPES, DEODORIZER, KETTLE_SIMILAR, RAMEN],
    "fallback": [ZONE, ZONE2],
}

ZIPPER_PRODUCT = {
    "name": "코멧 더블 지퍼백 중형 50매 + 대형 50매",
    "url": "https://link.coupang.com/zipper",
    "price": 9890,
}
KETTLE_PRODUCT = {
    "name": "5세대 FULL스텐 더블레이어 전기포트 전기 주전자, 독일 프리미엄 전기포트",
    "url": "https://link.coupang.com/kettle",
    "price": 46900,
}


@pytest.fixture
def tmp_drafts(tmp_path, monkeypatch):
    import draft
    ddir = tmp_path / "drafts"
    ddir.mkdir()
    pool = tmp_path / "state" / "toss_links.json"
    pool.parent.mkdir()
    pool.write_text(json.dumps(POOL, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(draft, "DRAFT_DIR", ddir)
    monkeypatch.setattr(draft, "TOSS_POOL_FILE", pool)
    return ddir


def _draft(**kw):
    d = {
        "id": "t", "text": "글", "format": "both", "status": "pending", "product": 0,
        "publish_at": "2026-12-21T13:00:00+09:00", "products": [],
        "subject": "지퍼백", "category": "청소·세탁·정리", "product_keyword": "더블 지퍼백 중형 대형",
    }
    d.update(kw)
    return d


def _zipper_draft(**kw):
    base = dict(
        id="20261221-183317s-like",
        subject="지퍼백",
        product_keyword="더블 지퍼백 중형 대형",
        category="청소·세탁·정리",
        issue="생활정보: 냄새 센 음식 지퍼백 두 겹으로 담아 냉장고 냄새 덜 퍼지게 하기",
        angle="남은 생선·고기를 한 겹 지퍼백에만 넣어 두면 냉장고 안에 냄새가 배는 불편을 지퍼백 두 겹 소분으로 덜어주는 팁",
        products=[ZIPPER_PRODUCT],
    )
    base.update(kw)
    return _draft(**base)


def _save(ddir, d):
    (ddir / f"{d['id']}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


# ---------- 재현 케이스: 지퍼백 글 + '냉장고' 단어 → 물티슈 탈락, 쿠팡 폴백 ----------

def test_fridge_wipes_rejected_for_zipper_bag(tmp_drafts):
    import draft
    d = _zipper_draft()
    assert draft.toss_match_ok(d, WIPES) is False
    assert draft.toss_match_ok(d, DEODORIZER) is False
    assert draft.pick_toss_link(d, allow_zone=False) is None  # 물티슈·탈취제 둘 다 탈락


def test_zipper_bag_toss_turn_falls_back_to_coupang(tmp_drafts):
    import draft
    _save(tmp_drafts, _draft(id="prev", publish_at="2026-12-21T11:00:00+09:00",
                             link_source="coupang", status="published"))
    d = _zipper_draft()
    draft.assign_link(d)
    assert draft.link_source(d) == "coupang"
    assert not d.get("toss_links")
    comment = draft.first_comment(d)
    assert ZIPPER_PRODUCT["url"] in comment
    assert WIPES_URL not in comment
    assert comment.endswith(draft.COUPANG_NOTICE)


def test_zipper_bag_publish_records_reply_source_coupang(tmp_drafts, monkeypatch):
    import draft
    import poll
    calls = []
    monkeypatch.setattr(poll.threads_api, "permalink", lambda pid: "link")
    monkeypatch.setattr(poll.threads_api, "post",
                        lambda text, reply_to_id=None, **k: calls.append((text, reply_to_id)) or "RID")
    monkeypatch.setattr(poll.draft, "save", lambda d: None)
    monkeypatch.setattr(poll.draft, "refresh", lambda d: None)
    _save(tmp_drafts, _draft(id="prev", publish_at="2026-12-21T11:00:00+09:00",
                             link_source="coupang", status="published"))
    d = _zipper_draft(status="approved")
    draft.assign_link(d)
    poll._finish(d, "PID")
    assert d["status"] == "published"
    assert d["reply_source"] == "coupang"  # 토스가 아니라 쿠팡으로 폴백됐다고 기록
    assert len(calls) == 1 and ZIPPER_PRODUCT["url"] in calls[0][0]
    assert WIPES_URL not in calls[0][0]


# ---------- 유사 품목 통과 ----------

def test_kettle_matches_similar_and_direct_names(tmp_drafts):
    import draft
    d = _draft(subject="전기포트", product_keyword="전기포트", products=[KETTLE_PRODUCT])
    assert draft.toss_match_ok(d, KETTLE_SIMILAR) is True  # 무선 전기 주전자 = 같은 품목군
    assert draft.toss_match_ok(d, {"name": "다룸 온도조절 멜로우 보온 전기포트 퓨어 바닐라 1L"}) is True
    assert draft.toss_match_ok(d, WIPES) is False
    assert draft.toss_match_ok(d, DEODORIZER) is False


def test_kettle_gets_toss_link_on_toss_turn(tmp_drafts):
    import draft
    _save(tmp_drafts, _draft(id="prev", publish_at="2026-12-21T11:00:00+09:00",
                             link_source="coupang", status="published"))
    d = _draft(subject="전기포트", product_keyword="전기포트", products=[KETTLE_PRODUCT])
    draft.assign_link(d)
    assert d["link_source"] == "toss" and d["toss_links"][0]["url"] == KETTLE_URL
    comment = draft.first_comment(d)
    assert KETTLE_URL in comment and comment.endswith(draft.TOSS_NOTICE)


def test_ramen_container_still_passes(tmp_drafts):
    import draft
    d = _draft(subject="전자레인지 라면", product_keyword="전자레인지 라면 용기")
    assert draft.toss_match_ok(d, RAMEN) is True


# ---------- 보조 장소·상황 단어만 겹치는 오매칭 완전 차단 ----------

def test_aux_word_only_overlap_never_matches(tmp_drafts):
    import draft
    for subject, keyword in (("냉장고 냄새", "주방 냄새"), ("냉장고 정리", "주방 수납"),
                             ("욕실 청소", "욕실 정리"), ("행주 냄새", "주방 행주")):
        d = _draft(subject=subject, product_keyword=keyword, category="청소·세탁·정리",
                   issue=f"{subject} {keyword} 청소 정리 냄새 냉장고 주방 욕실")
        assert draft.pick_toss_link(d, allow_zone=False) is None, (subject, keyword)


def test_keywords_alone_do_not_qualify_toss_item(tmp_drafts):
    import draft
    # 물티슈 keywords에 '행주', '냉장고'가 있어도 상품명(name)에 없으면 통과 불가
    d = _draft(subject="행주", product_keyword="주방 행주")
    assert draft.toss_match_ok(d, WIPES) is False


# ---------- 게시 직전 안전장치 ----------

def test_stale_mismatched_toss_draft_is_switched_to_coupang_on_publish(tmp_drafts, monkeypatch, capsys):
    import draft
    import poll
    calls = []
    monkeypatch.setattr(poll.threads_api, "permalink", lambda pid: "link")
    monkeypatch.setattr(poll.threads_api, "post",
                        lambda text, reply_to_id=None, **k: calls.append((text, reply_to_id)) or "RID")
    monkeypatch.setattr(poll.draft, "save", lambda d: None)
    monkeypatch.setattr(poll.draft, "refresh", lambda d: None)
    # 수정 전 만들어진 초안처럼 잘못된 토스 링크가 이미 저장돼 있는 경우
    d = _zipper_draft(status="approved", link_source="toss", toss_links=[dict(WIPES)])
    poll._finish(d, "PID")
    out = capsys.readouterr().out
    assert "⚠️" in out and "매칭 차단" in out
    assert d["link_warning"]
    assert draft.link_source(d) == "coupang"
    assert d["reply_source"] == "coupang"
    assert len(calls) == 1 and ZIPPER_PRODUCT["url"] in calls[0][0]
    assert WIPES_URL not in calls[0][0]


def test_stale_mismatched_toss_without_coupang_blocks_link_comment(tmp_drafts, capsys):
    import draft
    # 쿠팡 상품도 없는데 토스 상품이 글과 동떨어져 있으면 링크 댓글 자체를 막는다
    d = _zipper_draft(format="both", link_source="toss", toss_links=[dict(WIPES)], products=[])
    assert draft.first_comment(d) is None
    assert d["format"] == "photo" and not draft.wants_toss(d)
    assert "차단" in capsys.readouterr().out


def test_coupang_mismatch_is_blocked_with_warning(tmp_drafts, capsys):
    import draft
    d = _zipper_draft(format="both", products=[{"name": WIPES["name"], "url": "https://link.coupang.com/wipes",
                                                 "price": 100}])
    assert draft.link_source(d) == "coupang"
    assert draft.first_comment(d) is None
    out = capsys.readouterr().out
    assert "⚠️" in out and "링크 차단" in out
    assert d["format"] == "photo" and d.get("link_warning")
    assert "쿠팡" in draft.first_comment_label(d) or draft.first_comment_label(d)


def test_zone_link_is_not_treated_as_mismatched_product(tmp_drafts):
    import draft
    zone = dict(ZONE, zone=True)
    d = _draft(subject="건조기 필터", product_keyword="건조기", format="both",
               link_source="toss", toss_links=[zone], products=[])
    comment = draft.first_comment(d)
    assert comment and ZONE["url"] in comment and comment.endswith(draft.TOSS_NOTICE)
    assert not d.get("link_warning")


def test_flip_to_toss_refuses_mismatched_item_and_keeps_coupang(tmp_drafts):
    import draft
    d = _zipper_draft(link_source="coupang")
    msg = draft.flip_link_source(d)
    assert "맞는 토스 상품이 없어요" in msg
    assert draft.link_source(d) == "coupang" and not d.get("toss_links")


def test_flip_to_toss_allows_matching_kettle(tmp_drafts):
    import draft
    d = _draft(subject="전기포트", product_keyword="전기포트", link_source="coupang",
               products=[KETTLE_PRODUCT])
    assert "토스" in draft.flip_link_source(d)
    assert d["link_source"] == "toss" and d["toss_links"][0]["url"] == KETTLE_URL
