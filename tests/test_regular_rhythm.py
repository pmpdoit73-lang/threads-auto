"""정기 발행 리듬: 시간 간격(2시간 이상)과 쿠팡 ↔ 토스쇼핑 번갈아 달기 (2026-12-18)."""
import json
from datetime import datetime, timedelta

import pytest

MIN_GAP = timedelta(hours=2)


def _day_slots():
    import draft
    return sorted([datetime(2026, 12, 18, h, m) for h, m in (draft.SLOTS + draft.BEST_SLOTS)])


def test_regular_slots_are_at_least_two_hours_apart():
    slots = _day_slots()
    assert len(slots) >= 3, "정기 발행은 하루 3편 이상"
    gaps = [b - a for a, b in zip(slots, slots[1:])]
    assert all(g >= MIN_GAP for g in gaps), f"간격이 2시간보다 짧아요: {[str(g) for g in gaps]}"


def test_slots_unique_and_split_between_kinds():
    import draft
    photo = {datetime(2026, 12, 18, h, m) for h, m in draft.SLOTS}
    video = {datetime(2026, 12, 18, h, m) for h, m in draft.BEST_SLOTS}
    assert not photo & video  # 같은 시간에 두 편이 겹치지 않음


@pytest.fixture
def tmp_drafts(tmp_path, monkeypatch):
    import draft
    ddir = tmp_path / "drafts"
    ddir.mkdir()
    pool = tmp_path / "state" / "toss_links.json"
    pool.parent.mkdir()
    pool.write_text(json.dumps({
        "links": [{"name": "수세미", "url": "https://toss.shopping/_m/VObsJ99t",
                   "keywords": ["수세미", "냄비", "주방"], "uses": 0}],
        "fallback": [{"name": "쇼핑 홈", "url": "https://toss.shopping/_m/tv1Vb0pp", "uses": 0}],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(draft, "DRAFT_DIR", ddir)
    monkeypatch.setattr(draft, "TOSS_POOL_FILE", pool)
    return ddir


def test_day_alternates_coupang_and_toss(tmp_drafts):
    """하루 정기 회차를 차례로 만들면 첫 댓글이 쿠팡/토스 번갈아 달린다."""
    import draft
    pattern = []
    for slot in _day_slots():
        if slot.hour == 21:  # 21시 글은 링크 없이 (인스타 홍보)
            continue
        d = {"id": f"d{slot:%H%M}", "text": "글", "format": "both", "status": "pending",
             "publish_at": slot.isoformat(), "product": 0,
             "subject": "스텐 냄비 무지개 물때", "category": "주방", "product_keyword": "스텐 냄비",
             "products": [{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}]}
        draft.assign_link(d)
        d["format"] = draft.default_format(d)
        pattern.append(draft.link_source(d))
        (tmp_drafts / f"{d['id']}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert pattern == ["coupang", "toss", "coupang", "toss", "coupang"], pattern


def test_no_link_at_nine_pm(tmp_drafts):
    import draft
    d = {"id": "n", "text": "글", "format": "both", "status": "pending", "product": 0, "has_photo": True,
         "publish_at": "2026-12-18T21:00:00+09:00", "subject": "스텐 냄비",
         "products": [{"name": "쿠팡 상품", "url": "https://link.coupang.com/x", "price": 100}]}
    draft.assign_link(d)               # 21시 글은 링크 돌리기에 넣지 않음 (풀 uses도 안 올림)
    assert not d.get("link_source") and not d.get("toss_links")
    d["format"] = draft.default_format(d)
    assert d["format"] == "photo" and draft.first_comment(d) is None
