"""사진 준비: Cloudflare Workers AI(FLUX.1 schnell) → Gemini 생성 → Pexels 무료 사진.
(12-04 gil 결정: Cloudflare 먼저, 실패하면 제미나이)

get_checked_image는 사진마다 Claude가 '글의 물건과 맞는지' 검수하고,
안 맞으면 더 구체적인 프롬프트로 다시 만들거나 다른 무료 사진을 찾는다.
Gemini가 한도(429)·키 없음으로 막히면 Cloudflare Workers AI의 무료 이미지 생성을
먼저 거쳐 보고, 그것도 안 되면 Pexels 무료 사진으로 넘어간다.
CF_ACCOUNT_ID·CF_API_TOKEN이 비어 있으면 Cloudflare는 조용히 건너뛴다.
"""

import base64
import os

import requests

GEMINI_IMAGE_MODEL = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
# Cloudflare Workers AI: 무료 사용량이 넉넉한 FLUX.1 schnell
CF_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"
CF_STEPS = 8           # FLUX.1 schnell 최대 스텝(8): 객체 형태·일치율·선명도 향상
CF_PROMPT_MAX = 2048   # 모델이 받는 프롬프트 최대 길이 (넘으면 잘라서 보냄)
TIMEOUT = 90


# 사진처럼 보이게 하는 고정 규칙 (Gemini·Cloudflare 공통)
STYLE = (
    "A candid, unedited smartphone snapshot taken by an ordinary Korean person at home "
    "(shot on a Galaxy/iPhone main camera). Must look like a real photo, NOT AI art, NOT a render, "
    "NOT an illustration, NOT a stock or studio product photo. "
    "Natural everyday indoor light or window light. Careless one-handed framing: "
    "the camera is visibly tilted about 5-15 degrees, the subject is off-center and partly cropped at an edge, "
    "shot from a casual high angle as if looking down while standing, mild phone-camera noise and true-to-life colors, "
    "a clean ordinary Korean apartment, realistic textures and small imperfections. "
    "No dramatic lighting, no bokeh-heavy look, no oversaturation, no perfect symmetry. "
    "Square 1:1, no text, no logos, no watermarks, no human faces. "
)


# 12-04 gil: AI 사진의 한글이 깨져 나옴 → 글자를 아예 안 그리게 하고, 그래도 보이면 흐리게(blur_text)
NO_TEXT = (
    "ABSOLUTELY NO TEXT anywhere in the image: no letters, no Korean or English characters, no numbers, "
    "no labels, no stickers or tags with writing, no brand names, no printed packaging text, no signs, "
    "no screens or displays showing text. Every box, bottle, label and product surface must be plain and blank. "
)


# FLUX.1 schnell 전용 간결 스타일 (앞부분에 물건이 먼저 오고, 사람·상자·크롭 오작동 단어를 뺀다)
CF_STYLE = (
    "Shot on a smartphone in an ordinary clean Korean apartment, natural everyday indoor light, "
    "authentic real-life texture, slightly casual angle, subject centered and fully visible, "
    "plain blank surfaces, NO TEXT, no watermark, no people."
)


def _must_clause(must_show):
    if not must_show:
        return ""
    return (f"THE MAIN OBJECT, clearly visible and easy to recognize, MUST be exactly: {must_show}. "
            "Do NOT replace it with a similar-looking but different object. ")


def _photo_prompt(prompt, must_show="", style=None):
    """Gemini가 쓰는 지시문 — AI 티가 나지 않는 생활 사진으로 만든다."""
    return (style or STYLE) + NO_TEXT + _must_clause(must_show) + "Subject: " + prompt


def _cf_prompt(prompt, must_show="", style=None):
    """FLUX.1 schnell 전용 — 앞쪽 토큰에 핵심 물건(must_show + Subject)을 먼저 두고 스타일은 뒤에 붙인다."""
    head = (f"Realistic smartphone photo clearly showing {must_show} in the center. "
            if must_show else "Realistic smartphone photo. ")
    tail = " " + (style or CF_STYLE)
    budget = CF_PROMPT_MAX - len(head) - len("Subject: ") - len(tail)
    subj = prompt if len(prompt) <= budget else prompt[:max(0, budget)]
    return f"{head}Subject: {subj}{tail}"[:CF_PROMPT_MAX]


