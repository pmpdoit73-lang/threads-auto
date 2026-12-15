"""Cloudflare Workers AI(FLUX.1 schnell) 사진 폴백 테스트.

바깥으로 나가는 호출(Gemini·Cloudflare·Pexels·Claude 검수)은 모두 가짜로 바꿔서
순서와 설정 유무에 따른 동작만 확인한다.
"""

import base64
import sys
import types
from pathlib import Path

import pytest

import images

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"
PNG_B64 = base64.b64encode(PNG).decode()
CF_URL = ("https://api.cloudflare.com/client/v4/accounts/acc-123/ai/run/"
          "@cf/black-forest-labs/flux-1-schnell")

MATCH = {"match": True, "seen": "전기포트", "reason": "글의 물건과 같음", "fix": ""}
MISS = {"match": False, "seen": "밥솥", "reason": "다른 물건", "fix": "Show the electric kettle itself."}


class FakeResp:
    def __init__(self, payload=None, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("CF_ACCOUNT_ID", "CF_API_TOKEN", "GEMINI_API_KEY", "PEXELS_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def cf_env(monkeypatch):
    monkeypatch.setenv("CF_ACCOUNT_ID", "acc-123")
    monkeypatch.setenv("CF_API_TOKEN", "tok-123")


def fake_writer(monkeypatch, *answers):
    """Claude 사진 검수 대신 정해 둔 답을 차례로. 답이 하나 남으면 계속 같은 답."""
    box = {"answers": list(answers), "calls": []}

    def check_photo(image_bytes, subject, subject_en="", text=""):
        box["calls"].append({"bytes": image_bytes, "subject": subject})
        return box["answers"].pop(0) if len(box["answers"]) > 1 else box["answers"][0]

    module = types.ModuleType("writer")
    module.check_photo = check_photo
    monkeypatch.setitem(sys.modules, "writer", module)
    return box


def fake_gemini(monkeypatch, data=PNG, error=None):
    calls = []

    def gemini_image(prompt, must_show=""):
        calls.append({"prompt": prompt, "must_show": must_show})
        if error is not None:
            raise error
        return data

    monkeypatch.setattr(images, "gemini_image", gemini_image)
    return calls


def fake_cloudflare(monkeypatch, payload=None, status_code=200):
    """Cloudflare REST 호출을 가로채 요청 내용을 모아 둔다."""
    calls = []

    def post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json})
        if payload is not None:
            return FakeResp(payload, status_code)
        return FakeResp({"success": True, "result": {"image": PNG_B64}, "errors": []}, status_code)

    monkeypatch.setattr(images.requests, "post", post)
    return calls


def fake_pexels(monkeypatch, count=2):
    photos = [(f"https://pexels.test/{i}.jpg", f"작가{i}") for i in range(count)]
    monkeypatch.setattr(images, "pexels_photos", lambda q, count=5: photos)
    monkeypatch.setattr(images, "download", lambda url: b"PEXELS:" + url.encode())
    return photos


def make_draft():
    return {
        "subject": "전기포트",
        "subject_en": "electric kettle",
        "text": "글 본문",
        "image_prompt": "an electric kettle on the kitchen counter",
        "photo_query": "electric kettle",
    }


# ---------- Cloudflare 호출 규격 ----------

def test_cloudflare_request_matches_official_spec(cf_env, monkeypatch):
    calls = fake_cloudflare(monkeypatch)
    data = images.cloudflare_image("an electric kettle", must_show="electric kettle")

    assert data == PNG
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == CF_URL
    assert call["headers"] == {"Authorization": "Bearer tok-123"}
    # 이 모델이 받는 입력은 prompt·steps 둘뿐 (seed를 보내면 400)
    assert set(call["json"]) == {"prompt", "steps"}
    assert call["json"]["steps"] == 8
    assert "an electric kettle" in call["json"]["prompt"]
    assert "clearly showing electric kettle" in call["json"]["prompt"]
    assert call["json"]["prompt"].startswith("Realistic smartphone photo clearly showing electric kettle")


