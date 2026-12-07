"""AI 사진에 글자(깨진 한글)가 안 나오게: 프롬프트 금지 + 검수가 찾은 글자는 흐리게 (12-04 gil)."""
import io

from PIL import Image, ImageDraw

import images


def _img(fmt="PNG"):
    img = Image.new("RGB", (200, 200), "white")
    d = ImageDraw.Draw(img)
    for x in range(0, 200, 4):  # 줄무늬 = 글자처럼 날카로운 부분
        d.line([(x, 0), (x, 200)], fill="black")
    out = io.BytesIO()
    img.save(out, fmt)
    return out.getvalue()


def _var(data, box):
    region = Image.open(io.BytesIO(data)).convert("L").crop(box)
    px = list(region.getdata())
    m = sum(px) / len(px)
    return sum((p - m) ** 2 for p in px) / len(px)


def test_prompts_forbid_text():
    assert "NO TEXT" in images._photo_prompt("a kettle", "kettle")
    assert "NO TEXT" in images._photo_prompt("a kettle", style=images.SCENE_STYLE)
    cf = images._cf_prompt("x" * 5000, "kettle")
    assert "NO TEXT" in cf and len(cf) <= images.CF_PROMPT_MAX


def test_blur_only_text_area():
    data = _img()
    out = images.blur_text(data, [{"x0": 0.0, "y0": 0.0, "x1": 0.4, "y1": 0.4}])
    assert _var(out, (5, 5, 60, 60)) < _var(data, (5, 5, 60, 60)) * 0.3   # 글자 자리는 흐려짐
    assert abs(_var(out, (140, 140, 195, 195)) - _var(data, (140, 140, 195, 195))) < 1  # 나머지는 그대로
    assert out[:4] == b"\x89PNG"


def test_blur_keeps_jpeg_and_handles_bad_boxes():
    data = _img("JPEG")
    out = images.blur_text(data, [{"x0": 0.9, "y0": 0.9, "x1": 0.1, "y1": 0.1}, {"x0": 2, "y0": 2, "x1": 3, "y1": 3}])
    assert out[:3] == b"\xff\xd8\xff"
    assert images.blur_text(data, []) is data
    assert images.blur_text(b"not an image", [{"x0": 0, "y0": 0, "x1": 1, "y1": 1}]) == b"not an image"


def test_only_ai_photos_are_blurred():
    data = _img()
    v = {"text_boxes": [{"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.5}]}
    assert images._ai_clean(data, "Pexels 무료 사진 (작가: a)", v) is data
    assert images._ai_clean(data, "Cloudflare FLUX.1 schnell 생성", v) != data
    assert images._ai_clean(data, "제미나이", None) is data


def _fake_source(images_list, sent):
    def gen():
        for data in images_list:
            v = yield data, "Cloudflare FLUX.1 schnell 생성"
            sent.append(v)
    return gen()


def test_text_photo_is_remade_first(monkeypatch):
    """12-05 gil: 글자가 보이면 흐리게 하기 전에 먼저 글자 없이 다시 만든다."""
    a, b = _img(), _img("JPEG")
    sent = []
    monkeypatch.setattr(images, "_try_cloudflare", lambda d, t: _fake_source([a, b], sent))
    monkeypatch.setattr(images, "_try_gemini", lambda d, t: iter(()))
    monkeypatch.setattr(images, "_try_pexels", lambda d, t: iter(()))
    verdicts = iter([{"match": True, "seen": "kettle", "reason": "", "fix": "",
                      "text_boxes": [{"x0": 0, "y0": 0, "x1": 0.3, "y1": 0.3}]},
                     {"match": True, "seen": "kettle", "reason": "", "fix": "", "text_boxes": []}])
    monkeypatch.setattr(images, "_verify", lambda *a, **k: next(verdicts))
    data, note, ok = images.get_checked_image({"subject": "주전자", "image_prompt": "a kettle"})
    assert data is b and ok is True and "흐림" not in note       # 두 번째(글자 없는) 사진을 그대로 씀
    assert sent and sent[0] is images.TEXT_RETRY


def test_text_left_after_retries_gets_light_blur(monkeypatch):
    a = _img()
    monkeypatch.setattr(images, "_try_cloudflare", lambda d, t: _fake_source([a], []))
    monkeypatch.setattr(images, "_try_gemini", lambda d, t: iter(()))
    monkeypatch.setattr(images, "_try_pexels", lambda d, t: iter(()))
    monkeypatch.setattr(images, "_verify", lambda *x, **k: {"match": True, "seen": "kettle", "reason": "", "fix": "",
                                                            "text_boxes": [{"x0": 0, "y0": 0, "x1": 0.3, "y1": 0.3}]})
    data, note, ok = images.get_checked_image({"subject": "주전자", "image_prompt": "a kettle"})
    assert ok is True and data != a and "글자 살짝 흐림" in note


def test_coupang_photo_not_used_in_posts():
    """12-07 gil: 쿠팡 사진은 광고처럼 보여서 글·영상에 안 씀 (링크는 첫 댓글만)."""
    import draft
    assert draft.USE_COUPANG_PHOTO is False
