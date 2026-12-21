"""첫 댓글 제휴 링크: 쿠팡 ↔ 토스쇼핑 쉐어링크 번갈아 달기 (2026-12-18)."""
import json

import pytest

TOSS_URL = "https://toss.shopping/_m/VObsJ99t"
POOL = {
    "updated_at": "2026-12-17T23:59:00+09:00",
    "notice": "",
    "links": [{"name": "수세미", "url": TOSS_URL, "keywords": ["수세미", "냄비", "스텐"], "uses": 0},
              {"name": "탈취제", "url": "https://toss.shopping/_m/dOSYq7pf", "keywords": ["냄새"], "uses": 0}],
    "fallback": [{"name": "쇼핑 홈", "url": "https://toss.shopping/_m/tv1Vb0pp", "uses": 0}],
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
    d = {"id": "t", "text": "글", "format": "both", "status": "pending",
         "publish_at": "2026-12-18T13:00:00+09:00", "products": [],
         "subject": "스텐 냄비 무지개 물때", "category": "주방", "product_keyword": "스텐 냄비"}
    d.update(kw)
    return d


# ---------- 첫 댓글 문구 ----------

def test_toss_comment_uses_share_link_and_notice():
    import draft
    d = _draft(subject="수세미", product_keyword="수세미", link_source="toss",
               toss_links=[{"name": "수세미", "url": TOSS_URL}],
               products=[{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}])
    assert draft.wants_toss(d) and not draft.wants_coupang(d)
    c = draft.first_comment(d)
    # 레퍼런스 스타일: [광고] → 후킹 한 줄 → 화살표 → 링크 → 대가성 문구
    assert c == (f"[광고]\n설거지·주방 정리 시간 확 줄여줄 꿀템✨\n{draft.AD_ARROWS}\n"
                 f"{TOSS_URL}\n{draft.TOSS_NOTICE}")
    assert c.splitlines()[0] == "[광고]"
    assert c.splitlines()[-1] == draft.TOSS_NOTICE
    assert "토스쇼핑 쉐어링크" in draft.TOSS_NOTICE
    assert len(c) <= draft.THREADS_COMMENT_LIMIT


def test_coupang_comment_still_default():
    import draft
    d = _draft(subject="미지의 물건", category="최근 이슈", product_keyword="잡화",
               products=[{"name": "미지의 물건 쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}])
    assert draft.link_source(d) == "coupang"
    c = draft.first_comment(d)
    assert c == (f"[광고]\n{draft.DEFAULT_COMMENT_HOOK}\n{draft.AD_ARROWS}\n"
                 f"https://link.coupang.com/x\n{draft.COUPANG_NOTICE}")
    assert len(c) <= draft.THREADS_COMMENT_LIMIT


def test_comment_hook_from_explicit_field_or_keywords():
    import draft
    d = _draft(subject="수세미", product_keyword="수세미", link_source="toss",
               toss_links=[{"name": "수세미", "url": TOSS_URL}],
               comment_hook="올 겨울 젖은 운동화 걱정 덜어줄 핫템💕")
    assert draft.comment_hook(d) == "올 겨울 젖은 운동화 걱정 덜어줄 핫템💕"
    assert draft.first_comment(d).splitlines()[1] == "올 겨울 젖은 운동화 걱정 덜어줄 핫템💕"
    shoes = _draft(subject="운동화 건조", category="생활꿀팁", product_keyword="신발 건조기",
                   products=[{"name": "접이식 신발 건조기", "url": "https://link.coupang.com/y", "price": 100}])
    assert draft.comment_hook(shoes) == "올 겨울을 편하고 따뜻하게 만들어줄 핫템💕"
    clean = _draft(subject="욕실 곰팡이", category="청소·세탁·정리", product_keyword="청소",
                   products=[{"name": "욕실 세제", "url": "https://link.coupang.com/z", "price": 100}])
    assert draft.comment_hook(clean) == "집안 청소 스트레스 줄여줄 실속템✨"


def test_comment_stays_within_500_chars():
    import draft
    d = _draft(subject="수세미", product_keyword="수세미", link_source="toss",
               toss_links=[{"name": "수세미", "url": TOSS_URL}],
               comment_hook="아주 긴 후킹 " * 100)
    c = draft.first_comment(d)
    assert len(c) <= draft.THREADS_COMMENT_LIMIT
    assert TOSS_URL in c and c.endswith(draft.TOSS_NOTICE)


def test_text_format_has_no_comment():
    import draft
    d = _draft(format="text", link_source="toss", toss_links=[{"name": "수세미", "url": TOSS_URL}],
               products=[{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}])
    assert draft.first_comment(d) is None


def test_affiliate_comment_wins():
    import draft
    d = _draft(affiliate_comment="직접 넣은 댓글", link_source="toss",
               toss_links=[{"name": "수세미", "url": TOSS_URL}])
    assert draft.first_comment(d) == "직접 넣은 댓글"


# ---------- 번갈아 달기 ----------

def _save(ddir, **kw):
    d = _draft(**kw)
    (ddir / f"{d['id']}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def test_link_turn_alternates(tmp_drafts):
    import draft
    slot = draft.datetime.fromisoformat("2026-12-18T13:00:00+09:00")
    assert draft.link_turn(slot) == "coupang"          # 앞선 글이 없으면 쿠팡
    _save(tmp_drafts, id="a", publish_at="2026-12-18T07:00:00+09:00", link_source="coupang", status="published")
    assert draft.link_turn(slot) == "toss"
    _save(tmp_drafts, id="b", publish_at="2026-12-18T11:00:00+09:00", link_source="toss", status="published")
    assert draft.link_turn(slot) == "coupang"


def test_link_turn_ignores_skipped_and_future(tmp_drafts):
    import draft
    slot = draft.datetime.fromisoformat("2026-12-18T13:00:00+09:00")
    _save(tmp_drafts, id="a", publish_at="2026-12-18T07:00:00+09:00", link_source="coupang", status="published")
    _save(tmp_drafts, id="b", publish_at="2026-12-18T11:00:00+09:00", link_source="coupang", status="skipped")
    _save(tmp_drafts, id="c", publish_at="2026-12-18T16:00:00+09:00", link_source="coupang", status="pending")
    assert draft.link_turn(slot) == "toss"  # 건너뛴 글·뒤 시간 글은 세지 않음


def test_assign_link_toss_on_turn_with_matching_product(tmp_drafts):
    import draft
    _save(tmp_drafts, id="a", publish_at="2026-12-18T07:00:00+09:00", link_source="coupang", status="published")
    d = _draft(subject="수세미", product_keyword="수세미",
               products=[{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}])
    draft.assign_link(d)
    assert d["link_source"] == "toss" and d["toss_links"][0]["url"] == TOSS_URL


def test_assign_link_best_post_skips_zone_fallback(tmp_drafts):
    import draft
    _save(tmp_drafts, id="a", publish_at="2026-12-18T07:00:00+09:00", link_source="coupang", status="published")
    d = _draft(subject="핫팩", product_keyword="핫팩", category="생활",
               best_of={"name": "핫팩"}, products=[{"name": "핫팩", "url": "https://link.coupang.com/y", "price": 100}])
    draft.assign_link(d)
    assert d["link_source"] == "coupang" and not d.get("toss_links")  # 특정 상품 글엔 지면 링크 안 씀


def test_assign_link_generic_post_uses_zone_fallback(tmp_drafts):
    import draft
    _save(tmp_drafts, id="a", publish_at="2026-12-18T07:00:00+09:00", link_source="coupang", status="published")
    d = _draft(subject="건조기 필터", product_keyword="건조기", category="생활")
    draft.assign_link(d)
    assert d["link_source"] == "toss" and d["toss_links"][0]["url"] == "https://toss.shopping/_m/tv1Vb0pp"


def test_flip_link_source(tmp_drafts):
    import draft
    d = _draft(subject="수세미", product_keyword="수세미",
               products=[{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}])
    assert "토스" in draft.flip_link_source(d) and draft.wants_toss(d)
    assert "쿠팡" in draft.flip_link_source(d) and draft.wants_coupang(d)


# ---------- 게시 ----------

def test_poll_posts_toss_comment_as_first_reply(monkeypatch):
    import poll
    calls = []
    monkeypatch.setattr(poll.threads_api, "permalink", lambda pid: "link")
    monkeypatch.setattr(poll.threads_api, "post",
                        lambda text, reply_to_id=None, **k: calls.append((text, reply_to_id)) or "RID")
    monkeypatch.setattr(poll.draft, "save", lambda d: None)
    monkeypatch.setattr(poll.draft, "refresh", lambda d: None)
    d = _draft(subject="수세미", product_keyword="수세미", status="approved", link_source="toss",
               toss_links=[{"name": "수세미", "url": TOSS_URL}],
               products=[{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}])
    expected = poll.draft.first_comment(d)
    poll._finish(d, "PID")
    assert calls == [(expected, "PID")]
    assert calls[0][0].startswith(f"[광고]\n") and TOSS_URL in calls[0][0]
    assert d["reply_id"] == "RID" and d["reply_source"] == "toss"
    assert d["status"] == "published" and "error" not in d


def test_poll_comment_failure_keeps_post_published(monkeypatch):
    import poll
    def boom(*a, **k):
        raise RuntimeError("댓글 오류")
    monkeypatch.setattr(poll.threads_api, "permalink", lambda pid: "link")
    monkeypatch.setattr(poll.threads_api, "post", boom)
    monkeypatch.setattr(poll.draft, "save", lambda d: None)
    monkeypatch.setattr(poll.draft, "refresh", lambda d: None)
    d = _draft(subject="수세미", product_keyword="수세미", status="approved", link_source="toss",
               toss_links=[{"name": "수세미", "url": TOSS_URL}])
    poll._finish(d, "PID")
    assert d["status"] == "published"
    assert "토스쇼핑 쉐어링크" in d["error"]