def test_cloudflare_prompt_is_cut_to_model_limit_but_keeps_subject(cf_env, monkeypatch):
    calls = fake_cloudflare(monkeypatch)
    images.cloudflare_image("k" * 5000, must_show="electric kettle")
    prompt = calls[0]["json"]["prompt"]
    assert len(prompt) == images.CF_PROMPT_MAX == 2048
    # 핵심 물건이 프롬프트 맨 앞에 오고, 꼬리 스타일 규칙도 보존된다
    assert prompt.startswith("Realistic smartphone photo clearly showing electric kettle")
    assert "Subject: " + "k" * 100 in prompt
    assert prompt.endswith(images.CF_STYLE)


def test_cloudflare_image_needs_both_env(monkeypatch):
    monkeypatch.setenv("CF_ACCOUNT_ID", "acc-123")  # 토큰 없음
    calls = fake_cloudflare(monkeypatch)
    with pytest.raises(RuntimeError):
        images.cloudflare_image("a kettle")
    assert calls == []


def test_cloudflare_error_payload_raises(cf_env, monkeypatch):
    fake_cloudflare(monkeypatch, payload={
        "success": False, "result": None, "errors": [{"code": 3040, "message": "quota exceeded"}]})
    with pytest.raises(RuntimeError, match="quota exceeded"):
        images.cloudflare_image("a kettle")


def test_cloudflare_http_error_raises(cf_env, monkeypatch):
    fake_cloudflare(monkeypatch, payload={"success": True, "result": {"image": PNG_B64}},
                    status_code=429)
    with pytest.raises(RuntimeError, match="429"):
        images.cloudflare_image("a kettle")


def test_cloudflare_missing_image_raises(cf_env, monkeypatch):
    fake_cloudflare(monkeypatch, payload={"success": True, "result": {}})
    with pytest.raises(RuntimeError):
        images.cloudflare_image("a kettle")


def test_gemini_and_cloudflare_use_same_prompt(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g-123")
    captured = {}

    def post(url, params=None, json=None, timeout=None):
        captured["url"] = url
        captured["text"] = json["contents"][0]["parts"][0]["text"]
        return FakeResp({"candidates": [{"content": {"parts": [{"inlineData": {"data": PNG_B64}}]}}]})

    monkeypatch.setattr(images.requests, "post", post)
    assert images.gemini_image("a kettle", must_show="kettle") == PNG
    assert captured["text"] == images._photo_prompt("a kettle", "kettle")
    assert "generativelanguage.googleapis.com" in captured["url"]


# ---------- 순서: Gemini → Cloudflare → Pexels ----------

def test_gemini_used_when_no_cloudflare_config(monkeypatch):
    gemini = fake_gemini(monkeypatch)
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft())

    assert (data, ok) == (PNG, True)
    assert note.startswith("제미나이 생성")
    assert len(gemini) == 1
    assert cloudflare == []  # 설정이 없으면 Cloudflare로 아예 가지 않는다


def test_gemini_quota_error_falls_back_to_cloudflare(cf_env, monkeypatch):
    fake_gemini(monkeypatch, error=RuntimeError("429 RESOURCE_EXHAUSTED"))
    cloudflare = fake_cloudflare(monkeypatch)
    pexels = fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft())

    assert (data, ok) == (PNG, True)
    assert note == "Cloudflare FLUX.1 schnell 생성 · ✅ 글과 일치 확인"
    assert len(cloudflare) == 1
    assert pexels  # (사진 목록은 만들어 두기만 하고 쓰이지 않음)


def test_no_gemini_key_falls_back_to_cloudflare(cf_env, monkeypatch):
    fake_gemini(monkeypatch, error=RuntimeError("GEMINI_API_KEY 없음"))
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    _, note, ok = images.get_checked_image(make_draft())
    assert ok is True
    assert note.startswith("Cloudflare")
    assert len(cloudflare) == 1


