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
    monkeypatch.setattr(draft.writer, "product_video_script", lambda text, p: [{"caption": "후킹", "narration": "읽기"}])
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
