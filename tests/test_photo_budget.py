"""사진 검수 API 절감 (2026-12-08 gil: "API를 적게 쓰는 방식으로").

- 사진 한 장에 Claude 검수는 MAX_PHOTO_CHECKS번을 넘지 않는다.
- 맞는 사진이 나오면 그 자리에서 바로 끝난다 (조기 종료).
"""

import images


def _img(tag):
    return f"IMG-{tag}".encode()


def _source(prefix, count, sent=None):
    """count장을 내놓는 가짜 소스 (검수 결과를 send로 돌려받음)."""
    def gen():
        for i in range(count):
            v = yield _img(f"{prefix}{i}"), f"{prefix} 생성"
            if sent is not None:
                sent.append(v)
    return gen()


def _mismatch(n):
    return {"match": False, "seen": f"다른 물건{n}", "reason": "-", "fix": "show the right thing",
            "text_boxes": []}


def test_photo_checks_stop_at_budget(monkeypatch):
    calls = []
    monkeypatch.setattr(images, "_try_cloudflare", lambda d, t: _source("cf", 3))
    monkeypatch.setattr(images, "_try_gemini", lambda d, t: _source("gm", 3))
    monkeypatch.setattr(images, "_try_pexels", lambda d, t: _source("px", 3))
    monkeypatch.setattr(images, "_verify",
                        lambda *a, **k: (calls.append(1), _mismatch(len(calls)))[1])
    data, note, ok = images.get_checked_image({"subject": "주전자", "image_prompt": "a kettle"})
    assert len(calls) == images.MAX_PHOTO_CHECKS   # 예산(4번)에서 멈춤 (예전엔 소스마다 2+3+5=10번까지)
    assert ok is False and data == _img("cf0")     # 첫 사진으로 마무리 (지금과 같은 불일치 처리)


def test_first_matching_photo_ends_immediately(monkeypatch):
    calls = []
    monkeypatch.setattr(images, "_try_cloudflare", lambda d, t: iter(()))
    monkeypatch.setattr(images, "_try_gemini", lambda d, t: _source("gm", 3))
    monkeypatch.setattr(images, "_try_pexels", lambda d, t: _source("px", 3))
    monkeypatch.setattr(images, "_verify",
                        lambda *a, **k: (calls.append(1), {"match": True, "seen": "주전자", "reason": "-",
                                                           "fix": "", "text_boxes": []})[1])
    data, note, ok = images.get_checked_image({"subject": "주전자", "image_prompt": "a kettle"})
    assert len(calls) == 1 and ok is True and data == _img("gm0")


def test_text_photo_not_remade_when_budget_is_gone(monkeypatch):
    """예산이 끝났으면 '글자 없이 다시 만들기'도 하지 않고 지금 사진을 살짝 흐려서 쓴다."""
    sent = []
    monkeypatch.setattr(images, "_try_cloudflare", lambda d, t: _source("cf", 1, sent))
    monkeypatch.setattr(images, "_try_gemini", lambda d, t: _source("gm", 3))
    monkeypatch.setattr(images, "_try_pexels", lambda d, t: _source("px", 3))
    verdict = {"match": True, "seen": "주전자", "reason": "-", "fix": "",
               "text_boxes": [{"x0": 0.1, "y0": 0.1, "x1": 0.4, "y1": 0.4}]}
    monkeypatch.setattr(images, "_verify", lambda *a, **k: verdict)
    monkeypatch.setattr(images, "MAX_PHOTO_CHECKS", 1)
    data, note, ok = images.get_checked_image({"subject": "주전자", "image_prompt": "a kettle"})
    assert ok is True and "흐림" in note and sent == []   # 다시 만들기 요청을 보내지 않음