def test_cloudflare_mismatch_retries_then_goes_to_next_source(cf_env, monkeypatch):
    """12-14 gil: Cloudflare도 한 번 더 그려 보고, 그래도 안 맞으면 다음 소스로 넘어간다."""
    fake_gemini(monkeypatch, error=RuntimeError("429"))
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    # Cloudflare 사진 2번 모두 불일치 → Pexels 사진이 일치
    fake_writer(monkeypatch, MISS, MISS, MATCH)

    data, note, ok = images.get_checked_image(make_draft())

    assert len(cloudflare) == images.CF_TRIES == 2   # 처음 + 실패 사유 반영해 다시 1번
    assert "IMPORTANT" not in cloudflare[0]["json"]["prompt"]
    # 2번째 프롬프트에는 무엇이 잘못 나왔는지와 고칠 점이 들어간다
    assert "IMPORTANT" in cloudflare[1]["json"]["prompt"]
    assert "Show the electric kettle itself." in cloudflare[1]["json"]["prompt"]
    assert "clearly showing electric kettle" in cloudflare[1]["json"]["prompt"]
    assert data == b"PEXELS:https://pexels.test/0.jpg"
    assert ok is True


def test_cloudflare_second_try_matches_stops_there(cf_env, monkeypatch):
    """재시도에서 맞으면 그 자리에서 끝나고 다음 소스는 부르지 않는다 (검수 낭비 없음)."""
    gemini = fake_gemini(monkeypatch, error=RuntimeError("429"))
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MISS, MATCH)

    data, note, ok = images.get_checked_image(make_draft())

    assert (data, ok) == (PNG, True)
    assert note.startswith("Cloudflare FLUX.1 schnell 생성")
    assert len(cloudflare) == 2
    assert gemini == []   # 맞는 사진이 나와 Cloudflare에서 끝남


def test_gemini_retries_with_fix_prompt(monkeypatch):
    """글과 안 맞으면 제미나이는 '무엇이 잘못 나왔는지' 알려 주고 한 번 더 그린다 (품질 유지)."""
    monkeypatch.setenv("GEMINI_API_KEY", "g-123")
    prompts = []

    def gemini_image(prompt, must_show=""):
        prompts.append(prompt)
        return PNG

    monkeypatch.setattr(images, "gemini_image", gemini_image)
    fake_writer(monkeypatch, MISS, MATCH)

    _, note, ok = images.get_checked_image(make_draft())

    assert images.GEMINI_TRIES == 2 and len(prompts) == 2
    assert "IMPORTANT" not in prompts[0]
    assert "IMPORTANT" in prompts[1] and "Show the electric kettle itself." in prompts[1]
    assert ok is True and note.startswith("제미나이 생성")


def test_check_budget_covers_two_tries_per_source(cf_env, monkeypatch):
    """검수 예산은 Cloudflare 2 + 제미나이 2 + Pexels 2 = 6회까지 (재시도 몫까지 남아 있음)."""
    assert images.MAX_PHOTO_CHECKS == images.CF_TRIES + images.GEMINI_TRIES + images.PEXELS_CHECKS == 6


def test_style_prompt_asks_for_clean_room(cf_env, monkeypatch):
    """12-14 gil: 'real lived-in clutter' 때문에 잡동사니만 그려지던 것을 'a clean ... apartment'로 완화."""
    assert "clutter" not in images.STYLE
    assert "a clean ordinary Korean apartment" in images.STYLE


def test_cloudflare_failure_falls_back_to_pexels(cf_env, monkeypatch):
    fake_gemini(monkeypatch, error=RuntimeError("429"))
    fake_cloudflare(monkeypatch, payload={"success": False, "errors": [{"message": "boom"}]})
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft())
    assert ok is True
    assert note.startswith("Pexels 무료 사진")


def test_no_cloudflare_config_goes_straight_to_pexels(monkeypatch):
    fake_gemini(monkeypatch, error=RuntimeError("429"))
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft())

    assert cloudflare == []
    assert ok is True
    assert note.startswith("Pexels 무료 사진")


def test_all_sources_bad_returns_first_photo_flagged(cf_env, monkeypatch):
    fake_gemini(monkeypatch, error=RuntimeError("429"))
    fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MISS)  # 모두 불일치

    data, note, ok = images.get_checked_image(make_draft())

    assert data == PNG          # 끝내 안 맞아도 첫 사진은 돌려준다
    assert ok is False
    assert "검수 불일치" in note


