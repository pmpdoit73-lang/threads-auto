"""PC(구글 AI Plus 제미나이 앱)에서 만든 그림으로 사진 글의 사진을 바꾼다.

12-31 gil 결정: 플러스 요금제는 유지하고, gil의 PC에서 제미나이 앱으로 그림을 만든다.
- 사진 글(영상·gil이 보낸 사진·인기상품 글 제외)만 바꾼다.
- PC가 꺼져 있거나 한도가 끝나 그림이 안 오면 원래 사진(Cloudflare 등)으로 그대로 게시한다.

흐름
1) poll.py가 돌 때마다 write_queue()가 state/pc_image_queue.json에 '그림이 필요한 초안' 목록을 쓴다.
2) PC 프로그램(tools/pc_gemini.py)이 그 목록을 읽어 제미나이 앱에서 그림을 만들고
   pc_images/<초안id>.jpg 로 저장소에 올린다.
3) 다음 poll.py 실행에서 apply_ready()가 그 그림을 검수(글의 물건과 맞는지)한 뒤
   drafts/<초안id>.png 자리에 넣는다. 안 맞으면 원래 사진을 그대로 둔다.
"""

import io
import json
from datetime import datetime, timedelta
from pathlib import Path

import draft
import images

ROOT = Path(__file__).resolve().parent.parent
QUEUE_FILE = ROOT / "state" / "pc_image_queue.json"
PC_DIR = ROOT / "pc_images"

ON = True                       # 기능 전체 끄기: False
MIN_LEAD = timedelta(minutes=15)  # 게시까지 이보다 적게 남은 글은 PC에 안 맡김
MAX_SIDE = 1600                 # 게시용으로 줄일 긴 변(px). 제미나이 원본은 2000px 넘는 PNG(약 7MB)

APP_PREFIX = "이미지 생성: "
APP_SHAPE = "Vertical 4:5 portrait photo (not square). "


def wanted(d, now=None):
    """PC 그림으로 바꿀 초안인가: 아직 안 올라간 보통 사진 글."""
    now = now or datetime.now(draft.KST)
    if d.get("status") not in ("pending", "approved"):
        return False
    if d.get("pc_image") or not d.get("image_prompt") or not d.get("publish_at"):
        return False
    if d.get("media") or d.get("album") or d.get("best_of"):  # 영상·gil이 보낸 사진·인기상품 글은 그대로
        return False
    return draft.publish_time(d) - now > MIN_LEAD


def app_prompt(d):
    """제미나이 앱에 그대로 붙여 넣을 지시문 (API 때와 같은 실사 규칙, 모양만 세로 4:5)."""
    must = d.get("subject_en") or d.get("subject", "")
    style = images.STYLE.replace("Square 1:1, ", "")
    return APP_PREFIX + APP_SHAPE + images._photo_prompt(d["image_prompt"], must, style=style)


def write_queue(now=None):
    now = now or datetime.now(draft.KST)
    items = [{"id": d["id"], "publish_at": d["publish_at"], "subject": d.get("subject", ""),
              "prompt": app_prompt(d)}
             for d in draft.open_drafts() if wanted(d, now)]
    items.sort(key=lambda x: x["publish_at"])
    data = {"updated_at": now.isoformat(timespec="seconds"), "items": items}
    old = QUEUE_FILE.read_text(encoding="utf-8") if QUEUE_FILE.exists() else ""
    # 목록이 그대로면 파일을 안 바꿔서 쓸데없는 커밋을 줄인다
    if old and json.loads(old).get("items") == items:
        return items
    QUEUE_FILE.parent.mkdir(exist_ok=True)
    QUEUE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return items


def _shrink(data):
    """게시용 JPEG(긴 변 MAX_SIDE)로. 실패하면 원본."""
    try:
        from PIL import Image, ImageOps
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=90)
        return out.getvalue()
    except Exception as e:
        print(f"[pc_images] 줄이기 실패, 원본 사용: {e}")
        return data


def _found(draft_id):
    for ext in ("jpg", "jpeg", "png", "webp"):
        p = PC_DIR / f"{draft_id}.{ext}"
        if p.exists():
            return p
    return None


def apply_ready(notify=True):
    """PC가 올린 그림을 초안에 넣는다. 바꾼 초안 id 목록."""
    changed = []
    for d in draft.open_drafts():
        p = _found(d["id"])
        if not p:
            continue
        if d.get("pc_image"):
            p.unlink()
            continue
        was_bad = draft.photo_mismatch(d)
        data = _shrink(p.read_bytes())
        v = images._verify(data, d.get("subject"), d.get("subject_en"), d.get("text", ""))
        if v is not None and not v.get("match"):
            d["pc_image"] = "mismatch"
            print(f"[pc_images] {d['id']} PC 그림이 글과 안 맞아 원래 사진 유지 ({v.get('seen')})")
        else:
            if images._has_ai_text("제미나이 앱", v):
                data = images.blur_text(data, v.get("text_boxes") or [])
            draft.path(d["id"], "png").write_bytes(data)
            d["has_photo"] = True
            d["photo_ok"] = True if v else None
            d["image_note"] = "제미나이 앱(PC) 생성"
            d["pc_image"] = "done"
            if was_bad:  # 예전 사진이 안 맞아 사진 없이 잡혀 있었으면 사진 넣는 형태로 되돌림
                d["format"] = draft.default_format(d)
            changed.append(d["id"])
            if notify:
                _notify(d, data)
        draft.save(d)
        p.unlink()
    return changed


def _notify(d, data):
    try:
        import telegram
        telegram.send_draft(f"🖼 {d['id']} 사진을 제미나이 앱(PC) 그림으로 바꿨어요.", photo=data, silent=True)
    except Exception as e:
        print(f"[pc_images] 알림 실패: {e}")
