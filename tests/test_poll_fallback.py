"""사진·영상 업로드가 안 되면 글만이라도 게시 (12-04 gil '발행이 되는 게 중요')."""
import pytest


def _draft():
    return {"id": "t", "text": "글", "format": "text", "status": "approved", "products": [],
            "publish_at": "2026-12-04T15:20:00+09:00",
            "media": {"kind": "video", "file_id": "V", "product_video": True,
                      "album": [{"type": "video", "file_id": "V"}, {"type": "photo", "file_id": "P"}]}}


def _patch(monkeypatch, poll, album_error):
    calls = []
    def bad_album(d, files=None):
        raise album_error
    monkeypatch.setattr(poll, "album_urls", bad_album)
    monkeypatch.setattr(poll.threads_api, "post_carousel", lambda *a, **k: pytest.fail("캐러셀은 안 불려야 함"))
    monkeypatch.setattr(poll.threads_api, "post", lambda text, **k: calls.append((text, k)) or "PID")
    monkeypatch.setattr(poll.threads_api, "permalink", lambda pid: "link")
    return calls


def test_upload_failure_waits_by_default(monkeypatch):
    import poll
    calls = _patch(monkeypatch, poll, poll.hosting.UploadFailed("사진·영상 업로드 실패 (전부)"))
    monkeypatch.setattr(poll.draft, "save", lambda d: None)
    monkeypatch.setattr(poll.draft, "refresh", lambda d: None)
    d = _draft()
    poll.try_publish(d)
    assert calls == []                      # 글만 올리지 않음
    assert d["status"] == "approved"        # 실패로 두지 않고 다음 확인 때 다시
    assert d["media_wait"] == 1 and "미뤘어요" in d["error"]


def test_upload_failure_posts_text_only(monkeypatch):
    import poll
    monkeypatch.setattr(poll, "TEXT_ONLY_FALLBACK", True)
    calls = _patch(monkeypatch, poll, poll.hosting.UploadFailed("사진·영상 업로드 실패 (전부)"))
    d = _draft()
    poll.publish(d)
    assert d["status"] == "published" and d["permalink"] == "link"
    assert calls[0][1] == {}  # 사진·영상 없이 글만
    assert "글만 올렸어요" in d["error"] and d["media_dropped"]


def test_format_error_posts_text_only(monkeypatch):
    import poll
    monkeypatch.setattr(poll, "TEXT_ONLY_FALLBACK", True)
    calls = _patch(monkeypatch, poll, RuntimeError("쓰레드 오류: The image format is not supported (2207083)"))
    d = _draft()
    poll.publish(d)
    assert d["status"] == "published" and calls


def test_other_errors_still_fail(monkeypatch):
    import poll
    _patch(monkeypatch, poll, RuntimeError("Invalid OAuth access token"))
    d = _draft()
    monkeypatch.setattr(poll.draft, "save", lambda d: None)
    monkeypatch.setattr(poll.draft, "refresh", lambda d: None)
    poll.try_publish(d)
    assert d["status"] == "failed" and "OAuth" in d["error"]


def test_all_hosts_fail_raises_uploadfailed(monkeypatch):
    import hosting
    monkeypatch.setattr(hosting, "r2_ready", lambda: False)
    def boom(data, name):
        raise RuntimeError("down")
    monkeypatch.setattr(hosting, "HOSTS", [("a", boom)])
    with pytest.raises(hosting.UploadFailed):
        hosting.upload_temp(b"\x89PNG", "x.png")


def test_media_wait_does_not_hold_best_post_for_approval():
    """12-05: 미뤄 둔 영상 글이 '영상 실패'로 잘못 승인 대기에 걸려 재시도가 멈추던 문제."""
    import draft
    d = {"best_of": {"name": "x"}, "error": f"{draft.MEDIA_WAIT_NOTE} (1번째, 20분 뒤 다시 시도)"}
    assert draft.review_issues(d) == []
    d["error"] = "상품 영상 만들기 실패"
    assert draft.review_issues(d)
