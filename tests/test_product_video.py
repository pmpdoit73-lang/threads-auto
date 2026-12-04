"""쿠팡 상품 영상·베스트 상품 고르기."""

import io
import shutil

import pytest
from PIL import Image

import editor

needs_tools = pytest.mark.skipif(editor._font_path() is None or not shutil.which("ffmpeg"),
                                 reason="ffmpeg·한글 폰트 없음")


def _jpg():
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), (40, 140, 220)).save(buf, "JPEG")
    return buf.getvalue()


@needs_tools
def test_product_video_vertical(tmp_path):
    scenes = [{"caption": "빨래 냄새 나?", "narration": "a"}, {"caption": "이거 한 통", "narration": "b"}]
    out = editor.product_video(_jpg(), scenes, "10,990원")
    assert b"ftyp" in out[:64] and len(out) > 10000


def test_voice_wraps_pcm():
    import voice
    wav = voice._as_wav(b"\x00\x00" * 2400)
    assert wav[:4] == b"RIFF" and abs(editor._wav_seconds(wav) - 0.1) < 0.01


def test_voice_none_without_key(monkeypatch):
    import voice
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert voice.speak("안녕") is None


def test_pick_best_skips_recent(monkeypatch):
    import draft
    monkeypatch.setattr(draft, "_best_log", lambda: [{"date": "2999-01-01", "name": "탐사 액체세제 3L"}])
    monkeypatch.setattr(draft, "used_topics", lambda days=30: [("12-01", "실리콘 랩", "")])
    items = [{"name": "탐사 액체세제 3L", "image": "x", "url": "1", "category": "생활용품", "rank": 1},
             {"name": "실리콘 랩 뚜껑 5종", "image": "x", "url": "2", "category": "생활용품", "rank": 2},
             {"name": "스텐 수세미 10개", "image": "x", "url": "3", "category": "생활용품", "rank": 3}]
    monkeypatch.setattr(draft.coupang, "best_products", lambda cid: items)
    assert draft.pick_best(1)[0]["url"] == "3"


def test_make_product_video_sets_media(monkeypatch):
    import draft
    monkeypatch.setattr(draft.coupang, "download_image", lambda url: _jpg())
    monkeypatch.setattr(draft.writer, "product_video_script", lambda text, p, r=None: [{"caption": "후킹", "narration": "읽기"}])
    monkeypatch.setattr(draft.voice, "speak", lambda text: None)
    monkeypatch.setattr(editor, "product_video", lambda *a: b"\x00\x00\x00\x18ftypmp42" + b"0" * 2000)
    monkeypatch.setattr(draft.telegram, "send_media_preview", lambda items, caption="": ["VID"])
    monkeypatch.setattr(draft, "save", lambda d: None)
    d = {"id": "t", "text": "글", "format": "both", "product": 0, "publish_at": "2026-12-04T11:00:00+09:00",
         "products": [{"name": "세제", "price": 10990, "url": "u", "image": "i"}]}
    draft.make_product_video(d)
    assert d["media"]["file_id"] == "VID" and d["media"]["product_video"] and d["format"] == "coupang"
    labels = [b["text"] for row in draft.keyboard({**d, "status": "pending"}) for b in row]
    assert "↩️ 사진 글로" in labels
    draft.drop_product_video(d)
    assert "media" not in d and d["format"] == "both"


def test_bgm_length():
    wav = editor.make_bgm(2.0)
    assert abs(editor._wav_seconds(wav) - 2.0) < 0.01


def test_best_categories_are_household_only():
    import coupang
    assert 1016 not in coupang.BEST_CATEGORIES  # 폰·이어폰이 많은 가전디지털은 뺌


@needs_tools
def test_product_video_has_bgm(tmp_path):
    import subprocess
    out = editor.product_video(_jpg(), [{"caption": "후킹", "narration": "a"}], "1,000원")
    f = tmp_path / "o.mp4"
    f.write_bytes(out)
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(f)],
                             capture_output=True, text=True).stdout
    assert "audio" in streams


def test_review_caption_routing():
    import poll
    assert poll.is_review([{"caption": "리뷰 매직캔 리필"}])
    assert not poll.is_review([{"caption": "리뷰어 추천"}, {}])
    assert poll.post_topic({"caption": "리뷰 매직캔"}) is None  # 게시용 사진으로 오해하지 않게


def test_apply_reviews_targets_matching_draft(monkeypatch, tmp_path):
    import draft
    monkeypatch.setattr(draft, "REVIEWS_FILE", tmp_path / "reviews.json")
    a = {"id": "a", "status": "pending", "text": "글A", "products": [{"name": "스텐 수세미 10개"}]}
    b = {"id": "b", "status": "pending", "text": "글B", "products": [{"name": "매직캔 매직롤 280 리필"}]}
    monkeypatch.setattr(draft, "open_drafts", lambda: [b, a])
    info = {"product": "매직캔 매직롤 280 리필 봉투", "is_review": True, "count": "", "points": ["냄새 안 남"], "cons": []}
    assert draft.review_target(info)["id"] == "b"
    draft.save_reviews(info)
    assert draft.find_reviews("매직캔 매직롤 280 리필")["points"] == ["냄새 안 남"]
    monkeypatch.setattr(draft.writer, "rewrite_with_reviews", lambda d, r: "새 글")
    monkeypatch.setattr(draft, "save", lambda d: None)
    draft.apply_reviews(b, info)
    assert b["text"] == "새 글" and b["reviews"]["points"] == ["냄새 안 남"]
