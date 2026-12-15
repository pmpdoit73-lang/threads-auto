"""사진 불일치·실패 시 글만 자동 게시(승인 대기 해제) 테스트."""

import draft


def test_photo_mismatch_falls_back_to_text_without_blocking_auto_publish():
    d = {
        "id": "20261215-2100",
        "publish_at": "2026-12-15T21:00:00+09:00",
        "status": "pending",
        "text": "체 손잡이 끝 이 고리, 30년 동안 뭔 줄 알았게...?",
        "has_photo": True,
        "photo_ok": False,
        "products": [],
        "tone_check": {"ok": True, "reason": "ok"},
    }
    d["format"] = draft.default_format(d)
    assert d["format"] == "text"
    assert draft.review_issues(d) == []
    assert draft.needs_ok(d) is False


def test_photo_mismatch_with_products_uses_coupang_without_photo():
    d = {
        "id": "20261215-1400",
        "publish_at": "2026-12-15T14:00:00+09:00",
        "status": "pending",
        "text": "테스트 본문",
        "has_photo": True,
        "photo_ok": False,
        "products": [{"name": "테스트 상품", "url": "https://link.coupang.com/a/test"}],
        "tone_check": {"ok": True, "reason": "ok"},
    }
    d["format"] = draft.default_format(d)
    assert d["format"] == "coupang"
    assert draft.review_issues(d) == []
    assert draft.needs_ok(d) is False


def test_tone_failure_still_requires_approval():
    d = {
        "id": "20261215-2100",
        "publish_at": "2026-12-15T21:00:00+09:00",
        "status": "pending",
        "text": "테스트 본문",
        "has_photo": True,
        "photo_ok": False,
        "products": [],
        "tone_check": {"ok": False, "reason": "광고처럼 보임"},
    }
    assert draft.needs_ok(d) is True
