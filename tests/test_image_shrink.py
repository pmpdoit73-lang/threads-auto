"""Claude API 10MB 이미지 한도(400) 방지 — API로 보내는 사진 사본 축소 테스트.

2026-12-21 실제 오류: 쿠팡 상품 사진 11,575,620 bytes
→ 400 messages.0.content.0.image.source.base64: image exceeds 10 MB maximum
"""

import base64
import functools
import io
import json
import random

from PIL import Image

import image_shrink
import writer

MAX_API = 10 * 1024 * 1024  # Anthropic 이미지 한도 (10MB)
TARGET_BYTES = 3_500_000    # 원본 바이트 목표
TARGET_B64 = 5_000_000      # base64 문자열 목표


@functools.lru_cache(maxsize=1)
def big_png():
    """실제 10MB를 넘는 고해상도 노이즈 PNG (무작위 픽셀이라 압축이 안 됨)."""
    rnd = random.Random(20261221)
    w = h = 2100
    img = Image.frombytes("RGB", (w, h), rnd.randbytes(w * h * 3))
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    data = buf.getvalue()
    assert len(data) > MAX_API
    return data


def test_shrink_big_png_under_api_limits():
    raw = big_png()
    assert len(raw) > MAX_API  # 입력이 실제로 10MB 초과

    out = image_shrink.shrink_for_api(raw)

    assert out[:3] == b"\xff\xd8\xff"  # JPEG로 저장
    im = Image.open(io.BytesIO(out))
    assert im.format == "JPEG" and max(im.size) <= image_shrink.MAX_SIDE
    assert len(out) <= TARGET_BYTES
    b64 = base64.b64encode(out)
    assert len(b64) <= TARGET_B64 and len(b64) < MAX_API
    assert len(raw) > MAX_API and raw[:4] == b"\x89PNG"  # 원본 바이트는 그대로


def test_image_block_is_shrunk_jpeg_copy():
    block = image_shrink.image_block(big_png())
    assert block["type"] == "image" and block["source"]["type"] == "base64"
    assert block["source"]["media_type"] == "image/jpeg"
    assert len(base64.b64decode(block["source"]["data"])) <= TARGET_BYTES
    assert len(block["source"]["data"]) < MAX_API


def test_exif_rotation_is_applied():
    img = Image.new("RGB", (400, 200), (200, 30, 30))
    exif = Image.Exif()
    exif[274] = 6  # 세로로 찍힌 사진 (90도 회전 필요)
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)

    out = image_shrink.shrink_for_api(buf.getvalue())

    assert Image.open(io.BytesIO(out)).size == (200, 400)


def test_rgba_png_becomes_white_background_jpeg():
    img = Image.new("RGBA", (64, 64), (255, 0, 0, 0))  # 투명
    buf = io.BytesIO()
    img.save(buf, "PNG")

    out = image_shrink.shrink_for_api(buf.getvalue())

    assert out[:3] == b"\xff\xd8\xff"
    px = Image.open(io.BytesIO(out)).convert("RGB").getpixel((10, 10))
    assert min(px) > 240  # 투명한 곳은 검게 굳지 않고 흰색


def test_undecodable_bytes_pass_through():
    assert image_shrink.shrink_for_api(b"not an image") == b"not an image"


# ---------- Claude로 사진을 보내는 모든 호출 지점 ----------

ANSWER = {
    "seen": "세탁기", "match": True, "reason": "일치", "fix": "", "text_boxes": [],
    "is_post": True, "author": "a", "views": 10, "likes": 1, "replies": 0, "reposts": 0,
    "hook_type": "질문", "why_it_works": "x", "format_rules": ["a"],
    "issue": "이슈", "angle": "각도", "category": "주방", "subject": "세탁기",
    "subject_en": "washing machine", "hooks": ["h1"], "text": "세탁기 얘기\n둘째 줄\n셋째 줄",
    "image_prompt": "prompt", "photo_query": "q", "product_keyword": "세탁기", "comment_hook": "후킹",
}


class _Block:
    type = "text"

    def __init__(self, text):
        self.text = text


class _Usage:
    input_tokens = 1
    output_tokens = 1
    cache_read_input_tokens = 0


class _Resp:
    stop_reason = "end_turn"
    model = "fake-model"
    usage = _Usage()

    def __init__(self):
        self.content = [_Block(json.dumps(ANSWER, ensure_ascii=False))]


class _Messages:
    def __init__(self, calls):
        self.calls = calls

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _Resp()


class _Beta:
    def __init__(self, calls):
        self.messages = _Messages(calls)


class _Client:
    def __init__(self, calls):
        self.beta = _Beta(calls)


def test_every_claude_image_call_sends_shrunk_copy(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(writer.anthropic, "Anthropic", lambda: _Client(calls))
    monkeypatch.setattr(writer, "USAGE_LOG", tmp_path / "api_usage.jsonl")
    big = big_png()

    writer.check_photo(big, "세탁기")                                  # 사진 검수
    writer.read_snapshot(big)                                          # 벤치마킹 캡처 읽기
    writer.write_for_best({"name": "세탁기"}, image=big)                # 쿠팡 생활정보 글
    writer.write_for_media("세탁기", "photo", images=[big])             # gil이 보낸 사진 글

    assert len(calls) == 4
    for kw in calls:
        content = kw["messages"][0]["content"]
        assert isinstance(content, list)
        imgs = [b for b in content if b.get("type") == "image"]
        assert len(imgs) == 1
        src = imgs[0]["source"]
        assert src["type"] == "base64" and src["media_type"] == "image/jpeg"
        raw = base64.b64decode(src["data"])
        assert raw[:3] == b"\xff\xd8\xff"
        assert len(raw) <= TARGET_BYTES
        assert len(src["data"]) <= TARGET_B64 and len(src["data"]) < MAX_API
        assert max(Image.open(io.BytesIO(raw)).size) <= image_shrink.MAX_SIDE