def gemini_image(prompt, must_show="", style=None):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY 없음")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_IMAGE_MODEL}:generateContent"
    body = {
        "contents": [{"parts": [{"text": _photo_prompt(prompt, must_show, style)}]}],
    }
    resp = requests.post(url, params={"key": key}, json=body, timeout=TIMEOUT)
    resp.raise_for_status()
    for cand in resp.json().get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            data = part.get("inlineData") or part.get("inline_data")
            if data and data.get("data"):
                return base64.b64decode(data["data"])
    raise RuntimeError("Gemini 응답에 이미지가 없음")


def cloudflare_ready():
    """Cloudflare Workers AI를 쓸 설정(계정 ID·토큰)이 있는지."""
    return bool(os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN"))


def cloudflare_image(prompt, must_show="", style=None):
    """Cloudflare Workers AI FLUX.1 schnell로 사진을 만든다 (PNG/JPEG 바이트).

    요청: POST /accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell
          Authorization: Bearer {CF_API_TOKEN}
          {"prompt": ..., "steps": 4}   ← 이 모델이 받는 건 prompt·steps 둘뿐(seed는 400)
    응답: {"result": {"image": "<base64>"}, "success": true, ...}
    """
    account, token = os.environ.get("CF_ACCOUNT_ID"), os.environ.get("CF_API_TOKEN")
    if not account or not token:
        raise RuntimeError("CF_ACCOUNT_ID/CF_API_TOKEN 없음")
    url = f"https://api.cloudflare.com/client/v4/accounts/{account.strip()}/ai/run/{CF_IMAGE_MODEL}"
    body = {"prompt": _cf_prompt(prompt, must_show, style), "steps": CF_STEPS}
    resp = requests.post(url, headers={"Authorization": f"Bearer {token.strip()}"}, json=body, timeout=TIMEOUT)
    if resp.status_code >= 400:  # 401 등: Cloudflare가 알려 준 이유(코드·문구)까지 남긴다
        try:
            errs = [(e.get("code"), e.get("message")) for e in resp.json().get("errors", [])]
        except ValueError:
            errs = resp.text[:200]
        raise RuntimeError(f"Cloudflare HTTP {resp.status_code}: {errs}")
    payload = resp.json()
    if payload.get("success") is False:
        raise RuntimeError(f"Cloudflare 실패: {payload.get('errors')}")
    data = (payload.get("result") or {}).get("image")
    if not data:
        raise RuntimeError("Cloudflare 응답에 이미지가 없음")
    return base64.b64decode(data)


def pexels_photos(query, count=5):
    """검색 결과 여러 장의 (사진 주소, 작가) 목록."""
    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        raise RuntimeError("PEXELS_API_KEY 없음")
    resp = requests.get(
        "https://api.pexels.com/v1/search",
        params={"query": query, "per_page": count, "orientation": "square"},
        headers={"Authorization": key},
        timeout=30,
    )
    resp.raise_for_status()
    return [(p["src"]["large"], p.get("photographer", "")) for p in resp.json().get("photos", [])]


def download(url):
    img = requests.get(url, timeout=30)
    img.raise_for_status()
    return img.content


def pexels_photo(query):
    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        raise RuntimeError("PEXELS_API_KEY 없음")
    resp = requests.get(
        "https://api.pexels.com/v1/search",
        params={"query": query, "per_page": 1, "orientation": "square"},
        headers={"Authorization": key},
        timeout=30,
    )
    resp.raise_for_status()
    photos = resp.json().get("photos", [])
    if not photos:
        raise RuntimeError(f"Pexels 검색 결과 없음: {query}")
    photo = photos[0]
    img = requests.get(photo["src"]["large"], timeout=30)
    img.raise_for_status()
    return img.content, photo.get("photographer", "")


def get_image(image_prompt, photo_query):
    if cloudflare_ready():
        try:
            return cloudflare_image(image_prompt), "Cloudflare FLUX.1 schnell 생성"
        except Exception as e:
            print(f"[images] Cloudflare 실패, 제미나이로: {e}")
    try:
        return gemini_image(image_prompt), "제미나이 생성"
    except Exception as e:
        print(f"[images] Gemini 실패, 무료 사진으로 대체: {e}")
    try:
        data, author = pexels_photo(photo_query)
        return data, f"Pexels 무료 사진 (작가: {author})"
    except Exception as e:
        print(f"[images] Pexels 실패: {e}")
        return None, "사진 준비 실패"


# ---------- 글과 사진이 맞는지 검수 ----------

# 2026-12-08 gil: "API를 적게 쓰는 방식으로" — 사진 한 장에 검수를 정해진 횟수까지만 (예전엔 2+3+5=10번까지)
# 맞는 사진이 나오면 그 자리에서 바로 끝난다(조기 종료). 여기 숫자는 '안 맞았을 때 다시 해 보는 횟수'만 줄인 것.
# 12-14 gil: "사진불일치로 안 올라갔을 경우 재시도하거나 제미나이로" — Cloudflare도 한 번 더 그려 본다.
#   (실패 사유를 프롬프트에 넣어 다시 그리고, 그래도 안 맞으면 다음 소스로)
GEMINI_TRIES = 2   # 제미나이: 처음 + 고쳐서 다시 1번
CF_TRIES = 2       # Cloudflare: 처음 + 실패 사유 반영해 다시 1번
PEXELS_CHECKS = 2  # 무료 사진: 최대 2장까지 검수
MAX_PHOTO_CHECKS = 6  # 사진 한 장에 쓸 Claude 검수 총 횟수 상한 (Cloudflare 2 + 제미나이 2 + Pexels 2)


def _verify(data, subject, subject_en, text):
    """검수 결과 dict. 검수 자체가 안 되면(키 없음·오류) None."""
    if not subject:
        return None
    try:
        import writer  # Claude 호출은 writer에 모여 있음
        v = writer.check_photo(data, subject, subject_en, text)
        print(f"[images] 검수: {'일치' if v['match'] else '불일치'} — 사진 속 '{v['seen']}' ({v['reason']})")
        return v
    except Exception as e:
        print(f"[images] 사진 검수 실패, 검수 없이 진행: {e}")
        return None


def blur_text(data, boxes):
    """검수가 찾은 글자 자리를 흐리게 (상자를 조금 넓혀서). 실패하면 원본 그대로."""
    if not boxes:
        return data
    try:
        import io
        from PIL import Image, ImageFilter
        img = Image.open(io.BytesIO(data))
        fmt = "JPEG" if img.format == "JPEG" else "PNG"
        img = img.convert("RGB")
        w, h = img.size
        for b in boxes:
            x0, x1 = sorted((float(b["x0"]), float(b["x1"])))
            y0, y1 = sorted((float(b["y0"]), float(b["y1"])))
            pad_x, pad_y = (x1 - x0) * 0.08 + 0.005, (y1 - y0) * 0.08 + 0.005
            box = (max(0, int((x0 - pad_x) * w)), max(0, int((y0 - pad_y) * h)),
                   min(w, int((x1 + pad_x) * w)), min(h, int((y1 + pad_y) * h)))
            if box[2] - box[0] < 2 or box[3] - box[1] < 2:
                continue
            region = img.crop(box)
            # 12-05·12-07 gil: 진하게 뭉개지 말고 '글자만 안 읽힐 정도'로 흐리게 (//4 → //12 → //18)
            radius = max(3, min(region.size) // 18)
            img.paste(region.filter(ImageFilter.GaussianBlur(radius)), box)
        out = io.BytesIO()
        img.save(out, fmt, quality=92) if fmt == "JPEG" else img.save(out, fmt)
        print(f"[images] 사진 속 글자 {len(boxes)}곳 흐리게 처리")
        return out.getvalue()
    except Exception as e:
        print(f"[images] 글자 흐리게 실패, 원본 사용: {e}")
        return data


def _ai_clean(data, note, v):
    """AI가 만든 사진(Cloudflare·제미나이)이면 글자 자리를 흐리게. 진짜 사진(Pexels·쿠팡)은 그대로."""
    if v and not note.startswith("Pexels"):
        return blur_text(data, v.get("text_boxes") or [])
    return data


def _has_ai_text(note, v):
    """AI가 만든 사진인데 검수가 글자를 찾았나 (진짜 사진·검수 없음은 해당 없음)."""
    return bool(v and v.get("text_boxes") and not note.startswith("Pexels"))


# 12-05 gil: 글자가 보이면 먼저 '글자 없이' 다시 만들고, 끝까지 남을 때만 살짝 흐리게
TEXT_RETRY = {"seen": "visible letters or writing on objects",
              "fix": "Make every label, box, bottle and surface completely plain and blank, with no writing at all."}


def _retry_prompt(d, v, must):
    """검수에서 틀린 사진을 받았을 때: 무엇이 잘못 나왔는지 앞쪽에 넣어 더 구체적으로 다시."""
    return (f"IMPORTANT: {v['fix']} The photo must clearly show {must}, NOT {v['seen']}. "
            f"{d['image_prompt']}")


def _try_gemini(d, tries):
    prompt, must = d["image_prompt"], d.get("subject_en") or d.get("subject", "")
    for i in range(tries):
        try:
            data = gemini_image(prompt, must_show=must)
        except Exception as e:
            print(f"[images] Gemini 실패: {e}")
            return
        v = yield data, "제미나이 생성"  # 검수 결과를 돌려받음
        if not v:
            return
        # 안 맞으면 무엇이 잘못 나왔는지 알려 주고 더 구체적으로 다시
        prompt = _retry_prompt(d, v, must)


def _try_cloudflare(d, tries):
    """첫 순서: Cloudflare Workers AI. 설정이 없으면 소리 없이 건너뛰고 제미나이로."""
    if not cloudflare_ready():
        return
    prompt, must = d["image_prompt"], d.get("subject_en") or d.get("subject", "")
    for i in range(tries):
        try:
            data = cloudflare_image(prompt, must_show=must)
        except Exception as e:
            print(f"[images] Cloudflare 실패: {e}")
            return
        v = yield data, "Cloudflare FLUX.1 schnell 생성"
        if not v:
            return
        prompt = _retry_prompt(d, v, must)


def _try_pexels(d, limit):
    queries = list(dict.fromkeys(q for q in (d.get("photo_query"), d.get("subject_en")) if q))
    seen, checked = set(), 0
    for q in queries:
        try:
            found = pexels_photos(q)
        except Exception as e:
            print(f"[images] Pexels 실패 ({q}): {e}")
            continue
        for url, author in found:
            if url in seen or checked >= limit:
                continue
            seen.add(url)
            checked += 1
            try:
                yield download(url), f"Pexels 무료 사진 (작가: {author})"
            except Exception as e:
                print(f"[images] Pexels 사진 받기 실패: {e}")


def get_checked_image(d, prefer_free=False):
    """(사진, 설명, 검수결과). 검수결과: True 일치 / False 끝내 불일치 / None 검수 못 함.

    d는 초안 dict (subject, subject_en, text, image_prompt, photo_query 사용).
    순서: Cloudflare Workers AI → Gemini → Pexels (12-04 gil 결정).
    prefer_free면 Pexels → Cloudflare → Gemini.
    """
    subject, subject_en, text = d.get("subject", ""), d.get("subject_en", ""), d.get("text", "")
    if prefer_free:
        sources = [_try_pexels(d, PEXELS_CHECKS), _try_cloudflare(d, CF_TRIES), _try_gemini(d, GEMINI_TRIES)]
    else:
        sources = [_try_cloudflare(d, CF_TRIES), _try_gemini(d, GEMINI_TRIES), _try_pexels(d, PEXELS_CHECKS)]
    first = None  # 끝내 맞는 사진이 없을 때 쓸 첫 사진
    texty = None  # 물건은 맞지만 글자가 남은 AI 사진 (다시 만들어도 글자가 남으면 이걸 살짝 흐려서 씀)
    checks = 0    # 지금까지 쓴 검수 횟수 (MAX_PHOTO_CHECKS에서 멈춤)
    for source in sources:
        if checks >= MAX_PHOTO_CHECKS:  # 검수 예산을 다 썼으면 다음 소스로 넘어가지 않음
            break
        try:
            data, note = next(source)
        except StopIteration:
            continue
        while True:
            if checks >= MAX_PHOTO_CHECKS:  # 예산이 끝났으면 이미 본 사진 중 첫 장으로 마무리
                break
            checks += 1
            v = _verify(data, subject, subject_en, text)
            if v is None:
                return data, note, None
            if v["match"]:
                if _has_ai_text(note, v):  # 물건은 맞지만 글자가 보임 → 글자 없이 다시
                    if texty is None:
                        texty = (_ai_clean(data, note, v), f"{note} · ✅ 글과 일치 확인 (글자 살짝 흐림)", True)
                    if checks >= MAX_PHOTO_CHECKS:
                        return texty  # 다시 만들 사진을 검수할 예산이 없으면 지금 것을 살짝 흐려서 씀
                    try:
                        data, note = source.send(TEXT_RETRY)
                    except StopIteration:
                        return texty
                    continue
                return _ai_clean(data, note, v), f"{note} · ✅ 글과 일치 확인", True
            if first is None:
                first = (_ai_clean(data, note, v), f"{note} · ⚠️ 검수 불일치: 사진에 '{v['seen']}'이(가) 보여요", False)
            try:
                data, note = source.send(v)
            except StopIteration:
                break
    if texty:
        return texty
    if first:
        return first
    return None, "사진 준비 실패", None


# ---------- 상품 영상 장면 사진 ----------

# 영상 카드에 들어갈 사진: 진짜 생활 사진이지만 대충 찍은 티는 덜 나게 (영상이 고급스러워 보이도록)
SCENE_STYLE = (
    "A realistic, natural photo taken with a smartphone in an ordinary Korean apartment. "
    "Must look like a real photo, NOT AI art, NOT a render, NOT an illustration, NOT an advertisement. "
    "Soft natural window light, true-to-life colors, clean simple composition with the main subject "
    "in the center and fully visible, a little real-life background. "
    "Square 1:1, no text, no logos, no watermarks, no human faces. "
)
SCENE_TRIES = 2       # 장면 사진 하나당 (처음 + 고쳐서 다시 1번) — 12-08 gil: 검수 호출을 줄임 (예전 3회)
_gemini_down = False  # 제미나이가 결제(402)·한도로 막히면 이번 실행에선 다시 안 부름


def scene_photo(prompt, subject, subject_en="", caption=""):
    """상품 영상 한 장면에 쓸 생활 사진을 만들어 검수까지. (사진 바이트, 설명) 또는 (None, 이유).

    Cloudflare → 제미나이 순서, 매번 Claude(낮은 모델)가 '그 장면의 물건이 맞는지' 확인한다.
    맞는 사진이 없으면 None (그 장면은 상품 사진으로 대신)."""
    global _gemini_down
    must = subject_en or subject
    makers = []
    if cloudflare_ready():
        makers.append(("Cloudflare", cloudflare_image))
    if os.environ.get("GEMINI_API_KEY") and not _gemini_down:
        makers.append(("제미나이", gemini_image))
    reason = "AI 사진 설정 없음"
    texty = None
    for name, make in makers:
        p = prompt
        for _ in range(SCENE_TRIES):
            try:
                data = make(p, must_show=must, style=SCENE_STYLE)
            except Exception as e:
                print(f"[images] 장면 사진 {name} 실패: {e}")
                reason = f"{name} 실패"
                if name == "제미나이":
                    _gemini_down = True
                break
            v = _verify(data, subject, subject_en, caption)
            if v and v["match"] and _has_ai_text(name, v):  # 글자가 보이면 글자 없이 다시
                if texty is None:
                    texty = (_ai_clean(data, name, v), f"{name} 생성 · ✅ 장면과 일치 (글자 살짝 흐림)")
                p = f"{prompt} IMPORTANT: {TEXT_RETRY['fix']} Show {must} clearly."
                continue
            if v is None or v["match"]:
                return _ai_clean(data, name, v), f"{name} 생성" + (" · ✅ 장면과 일치" if v else "")
            reason = f"{name} 사진 불일치 ({v['seen'][:30]})"
            p = f"{prompt} IMPORTANT: a previous attempt wrongly showed {v['seen']}. {v['fix']} Show {must} clearly."
        if texty:
            return texty
    if texty:
        return texty
    return None, reason