def test_prefer_free_tries_pexels_first(cf_env, monkeypatch):
    gemini = fake_gemini(monkeypatch)
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft(), prefer_free=True)

    assert data.startswith(b"PEXELS:")
    assert note.startswith("Pexels 무료 사진")
    assert ok is True
    assert gemini == [] and cloudflare == []


def test_verify_skipped_when_check_fails(cf_env, monkeypatch):
    """검수(Claude) 자체가 안 되면 첫 사진을 그대로 쓰고 ok=None."""
    fake_gemini(monkeypatch, error=RuntimeError("429"))
    fake_cloudflare(monkeypatch)

    def broken_check_photo(*a, **k):
        raise RuntimeError("ANTHROPIC_API_KEY 없음")

    module = types.ModuleType("writer")
    module.check_photo = broken_check_photo
    monkeypatch.setitem(sys.modules, "writer", module)

    data, note, ok = images.get_checked_image(make_draft())
    assert (data, ok) == (PNG, None)
    assert note == "Cloudflare FLUX.1 schnell 생성"


# ---------- 워크플로에 키가 넘어가는지 ----------

def test_workflows_pass_cloudflare_secrets():
    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for name in ("draft.yml", "poll.yml"):
        text = (root / name).read_text(encoding="utf-8")
        assert "CF_ACCOUNT_ID: ${{ secrets.CF_ACCOUNT_ID }}" in text
        assert "CF_API_TOKEN: ${{ secrets.CF_API_TOKEN }}" in text


def test_scene_photo_checks_and_retries(monkeypatch):
    import images
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("CF_ACCOUNT_ID", "a")
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setattr(images, "_gemini_down", False)
    def gem(*a, **k):
        raise RuntimeError("402")
    monkeypatch.setattr(images, "gemini_image", gem)
    shots = iter([b"wrong", b"right"])
    monkeypatch.setattr(images, "cloudflare_image", lambda p, must_show="", style=None: next(shots))
    monkeypatch.setattr(images, "_verify", lambda data, *a: {"match": data == b"right", "seen": "컵", "fix": "봉투로"})
    data, note = images.scene_photo("a bag", "봉투", "bag", "자막")
    assert data == b"right" and "Cloudflare" in note
    assert not images._gemini_down  # Cloudflare가 먼저라 제미나이는 부르지도 않음


def test_scene_photo_cloudflare_fails_then_gemini(monkeypatch):
    import images
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("CF_ACCOUNT_ID", "a")
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setattr(images, "_gemini_down", False)
    def cf(*a, **k):
        raise RuntimeError("cf down")
    monkeypatch.setattr(images, "cloudflare_image", cf)
    monkeypatch.setattr(images, "gemini_image", lambda p, must_show="", style=None: b"gem")
    monkeypatch.setattr(images, "_verify", lambda data, *a: {"match": True, "seen": "", "fix": ""})
    data, note = images.scene_photo("a bag", "봉투", "bag", "자막")
    assert data == b"gem" and "제미나이" in note


def test_cloudflare_used_before_gemini(cf_env, monkeypatch):
    gemini = fake_gemini(monkeypatch)
    cloudflare = fake_cloudflare(monkeypatch)
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft())

    assert ok is True and note.startswith("Cloudflare")
    assert len(cloudflare) == 1
    assert gemini == []  # Cloudflare가 맞으면 제미나이는 안 부름


def test_cloudflare_failure_falls_back_to_gemini(cf_env, monkeypatch):
    gemini = fake_gemini(monkeypatch)
    fake_cloudflare(monkeypatch, payload={"success": False, "errors": [{"message": "boom"}]})
    fake_pexels(monkeypatch)
    fake_writer(monkeypatch, MATCH)

    data, note, ok = images.get_checked_image(make_draft())
    assert ok is True and note.startswith("제미나이 생성")
    assert len(gemini) == 1
