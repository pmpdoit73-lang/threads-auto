"""초안 한 건의 생성·저장·텔레그램 표시를 담당한다.

초안은 drafts/<id>.json 과 drafts/<id>.png 로 저장소에 기록된다.
status: pending(선택 대기) → approved(승인) → published(게시 완료)
        또는 skipped(건너뜀) / failed(게시 실패)
"""

import contextlib
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import benchmarks as bench_store
import coupang
import images
import media
import telegram
import threads_api
import trends
import voice
import writer

KST = timezone(timedelta(hours=9))
DRAFT_DIR = Path(__file__).resolve().parent.parent / "drafts"

FORMATS = {
    "both": "📷+🛒 사진+쿠팡",
    "photo": "📷 사진만",
    "coupang": "🛒 쿠팡만",
    "text": "📝 글만",
}
FORMATS_TOSS = {  # 첫 댓글이 토스쇼핑 쉐어링크인 글의 버튼 이름 (값은 그대로 씀)
    "both": "📷+🛍 사진+토스",
    "photo": "📷 사진만",
    "coupang": "🛍 토스만",
    "text": "📝 글만",
}
STATUS_LABEL = {
    "pending": "⏳ 선택 대기 중",
    "approved": "✅ 승인됨 (예약 시간에 게시)",
    "published": "🎉 게시 완료",
    "skipped": "⏭ 건너뜀",
    "failed": "⚠️ 게시 실패",
}

COUPANG_NOTICE = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."
# 토스쇼핑 쉐어링크가 '링크 복사'에 넣어 주는 공식 대가성 문구 그대로 (2026-12-18 확인)
TOSS_NOTICE = "✱ 이 포스팅은 토스쇼핑 쉐어링크 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."
TOSS_POOL_FILE = Path(__file__).resolve().parent.parent / "state" / "toss_links.json"


# ---------- 저장 ----------

def path(draft_id, ext="json"):
    return DRAFT_DIR / f"{draft_id}.{ext}"


def load(draft_id):
    p = path(draft_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save(d):
    DRAFT_DIR.mkdir(exist_ok=True)
    path(d["id"]).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def photo_bytes(d):
    p = path(d["id"], "png")
    return p.read_bytes() if d.get("has_photo") and p.exists() else None


def open_drafts():
    """아직 게시·건너뛰기 전인 초안들."""
    result = []
    for p in sorted(DRAFT_DIR.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("status") in ("pending", "approved"):
            result.append(d)
    return result


def recent_issues(n=10):
    files = sorted(DRAFT_DIR.glob("*.json"))[-n:]
    result = []
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        result.append(f"[{d.get('category', '')}] {d.get('subject', '')} | {d.get('issue', '')}")
    return result


def used_topics(days=30, exclude_id=None):
    """최근 N일 동안 올렸거나 올릴 글의 (날짜, 물건, 주제). 실패·건너뛴 글은 사람들이 못 봤으니 뺌."""
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y%m%d")
    result = []
    for f in sorted(DRAFT_DIR.glob("*.json")):
        if f.stem[:8] < since or f.stem == exclude_id:
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("status") in ("published", "pending", "approved") and d.get("subject"):
            result.append((d.get("publish_at", "")[:10], d["subject"], d.get("issue", "")))
    return result


# ---------- 시간 ----------

# 하루 게시 시간 (한국 시간). gil 결정 12-04: 기존 글 하루 2번 + 새 버전(쿠팡 인기상품 생활정보 영상) 4번
SLOTS = [(11, 0), (21, 0)]                         # 기존 글 (사진+글)
BEST_SLOTS = [(8, 0), (13, 0), (16, 0), (19, 0)]  # 새 버전 영상 글 (초안 실행 08/14/18/22시가 채움)
DRAFT_AHEAD = timedelta(hours=10)     # 게시 몇 시간 전부터 초안을 만들지 (08시 영상 글은 전날 22시 실행이 만듦)


def upcoming_slots(now, days=2, slots=None):
    """지금 이후 게시 시간들을 가까운 순서로."""
    base = now.replace(second=0, microsecond=0)
    result = []
    for day in range(days):
        for hour, minute in (SLOTS if slots is None else slots):
            t = base.replace(hour=hour, minute=minute) + timedelta(days=day)
            if t > now:
                result.append(t)
    return result


def next_slot(now):
    """지금 이후 가장 가까운 게시 시간."""
    return upcoming_slots(now)[0]


def slot_to_fill(now, force=False):
    """초안이 아직 없는 가장 가까운 게시 시간. 너무 먼 시간이면 None.

    초안 만들기는 하루 여러 번 돌고, 돌 때마다 비어 있는 회차만 채운다
    (이미 있으면 아무것도 안 함). 한 번 빠져도 다음 실행이 메운다.
    force=True(수동 실행)이면 시간 제한 없이 만든다.
    """
    taken = set()
    for p in DRAFT_DIR.glob("*.json"):
        at = json.loads(p.read_text(encoding="utf-8")).get("publish_at")
        if at:
            taken.add(datetime.fromisoformat(at))
    for slot in upcoming_slots(now):
        if slot in taken:
            continue
        if force or slot - now <= DRAFT_AHEAD:
            return slot
        return None
    return next_slot(now) if force else None


def best_slots_to_fill(now, force=False):
    """새 버전(인기상품 영상 글) 게시 시간 중 아직 초안이 없고 DRAFT_AHEAD 안에 드는 것 모두."""
    taken = set()
    for p in DRAFT_DIR.glob("*.json"):
        at = json.loads(p.read_text(encoding="utf-8")).get("publish_at")
        if at:
            taken.add(datetime.fromisoformat(at))
    slots = [t for t in upcoming_slots(now, slots=BEST_SLOTS) if t not in taken and t - now <= DRAFT_AHEAD]
    return slots


def publish_time(d):
    return datetime.fromisoformat(d["publish_at"])


# ---------- 내용 만들기 ----------

VIRAL_HOURS = {11}  # 하루 1건만 '조회수 공식'(모두 쓰는 가전+의견 갈리는 질문)으로 씀

def _fill_content(d, avoid=(), focus=None):
    collected = trends.collect()
    print(f"[draft] 이슈 수집: { {k: len(v) for k, v in collected.items()} }")
    try:
        benchmarks = threads_api.my_posts_with_views()
        print(f"[draft] 벤치마킹용 내 글 {len(benchmarks)}개 (최고 조회 {benchmarks[0]['views'] if benchmarks else 0})")
    except Exception as e:
        print(f"[draft] 조회수 가져오기 실패, 벤치마킹 없이 씀: {e}")
        benchmarks = None
    external = bench_store.load()
    print(f"[draft] gil이 보낸 벤치마킹 글 {len(external)}개")
    used = used_topics(exclude_id=d.get("id"))
    viral = bool(d.get("publish_at")) and publish_time(d).hour in VIRAL_HOURS
    d["viral"] = viral
    post = writer.write_post(collected, list(recent_issues()) + list(avoid), benchmarks, external, used, viral, focus)
    print(f"[draft] 글 작성: {post['text']}")
    d.update(post)
    try:
        d["products"] = coupang.search_products(post["product_keyword"])
    except Exception as e:
        print(f"[draft] 쿠팡 검색 실패: {e}")
        d["products"] = []
    _fill_photo(d)


def _fill_photo(d, prefer_free=False):
    """사진을 만들고 글의 물건과 맞는지 검수한다 (images.get_checked_image)."""
    data, note, ok = images.get_checked_image(d, prefer_free=prefer_free)
    d["image_note"] = note
    d["has_photo"] = bool(data)
    d["photo_ok"] = ok  # True 일치 / False 끝내 불일치 / None 검수 못 함
    if data:
        path(d["id"], "png").write_bytes(data)


def photo_mismatch(d):
    return d.get("photo_ok") is False and not d.get("media") and not d.get("album")


NO_COUPANG_HOURS = {21}  # 기존 21시 글은 쿠팡 링크 없이 (영상 글 4번이 모두 쿠팡이라 링크가 몰리지 않게)


def _no_coupang(d):
    return bool(d.get("publish_at")) and datetime.fromisoformat(d["publish_at"]).hour in NO_COUPANG_HOURS


def default_format(d):
    if photo_mismatch(d):  # 검수에서 끝내 안 맞은 사진은 기본으로 안 올림
        return "coupang" if d.get("products") and not _no_coupang(d) else "text"
    if d.get("media"):  # 영상·인용 글은 사진 없이, 쿠팡 후보가 있으면 쿠팡 첫 댓글
        return "coupang" if d.get("products") else "text"
    if _no_coupang(d):
        return "photo" if d.get("has_photo") else "text"
    if d.get("has_photo") and d.get("products"):
        return "both"
    if d.get("has_photo"):
        return "photo"
    if d.get("products"):
        return "coupang"
    return "text"


def create(slot):
    now = datetime.now(KST)
    d = {
        "id": now.strftime("%Y%m%d-%H%M"),
        "created_at": now.isoformat(),
        "publish_at": slot.isoformat(),
        "status": "pending",
        "product": 0,
    }
    _fill_content(d)
    assign_link(d)
    d["format"] = default_format(d)
    save(d)
    return d


def rewrite(d):
    """같은 시간대에 다른 이슈로 다시 쓴다."""
    rejected = d.get("rejected_issues", []) + [d.get("issue", "")]
    d["rejected_issues"] = [x for x in rejected if x][-10:]
    others = [x for p in DRAFT_DIR.glob("*.json")
              for x in json.loads(p.read_text(encoding="utf-8")).get("rejected_issues", [])]
    _fill_content(d, avoid=list(dict.fromkeys(d["rejected_issues"] + others)))  # 다른 초안에서 거절한 이슈도 피함
    assign_link(d)  # 주제가 바뀌었으니 첫 댓글 링크도 다시 고름
    d["format"] = default_format(d)
    d["product"] = 0
    save(d)


def retext(d):
    """이슈·사진·상품은 그대로 두고 글만 새로 쓴다."""
    d.update(writer.rewrite_text(d.get("issue", ""), d.get("angle", ""), d["text"]))
    d.pop("edited_by_hand", None)
    save(d)


THREADS_LIMIT = 500  # 쓰레드 본문 최대 글자 수


def set_text(d, text):
    """gil이 텔레그램 답장으로 보낸 글로 바꾼다."""
    text = text.strip()
    if not text:
        raise ValueError("빈 글이에요")
    if len(text) > THREADS_LIMIT:
        raise ValueError(f"쓰레드는 {THREADS_LIMIT}자까지예요 (지금 {len(text)}자)")
    d["text"] = text
    d["edited_by_hand"] = True
    save(d)


# ---------- 영상·인용 붙이기 ----------

EXTRA_DELAY = timedelta(hours=1)   # 영상을 보내고 이만큼 뒤에 자동 게시
EXTRA_GAP = timedelta(hours=1)     # 예약 글·다른 초안과 이만큼은 떨어뜨림 (조회수 나눠 먹지 않게)
EXTRA_HOURS = (6, 23)              # 버튼 확인이 도는 시간 (06:00~23:40) 안에서만


def extra_time(now):
    """추가 초안을 올릴 시간: 1시간 뒤부터, 예약 글·다른 초안과 1시간 넘게 떨어진 가장 빠른 때."""
    busy = (list(upcoming_slots(now)) + list(upcoming_slots(now, slots=BEST_SLOTS))
            + [publish_time(d) for d in open_drafts()])
    t = (now + EXTRA_DELAY).replace(second=0, microsecond=0)
    t += timedelta(minutes=-t.minute % 10)  # 10분 단위로
    for _ in range(100):
        if not EXTRA_HOURS[0] <= t.hour < EXTRA_HOURS[1]:  # 밤이면 다음 날 아침으로
            t = (t + timedelta(days=1 if t.hour >= EXTRA_HOURS[1] else 0)).replace(hour=EXTRA_HOURS[0], minute=20)
            continue
        clash = [b for b in busy if abs(b - t) < EXTRA_GAP]
        if not clash:
            return t
        t = max(clash) + EXTRA_GAP
    return t


def create_extra(item):
    """gil이 보낸 영상·링크로 예약 글과 따로 추가 초안을 만든다."""
    now = datetime.now(KST)
    d = {
        "id": now.strftime("%Y%m%d-%H%M") + "v",
        "created_at": now.isoformat(),
        "publish_at": extra_time(now).isoformat(),
        "status": "pending",
        "product": 0,
        "extra": True,
    }
    attach(d, item)
    return d


REMAKE_LOG = Path(__file__).resolve().parent.parent / "state" / "remakes.json"
REMAKE_GAP_DAYS = 14  # 같은 원문은 2주 안에 다시 리메이크하지 않음


def _remake_log():
    return json.loads(REMAKE_LOG.read_text(encoding="utf-8")) if REMAKE_LOG.exists() else []


def pick_remake_sources(n=1, min_views=1000):
    """조회수 높은 내 글 중 리메이크할 원문 n개. 최근에 리메이크했거나 리메이크로 올린 글은 뺌."""
    posts = threads_api.my_posts_with_views(limit=100, pages=3)
    log = _remake_log()
    since = (datetime.now(KST) - timedelta(days=REMAKE_GAP_DAYS)).strftime("%Y-%m-%d")
    recent_src = [x["source"] for x in log if x["date"] >= since]
    remade = [x["text"] for x in log]  # 리메이크해서 올린 글이 또 리메이크되지 않게
    picks = []
    for p in posts:
        if p["views"] < min_views:
            break
        if any(writer.similarity(p["text"], t) > 0.8 for t in recent_src + remade):
            continue
        picks.append(p)
        if len(picks) >= n:
            break
    print(f"[draft] 리메이크 후보: {[(p['views'], p['text'].splitlines()[0]) for p in picks]}")
    return picks


def create_remake(original):
    """조회수 잘 나온 글을 조금 바꾼 추가 초안. 예약 글과 1시간 넘게 떨어진 시간에 올라감."""
    now = datetime.now(KST)
    d = {
        "id": now.strftime("%Y%m%d-%H%M%S") + "r",
        "created_at": now.isoformat(),
        "publish_at": extra_time(now).isoformat(),
        "status": "pending",
        "product": 0,
        "remake_of": {"text": original["text"], "views": original["views"], "date": original.get("date", "")},
    }
    post = writer.remake_post(original, used_topics())
    print(f"[draft] 리메이크 글 (원문과 비슷한 정도 {post.get('remake_similarity')}): {post['text']}")
    d.update(post)
    d["benchmark_note"] = f"🔁 리메이크 (원문 조회 {original['views']:,}) · {post.get('benchmark_note', '')}"
    try:
        d["products"] = coupang.search_products(post["product_keyword"])
    except Exception as e:
        print(f"[draft] 쿠팡 검색 실패: {e}")
        d["products"] = []
    _fill_photo(d)
    assign_link(d)
    d["format"] = default_format(d)
    save(d)
    log = _remake_log()
    log.append({"date": now.strftime("%Y-%m-%d"), "source": original["text"], "text": d["text"], "draft": d["id"]})
    REMAKE_LOG.parent.mkdir(exist_ok=True)
    REMAKE_LOG.write_text(json.dumps(log[-100:], ensure_ascii=False, indent=2), encoding="utf-8")
    return d


def pick_bench_focus(n=2, days=3):
    """벤치마킹 시험 글의 본보기: 최근 며칠 안에 보낸 캡처 중 인기 높은 순 n개 (없으면 가장 최근 것)."""
    items = bench_store.load()
    since = (datetime.now() - timedelta(days=days)).isoformat()
    fresh = [x for x in items if x.get("added_at", "") >= since and x.get("is_post", True)]
    pool = fresh or items[-n:]
    return sorted(pool, key=writer._engagement, reverse=True)[:n]


def create_bench(focus):
    """gil이 보낸 벤치마킹 글 하나를 본보기로 쓴 시험 추가 초안. 예약 글과 1시간 넘게 떨어진 시간에 자동 게시."""
    now = datetime.now(KST)
    d = {
        "id": now.strftime("%Y%m%d-%H%M%S") + "b",
        "created_at": now.isoformat(),
        "publish_at": extra_time(now).isoformat(),
        "status": "pending",
        "product": 0,
        "bench_of": {"author": focus.get("author", ""), "text": focus.get("text", "")},
    }
    _fill_content(d, focus=focus)
    d["benchmark_note"] = f"🧪 벤치마킹 시험 (@{focus.get('author', '')} 형식) · {d.get('benchmark_note', '')}"
    assign_link(d)
    d["format"] = default_format(d)
    save(d)
    return d


def attach(d, item):
    """영상·인용 링크·사진으로 이 초안의 글을 쓴다."""
    about, credit = media.split_memo(item.get("memo", ""))
    files = album_files(item)
    images = [telegram.download_file(f["file_id"]) for f in files if f["type"] == "photo"]
    videos = sum(f["type"] == "video" for f in files)
    post = writer.write_for_media(about, item["kind"], used_topics(exclude_id=d.get("id")), bench_store.load(),
                                  images, videos)
    d.update(post)
    if item["kind"] == "photo":  # 사진은 보통 사진 글처럼 저장 (텔레그램 미리보기·게시가 그대로 됨)
        if images:
            path(d["id"], "png").write_bytes(images[0])
            d["has_photo"] = True
        d["album"] = files  # 2개 이상이면 게시 때 텔레그램에서 다시 받아 넘겨 보기 글로
        d["media_group_id"] = item.get("media_group_id")
        d["image_note"] = album_note(files)
    else:
        d["media"] = item
    d["credit"] = credit
    d.pop("edited_by_hand", None)
    # 영상·사진 모두 gil이 적은 제품명으로 먼저, 없으면 Claude가 정한 키워드로 찾음
    keywords = [about, post["product_keyword"]]
    try:
        d["products"] = coupang.search_products(keywords[0]) or coupang.search_products(keywords[1])
    except Exception as e:
        print(f"[draft] 쿠팡 검색 실패: {e}")
        d["products"] = []
    d["product"] = 0
    assign_link(d)
    d["format"] = default_format(d)
    save(d)


EDIT_NOTE = "✂️ 재편집: 세로 화면·색감 보정·첫 화면 후킹 자막"


def apply_edit(d):
    """gil이 '편집'이라고 보낸 사진·영상을 재편집해서 초안의 미디어를 바꾼다.
    편집본은 텔레그램에 미리보기로 올리고, 게시 때는 그 편집본을 쓴다."""
    import editor  # ffmpeg·폰트가 필요한 편집 기능은 쓸 때만 불러옴
    hook = writer.overlay_hook(d["text"])
    if d.get("media", {}).get("kind") == "video":
        data = media.fetch(d["media"])
        out = editor.edit_video(data, hook)
        new_id = telegram.send_media_preview([("video", media._check_video(out))],
                                             f"✂️ 재편집본 미리보기\n자막: {' / '.join(hook)}")[0]
        d["media"] = {**d["media"], "file_id": new_id, "url": "", "edited": True}
    else:
        files = d.get("album") or []
        edited = []
        for i, f in enumerate(files):
            data = telegram.download_file(f["file_id"])
            lines = hook if i == 0 else ()  # 자막은 첫 장에만
            if f["type"] == "video":
                edited.append(("video", editor.edit_video(data, lines)))
            else:
                edited.append(("photo", editor.edit_photo(data, lines)))
        ids = telegram.send_media_preview(edited, f"✂️ 재편집본 미리보기\n자막: {' / '.join(hook)}")
        d["album"] = [{"type": kind, "file_id": fid} for (kind, _), fid in zip(edited, ids)]
        first_photo = next((data for kind, data in edited if kind == "photo"), None)
        if first_photo:
            path(d["id"], "png").write_bytes(first_photo)  # 미리보기·한 장 게시는 이 파일을 씀
            d["has_photo"] = True
    d["edited_media"] = True
    d["hook_caption"] = hook
    save(d)
    return hook


# ---------- 쿠팡 상품 사진 → 재미있는 짧은 영상 ----------

# 12-07 gil: 쿠팡 상품 사진을 글·영상·넘겨 보기에 쓰면 광고 글로 보여 조회수가 안 나옴 → 안 씀 (링크는 첫 댓글만).
# 상품이 맞는지 검수하고 글쓰기 참고로 보는 데만 쓴다. True로 바꾸면 예전처럼.
USE_COUPANG_PHOTO = False
PRICE_IN_VIDEO = False  # gil 결정(12-04): 홍보가 아니라 생활정보처럼 → 가격 도장 안 넣음
CAROUSEL_PHOTOS = 3  # 영상과 함께 올릴 사진 수 (상품 사진 + 장면 AI 사진, 같은 사진은 한 번만)
SCENE_AI_PHOTOS = 3  # 장면용 AI 사진을 최대 몇 장 만들지 (무료 한도·검수 비용 아끼기)


def _scene_images(scenes, image):
    """장면마다 사진: 'product' 장면은 쿠팡 사진, 나머지는 검수한 AI 생활 사진 (실패하면 쿠팡 사진).
    돌려줌: (장면별 사진 목록, 새로 만든 AI 사진 목록, 메모 목록)"""
    if not any(s.get("photo") == "product" for s in scenes):  # 상품 장면이 없으면 셋째(없으면 마지막)
        scenes[min(2, len(scenes) - 1)]["photo"] = "product"
    pics, extra, notes, made = [], [], [], 0
    for i, s in enumerate(scenes):
        data = None
        if s.get("photo") != "product" and made < SCENE_AI_PHOTOS:
            made += 1
            data, note = images.scene_photo(s["photo"], s.get("photo_subject") or s["caption"],
                                            s.get("photo_subject_en", ""), s["caption"])
            notes.append(f"장면{i + 1}: {note}")
        s["_kind"] = "photo" if data else "product"
        pics.append(data or image)
        if data:
            extra.append(data)
    return pics, extra, notes


def _unique(photos):
    """같은 사진은 한 장만 (바이트가 같으면 같은 사진)."""
    seen, out = set(), []
    for p in photos:
        h = hashlib.sha1(p).hexdigest()
        if h not in seen:
            seen.add(h)
            out.append(p)
    return out


def make_product_video(d):
    """쿠팡 상품 영상: 장면마다 다른 사진(쿠팡 사진 + 검수한 AI 생활 사진), 고급 모션 그래픽, AI 목소리."""
    import editor  # ffmpeg·폰트가 필요해서 쓸 때만 불러옴
    product = chosen_product(d)
    if not product:
        raise RuntimeError("쿠팡 상품이 없어요")
    image = photo_bytes(d)  # 글에 쓰는 검수한 생활 사진을 '물건 장면' 사진으로
    if not image and USE_COUPANG_PHOTO and product.get("image"):
        image = coupang.download_image(product["image"])
    if not image:  # 12-07 gil: 쿠팡 사진 대신 생활 사진을 새로 만듦
        d.setdefault("image_prompt", f"{d.get('subject_en') or d.get('subject') or product['name']} "
                                     "being used naturally at home")
        _fill_photo(d)
        image = photo_bytes(d)
        if not image:
            raise RuntimeError("영상에 쓸 생활 사진을 못 만들었어요")
    scenes = writer.product_video_script(d["text"], product)
    pics, extra, notes = _scene_images(scenes, image)
    print("[draft] 장면 사진: " + " / ".join(notes or ["모두 상품 사진"]))
    # 문장(장면)마다 따로 읽어서 사이에 쉼을 넣음. 하나라도 실패하면 한 번에 읽기로
    wavs = []
    for x in scenes:
        w = voice.speak(x.get("narration") or x["caption"])
        if not w:
            wavs = None
            break
        wavs.append(w)
    wav = None if wavs else voice.speak(" ".join(x["narration"] for x in scenes if x.get("narration")))
    # 생활정보 컨셉이라 영상에 가격은 넣지 않음 (PRICE_IN_VIDEO로 켜기)
    price = (f"{int(product['price']):,}원" if PRICE_IN_VIDEO and isinstance(product.get("price"), (int, float))
             else "")
    out = editor.product_video(image, scenes, price, wav, scene_images=pics, voice_wavs=wavs)
    wav = wav or wavs
    # 넘겨 보기 글: 영상 + 물건 사진(생활 사진) + 장면 AI 사진 (같은 사진은 빼고)
    items = [("video", media._check_video(out))]
    items += [("photo", x) for x in _unique([image] + extra)[:CAROUSEL_PHOTOS]]
    note = ("🎬 쿠팡 상품 영상 미리보기" + (" (AI 목소리)" if wav else " (목소리 없이 자막만)")
            + f" · 사진 {len(items) - 1}장")
    ids = telegram.send_media_preview(items, note + "\n" + " / ".join(x["caption"] for x in scenes))
    if not d.get("media"):
        d["format_before_video"] = d.get("format")
    d["media"] = {"kind": "video", "file_id": ids[0], "url": "", "product_video": True,
                  "voice": bool(wav), "product": d.get("product", 0), "scene_photos": notes}
    if len(ids) > 1:
        d["media"]["album"] = [{"type": kind, "file_id": fid} for (kind, _), fid in zip(items, ids)]
    d["format"] = "coupang" if d.get("products") and not _no_coupang(d) else "text"
    save(d)
    return d


def drop_product_video(d):
    """상품 영상을 빼고 원래 사진 글로 되돌린다 (글은 그대로)."""
    d.pop("media", None)
    d["format"] = d.pop("format_before_video", None) or default_format(d)
    save(d)


BEST_LOG = Path(__file__).resolve().parent.parent / "state" / "best_products.json"
BEST_GAP_DAYS = 30  # 같은 베스트 상품은 한 달 안에 다시 안 올림


def _best_log():
    return json.loads(BEST_LOG.read_text(encoding="utf-8")) if BEST_LOG.exists() else []


def pick_best(n=1, per_category=1):
    """쿠팡 살림 카테고리 베스트에서 최근에 안 다룬 상품 n개 (카테고리는 날마다 돌아가며).
    per_category: 카테고리마다 몇 개까지 (예비 후보를 더 받을 때 늘림)."""
    since = (datetime.now(KST) - timedelta(days=BEST_GAP_DAYS)).strftime("%Y-%m-%d")
    done = [x["name"] for x in _best_log() if x["date"] >= since]
    subjects = [subj for _, subj, _ in used_topics(days=14)]
    cats = list(coupang.BEST_CATEGORIES)
    start = datetime.now(KST).toordinal() % len(cats)
    picks, errors = [], []
    for cid in cats[start:] + cats[:start]:
        try:
            items = coupang.best_products(cid)
        except Exception as e:
            errors.append(f"{cid}: {e}")
            continue
        taken = 0
        for p in items:
            if not p.get("image") or any(writer.similarity(p["name"], x) > 0.6 for x in done):
                continue
            if any(subj and subj.replace(" ", "") in p["name"].replace(" ", "") for subj in subjects):
                continue
            picks.append(p)
            taken += 1
            if taken >= per_category:
                break  # 같은 종류만 몰리지 않게
        if len(picks) >= n:
            break
    if not picks and errors:
        raise RuntimeError(f"쿠팡 베스트 상품을 못 가져왔어요: {errors[0][:150]}")
    print(f"[draft] 베스트 상품 후보: {[(p['category'], p['rank'], p['name'][:30]) for p in picks]}")
    return picks


class SkipProduct(Exception):
    """이 상품은 사진 검수에서 떨어져 건너뜀 (다음 후보로)."""


def _use_photo(d, data, note, ok):
    path(d["id"], "png").write_bytes(data)
    d["has_photo"], d["photo_ok"], d["image_note"] = True, ok, note


BEST_NEEDS_OK = False  # gil 결정(12-04 오후): 영상 글도 승인 없으면 예정 시간에 자동 게시 (싫은 것만 ⏭). True면 승인제


VIDEO_TIME_LIMIT = 8 * 60  # 초. 영상 하나 만들기 최대 시간 (넘으면 사진 글로 둠)


class _TimeUp(Exception):
    pass


@contextlib.contextmanager
def _time_limit(seconds):
    """정해진 시간이 넘으면 _TimeUp (리눅스 메인 스레드에서만, 아니면 제한 없이)."""
    import signal
    import threading
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        yield
        return
    def stop(*_):
        raise _TimeUp(f"영상 만들기가 {seconds // 60}분을 넘었어요")
    old = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def create_best(product, video=True, slot=None):
    """쿠팡 인기 상품을 계기로 한 '생활정보' 추가 초안 (글 + 영상·사진 넘겨 보기, 쿠팡은 첫 댓글).
    검수: 글 톤(광고 말투·지어낸 후기, 가벼운 모델) → 사진-글 일치(가벼운 모델).
    사진: 쿠팡 상품 사진, 없거나 못 받으면 무료 생성 사진(Cloudflare → 제미나이 → Pexels, 검수 포함)."""
    now = datetime.now(KST)
    d = {
        "id": now.strftime("%Y%m%d-%H%M%S") + "s",
        "created_at": now.isoformat(),
        "publish_at": (slot or extra_time(now)).isoformat(),
        "status": "pending",
        "product": 0,
        "extra": True,
        "best_of": {k: product.get(k) for k in ("name", "rank", "category", "price")},
    }
    image, v = None, None
    if product.get("image"):
        try:
            image = coupang.download_image(product["image"])
        except Exception as e:
            print(f"[draft] 쿠팡 사진 못 받음, 무료 사진으로: {e}")
    if image:
        # 글을 쓰기 전에 먼저 검수 (가벼운 모델): 쿠팡 사진이 그 상품이 아니면 이 상품은 건너뜀
        try:
            v = writer.check_photo(image, product["name"], "", "")
        except Exception as e:
            print(f"[draft] 사진 검수 못 함: {e}")
        if v is not None and not v["match"]:
            _log_best(now, product, "")  # 다음에 또 고르지 않게
            raise SkipProduct(f"쿠팡 사진이 상품과 달라요 (사진 속: {v['seen'][:40]})")
    external = bench_store.load()
    post = writer.write_for_best(product, used_topics(), external, image)
    tone = writer.check_tone(post["text"], product["name"])
    if not writer.tone_ok(tone):  # 광고 같거나 지어낸 경험이면 한 번 다시 씀
        print(f"[draft] 톤 검수 불합격, 다시 씀: {tone['reason']}")
        post = writer.write_for_best(product, used_topics(), external, image, fix=tone["fix"] or tone["reason"])
        tone = writer.check_tone(post["text"], product["name"])
    d.update(post)
    d["tone_check"] = {"ok": writer.tone_ok(tone), "reason": tone["reason"]}
    others = []
    try:
        others = [p for p in coupang.search_products(d["product_keyword"]) if p["url"] != product["url"]]
    except Exception as e:
        print(f"[draft] 쿠팡 검색 실패: {e}")
    d["products"] = [product] + others[:2]
    if image and USE_COUPANG_PHOTO:
        _use_photo(d, image, "쿠팡 상품 사진" + (" · ✅ 상품과 일치 확인" if v else ""), True if v else None)
    else:
        # 12-07 gil: 쿠팡 사진은 광고처럼 보여 조회수가 안 나옴 → 글 사진은 생활 사진(AI·무료)만. 쿠팡은 첫 댓글 링크로만
        _fill_photo(d)
        if d.get("photo_ok") is False:
            _log_best(now, product, "")
            raise SkipProduct("생활 사진이 글과 안 맞아요")
    d["benchmark_note"] = ("💡 생활정보 (쿠팡 인기상품 계기) · 톤 검수 "
                           + ("✅ 통과" if d["tone_check"]["ok"] else f"⚠️ {d['tone_check']['reason'][:60]}"))
    assign_link(d)  # 상품과 맞는 토스 링크가 있을 때만 토스, 아니면 쿠팡
    d["format"] = default_format(d)
    save(d)
    if video:
        try:
            with _time_limit(VIDEO_TIME_LIMIT):  # 사진·목소리 서버가 멈춰도 실행 전체가 멈추지 않게
                make_product_video(d)
        except Exception as e:
            print(f"[draft] 상품 영상 실패, 사진 글로 둠: {e}")
            d["error"] = f"상품 영상은 실패해서 사진 글로 올라가요: {str(e)[:120]}"
            save(d)
    _log_best(now, product, d["id"])
    return d


def _log_best(now, product, draft_id):
    log = _best_log()
    log.append({"date": now.strftime("%Y-%m-%d"), "name": product["name"], "draft": draft_id})
    BEST_LOG.parent.mkdir(exist_ok=True)
    BEST_LOG.write_text(json.dumps(log[-200:], ensure_ascii=False, indent=2), encoding="utf-8")


def album_files(item):
    """gil이 보낸 사진 글의 파일 목록 (한 장이면 그 한 장)."""
    if item["kind"] != "photo":
        return []
    return item.get("files") or [{"type": "photo", "file_id": item["file_id"]}]


def album_note(files):
    photos = sum(f["type"] == "photo" for f in files)
    videos = len(files) - photos
    if len(files) == 1:
        return "gil이 보낸 사진"
    return "gil이 보낸 " + " + ".join(x for x in (f"사진 {photos}장" if photos else "",
                                                f"영상 {videos}개" if videos else "") if x) + " (넘겨 보기)"


def add_to_album(d, files):
    """나중에 도착한 같은 묶음 사진·영상을 초안에 더한다."""
    album = d["album"]
    known = {f["file_id"] for f in album}
    album += [f for f in files if f["file_id"] not in known]
    d["album"] = album[:20]
    d["image_note"] = album_note(d["album"])
    save(d)


def detach(d):
    """영상·인용을 빼고 원래처럼 사진 글로 다시 쓴다."""
    d.pop("media", None)
    d.pop("credit", None)
    rewrite(d)


def final_text(d):
    """실제로 올릴 본문 (출처 줄이 있으면 끝에 붙임)."""
    return f"{d['text']}\n\n{d['credit']}" if d.get("credit") else d["text"]


def new_photo(d):
    was_bad = photo_mismatch(d)
    # 앞서 AI로 만든 사진(제미나이·Cloudflare)이었으면 이번엔 무료 사진부터 찾는다
    _fill_photo(d, prefer_free="생성" in d.get("image_note", ""))
    if was_bad and not photo_mismatch(d):  # 맞는 사진이 나왔으면 사진 넣는 형태로 되돌림
        d["format"] = default_format(d)
    save(d)


# ---------- 텔레그램 표시 ----------

MEDIA_WAIT_NOTE = "사진·영상 업로드가 안 돼서 게시를 미뤘어요"


def review_issues(d):
    """검수에서 걸린 이유 목록. 하나라도 있으면 자동 게시하지 않고 gil의 승인을 기다린다
    (gil 결정 12-04: 기본은 자동 게시, 검수에서 문제가 된 글만 승인).
    12-15 gil: 사진 불일치·실패일 때는 default_format이 사진 없이(text/coupang) 잡히므로
    승인 대기로 막지 않고 예정 시간에 글만이라도 자동 게시한다."""
    issues = []
    tone = d.get("tone_check")
    if tone and not tone.get("ok"):
        issues.append(f"글 톤 검수 불합격 ({(tone.get('reason') or '')[:50]})")
    # 12-05: '업로드 안 돼서 게시를 미뤘어요' 안내는 영상 실패가 아님 → 이걸로 승인 대기에 걸리면 재시도가 멈춤
    if d.get("best_of") and d.get("error") and not d.get("error", "").startswith(MEDIA_WAIT_NOTE):
        issues.append("상품 영상을 못 만들어서 사진 글이에요")
    return issues


def needs_ok(d):
    """시간이 돼도 자동 게시하지 않고 gil의 승인을 기다리는 초안인가."""
    return (BEST_NEEDS_OK and bool(d.get("best_of"))) or bool(review_issues(d))


def wants_photo(d):
    return d["format"] in ("both", "photo") and (d.get("has_photo") or d.get("album")) and not d.get("media")


def wants_coupang(d):
    return d["format"] in ("both", "coupang") and d.get("products") and link_source(d) == "coupang"


# ---------- 첫 댓글 제휴 링크 (쿠팡 파트너스 ↔ 토스쇼핑 쉐어링크) ----------

def link_source(d):
    """첫 댓글에 다는 제휴 링크 종류: 'toss' | 'coupang' | None(링크 없음).

    예전 초안에는 link_source가 없으므로, 상품이 있으면 쿠팡으로 본다 (지금까지와 같은 동작).
    """
    src = d.get("link_source")
    if src in ("toss", "coupang"):
        return src
    return "coupang" if d.get("products") else None


def toss_links(d):
    """이 초안에 붙인 토스쇼핑 쉐어링크 목록."""
    return [x for x in (d.get("toss_links") or []) if isinstance(x, dict) and x.get("url")]


def toss_link(d):
    links = toss_links(d)
    return links[d.get("product", 0) % len(links)] if links else None


# ---------- 토스 상품 엄격 매칭 (2026-12-21 gil) ----------
# 2026-12-21 '지퍼백' 글(냉장고 냄새)이 물티슈 keywords의 '냉장고' 하나만 걸려
# 블루나 본 물티슈가 첫 댓글에 붙는 오매칭이 있었다.
# 토스 상품은 글의 subject·product_keyword 핵심 품목이 실제 상품명(name)에 직접 있거나
# 같은 품목군일 때만 통과시키고, 장소·상황 보조어만 겹치면 절대 붙이지 않는다.

# 보조 장소·상황 단어: 이것만 겹쳐서는 토스 상품을 붙이지 않는다.
TOSS_AUX_WORDS = frozenset({
    "냉장고", "냉동실", "김치냉장고", "주방", "욕실", "화장실", "청소", "정리", "정돈", "수납",
    "거실", "방", "집", "냄새", "세탁", "세탁기", "먼지", "닦", "닦기", "설거지", "세척", "세정",
    "기름", "곰팡이", "곰팡", "유리", "창문", "실내", "야외", "현관", "베란다", "주방용",
    "살림", "생활", "꿀팁", "관리", "보관", "사용", "활용", "방법", "습관", "해결", "문제", "팁",
    "탈취", "방향", "제거", "오염", "찌든때", "묵은때", "물때", "기름때", "얼룩", "성에",
    "김서림", "습기",
})
# 상품명에 흔히 따라붙는 수식어: 이것만 겹쳐도 맞는다고 보지 않는다.
TOSS_GENERIC_WORDS = frozenset({
    "더블", "중형", "대형", "소형", "미니", "대용량", "세트", "프리미엄", "무선", "보온",
    "캡형", "저자극", "퓨어", "그레이", "아이보리", "스텐", "스테인리스", "스테인레스",
    "철", "플라스틱", "실리콘", "면", "무지개", "표준", "코스", "온도", "온도조절",
    "1l", "2l", "1개", "2개", "10팩", "100매", "50매", "6팩", "1세트", "포켓형", "붙이는",
    "개별", "스위치", "겨울", "여름", "가을", "봄", "아기", "유아", "신생아", "용기",
})
# 상품명에 다른 말로 적혀도 같은 품목으로 봐 주는 말들 (공백·기호 뺀 소문자 기준).
TOSS_ITEM_GROUPS = (
    ("전기포트", "전기주전자", "무선주전자", "커피포트", "전기커피포트", "보온포트", "주전자"),
    ("전기밥솥", "밥솥", "보온밥솥", "압력밥솥"),
    ("지퍼백", "냉동백", "크린백", "비닐지퍼백", "위생백"),
    ("물티슈", "아기물티슈", "휴대용물티슈"),
    ("수세미", "수세미패드", "스크러버", "수세미스펀지"),
    ("위생장갑", "고무장갑", "일회용장갑", "비닐장갑", "주방장갑", "실리콘장갑", "니트릴장갑"),
    ("탈취제", "방향제", "냉장고탈취제", "실내탈취제", "고체탈취제", "탈취스프레이"),
    ("전자레인지용기", "라면용기", "전자레인지라면용기"),
    ("냄비", "스텐냄비", "양수냄비", "편수냄비", "냄비세트"),
    ("프라이팬", "후라이팬"),
    ("세제", "주방세제", "세탁세제", "세척제", "세정제", "클리너"),
    ("휴지", "화장지", "두루마리휴지", "롤휴지", "미용휴지"),
    ("키친타월", "키친타올", "주방타월"),
    ("보온병", "보온컵", "진공보온병", "텀블러"),
    ("핫팩", "손난로", "발열팩"),
    ("밀폐용기", "반찬통", "보관용기"),
    ("이불", "극세사이불", "차렵이불"),
    ("빨래바구니", "세탁바구니", "런드리바구니"),
    ("세탁망", "빨래망"),
    ("턱받이", "아기턱받이"),
    ("청소기", "진공청소기", "무선청소기"),
    ("인덕션매트", "인덕션보호매트"),
    ("체", "채망", "채반", "밀가루망"),
)
_TOSS_GROUP_INDEX = {}
for _group in TOSS_ITEM_GROUPS:
    for _word in _group:
        _TOSS_GROUP_INDEX.setdefault(_word, set()).update(_group)


def _norm_item_text(text):
    """상품명 비교용: 소문자로 바꾸고 공백·기호를 뺀다."""
    return re.sub(r"[^0-9a-z가-힣]+", "", str(text or "").lower())


def _core_subject_terms(d):
    """초안의 subject·product_keyword에서 뽑은 핵심 품목 말 (보조 상황어·수식어 제외)."""
    terms = []
    for key in ("subject", "product_keyword"):
        for part in re.split(r"[\s,/·+&()\[\]\-]+", str(d.get(key) or "")):
            term = _norm_item_text(part)
            if not term or term in TOSS_AUX_WORDS or term in TOSS_GENERIC_WORDS:
                continue
            if len(term) < 2 and term not in _TOSS_GROUP_INDEX:
                continue  # 한 글자 보조어(방·집 등)는 품목군에 있는 것만 (예: 체)
            if term not in terms:
                terms.append(term)
    return terms


def _term_matches_name(term, name_norm):
    if len(term) >= 2 and term in name_norm:
        return True
    group = _TOSS_GROUP_INDEX.get(term)
    return bool(group and any(len(word) >= 2 and word in name_norm for word in group))


def _name_matches_subject(d, name):
    """상품명이 글의 핵심 품목과 같은 품목(또는 같은 품목군)인가. 품목을 못 알아내면 None."""
    terms = _core_subject_terms(d)
    if not terms:
        return None
    name_norm = _norm_item_text(name)
    if not name_norm:
        return False
    return any(_term_matches_name(term, name_norm) for term in terms)


def toss_match_ok(d, item):
    """토스 상품이 이 글과 맞는가 — 상품명(name)에 핵심 품목이 직접 있거나 같은 품목군일 때만."""
    return bool(item and _name_matches_subject(d, item.get("name")))


def _is_zone_toss_item(item):
    """토스 지면 링크(쇼핑 홈·선착순특가)인가 — 특정 상품이 아니라서 품목 검사 대상이 아니다."""
    if not item:
        return False
    if item.get("zone"):
        return True
    url = item.get("url")
    return any(x.get("url") == url for x in toss_pool()["fallback"]) if url else False


def _block_comment_link(d, msg):
    """오매칭 링크 댓글은 달지 않게 링크만 빼고 사진 글로 되돌린다."""
    print(f"[draft] ⚠️ 첫 댓글 링크 차단 ({d.get('id', '?')}): {msg}")
    d["link_warning"] = msg
    d.pop("toss_links", None)
    if d.get("format") == "both":
        d["format"] = "photo"
    elif d.get("format") == "coupang":
        d["format"] = "text"


def ensure_comment_link(d):
    """첫 댓글 제휴 링크 안전장치 (게시 직전·표시 직전에 부른다).

    1) 토스 상품명이 글의 핵심 품목과 다르면 경고를 남기고 쿠팡 상품으로 폴백한다.
       쿠팡 상품도 없으면 링크 댓글을 아예 달지 않는다.
    2) 쿠팡 상품명이 글의 핵심 품목과 아예 동떨어져 확실하면 경고를 남기고 링크 댓글을 막는다.
    """
    if d.get("affiliate_comment") or d.get("format") not in ("both", "coupang"):
        return d
    if link_source(d) == "toss":
        item = toss_link(d)
        if item and not _is_zone_toss_item(item) and not toss_match_ok(d, item):
            terms = "/".join(_core_subject_terms(d)) or "핵심 품목 없음"
            msg = f"토스 상품 '{str(item.get('name', ''))[:40]}'이(가) 글 품목({terms})과 달라 매칭 차단"
            if d.get("products"):
                print(f"[draft] ⚠️ {d.get('id', '?')} {msg} → 쿠팡 상품으로 폴백")
                d["link_warning"] = msg + " → 쿠팡 폴백"
                d["link_source"] = "coupang"
                d.pop("toss_links", None)
            else:
                _block_comment_link(d, msg)
                return d
    if link_source(d) == "coupang" and d.get("products"):
        product = chosen_product(d) or {}
        if _name_matches_subject(d, product.get("name", "")) is False:
            _block_comment_link(d, f"쿠팡 상품 '{str(product.get('name', ''))[:40]}'이(가) 글 품목과 아예 동떨어져 링크 차단")
    return d


def wants_toss(d):
    """첫 댓글에 토스쇼핑 쉐어링크를 다는 초안인가 (형태가 '글만'이 아니고 링크가 있어야)."""
    return d["format"] in ("both", "coupang") and link_source(d) == "toss" and bool(toss_link(d))


THREADS_COMMENT_LIMIT = 500  # 쓰레드 댓글 최대 글자 수
AD_MARK = "[광고]"
# 레퍼런스(@instead_of_quit) 첫 댓글 스타일의 화살표 구분선 (2026-12-18 gil 요청)
AD_ARROWS = "⬇️👇⬇️👇⬇️👇⬇️👇⬇️👇⬇️\n👇⬇️"
DEFAULT_COMMENT_HOOK = "오늘 본문에 딱 맞는 실용 추천템💕"
# 상품명·카테고리·주제에 이 키워드가 있으면 그 후킹 한 줄을 씀 (위에서부터 먼저 맞는 것)
COMMENT_HOOK_RULES = (
    (("주방", "세척", "수세미", "냄비", "설거지"), "설거지·주방 정리 시간 확 줄여줄 꿀템✨"),
    (("신발", "건조기", "겨울", "보온", "난방"), "올 겨울을 편하고 따뜻하게 만들어줄 핫템💕"),
    (("청소", "욕실", "곰팡이"), "집안 청소 스트레스 줄여줄 실속템✨"),
)


def _comment_hook_product_name(d):
    """첫 댓글 링크에 붙는 상품명 (토스 쉐어링크 상품명 또는 고른 쿠팡 상품명)."""
    if wants_toss(d):
        return (toss_link(d) or {}).get("name", "")
    return (chosen_product(d) or {}).get("name", "")


def auto_comment_hook(d):
    """상품명·카테고리·주제 키워드로 첫 댓글 [광고] 아래 후킹 한 줄을 고른다."""
    text = " ".join(str(x) for x in (_comment_hook_product_name(d), d.get("subject"), d.get("category"),
                                     d.get("product_keyword"), d.get("issue")) if x)
    for words, line in COMMENT_HOOK_RULES:
        if any(w in text for w in words):
            return line
    return DEFAULT_COMMENT_HOOK


def comment_hook(d):
    """첫 댓글 [광고] 아래에 들어갈 후킹 한 줄 (직접 넣은 comment_hook > 자동)."""
    hook = " ".join(str(d.get("comment_hook") or "").split())
    return hook or auto_comment_hook(d)


def _affiliate_comment(url, notice, hook):
    """레퍼런스 스타일 첫 댓글: [광고] + 후킹 한 줄 + 화살표 + 링크 + 대가성 문구 (500자 안에 맞춤)."""
    def build(h):
        return f"{AD_MARK}\n{h}\n{AD_ARROWS}\n{url}\n{notice}"
    text = build(hook)
    if len(text) <= THREADS_COMMENT_LIMIT:
        return text
    # 후킹 줄이 길면 링크·대가성 문구는 그대로 두고 후킹만 줄여 500자 안에 맞춘다
    room = THREADS_COMMENT_LIMIT - len(build(""))
    return build(hook[:max(0, room)].rstrip())


def first_comment(d):
    """첫 댓글 문구 (없으면 None). 직접 넣은 affiliate_comment > 토스쇼핑 > 쿠팡."""
    if (d.get("affiliate_comment") or "").strip():
        return d["affiliate_comment"].strip()
    ensure_comment_link(d)  # 게시 직전 안전장치: 품목과 동떨어진 링크는 막거나 쿠팡으로 폴백
    hook = comment_hook(d)
    if wants_toss(d):
        return _affiliate_comment(toss_link(d)["url"], TOSS_NOTICE, hook)
    if wants_coupang(d):
        product = chosen_product(d)
        if product:
            return _affiliate_comment(product["url"], COUPANG_NOTICE, hook)
    return None


def first_comment_label(d):
    """텔레그램에 보여 줄 첫 댓글 이름."""
    return "토스쇼핑 쉐어링크" if wants_toss(d) else "쿠팡 파트너스"


def format_label(d):
    """형태 이름 (토스 링크 글은 '쿠팡' 대신 '토스'로)."""
    return formats(d)[d["format"]]


def flip_link_source(d):
    """첫 댓글 링크를 쿠팡 파트너스 ↔ 토스쇼핑 쉐어링크로 바꾼다 (텔레그램 버튼)."""
    if link_source(d) == "toss":
        if not d.get("products"):
            d.pop("link_source", None)
            d.pop("toss_links", None)
            d["format"] = "photo" if (d.get("has_photo") or d.get("album")) else "text"
            return "쿠팡 후보가 없어 링크 없는 글로 바꿨어요"
        d["link_source"] = "coupang"
        msg = "첫 댓글을 쿠팡 파트너스로 바꿨어요"
    else:
        existing = toss_link(d)
        item = existing if (existing and (_is_zone_toss_item(existing) or toss_match_ok(d, existing))) else None
        if not item:
            # 쿠팡 상품이 있는 글이면 맞는 토스 상품이 있을 때만 전환, 없으면 쿠팡 링크 유지
            item = pick_toss_link(d, allow_zone=not d.get("products"))
        if not item:
            if d.get("products"):
                print(f"[draft] 토스 전환 차단 ({d.get('id', '?')}: {d.get('subject')}) — 맞는 토스 상품 없음")
                return "이 글과 맞는 토스 상품이 없어요. 쿠팡 상품 링크를 그대로 둘게요"
            return "토스쇼핑 링크 풀이 비어 있어요 (state/toss_links.json)"
        if not (existing and existing.get("url") == item.get("url")):
            d["toss_links"] = [item]
            _mark_toss_used(item["url"])
        d["link_source"] = "toss"
        msg = "첫 댓글을 토스쇼핑 쉐어링크로 바꿨어요"
    if d["format"] == "text":  # 댓글이 없던 글은 다시 링크(사진 있으면 사진+링크) 글로
        d["format"] = "both" if (d.get("has_photo") or d.get("album")) else "coupang"
    return msg


def formats(d):
    """이 초안의 형태 버튼 이름 (링크 종류에 따라 쿠팡/토스)."""
    return FORMATS_TOSS if link_source(d) == "toss" else FORMATS


def toss_pool():
    """state/toss_links.json — 살림·주방 주제별 토스쇼핑 쉐어링크와 지면(쇼핑 홈·선착순특가) 링크."""
    try:
        data = json.loads(TOSS_POOL_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {}
    return {"links": [x for x in (data.get("links") or []) if x.get("url")],
            "fallback": [x for x in (data.get("fallback") or []) if x.get("url")],
            "updated_at": data.get("updated_at")}


def _save_toss_pool(pool):
    data = {"updated_at": pool.get("updated_at") or datetime.now(KST).isoformat(timespec="seconds"),
            "notice": TOSS_NOTICE, "links": pool.get("links", []), "fallback": pool.get("fallback", [])}
    TOSS_POOL_FILE.parent.mkdir(exist_ok=True)
    TOSS_POOL_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _mark_toss_used(url):
    """링크 풀에서 몇 번째로 썼는지 기록 (골고루 돌려 쓰려고)."""
    pool = toss_pool()
    hit = False
    for group in ("links", "fallback"):
        for item in pool[group]:
            if item.get("url") == url:
                item["uses"] = int(item.get("uses") or 0) + 1
                item["last_used"] = datetime.now(KST).isoformat(timespec="seconds")
                hit = True
    if hit:
        _save_toss_pool(pool)


def pick_toss_link(d, allow_zone=True):
    """이 글에 붙일 토스쇼핑 링크 하나.

    글의 subject·product_keyword 핵심 품목이 상품명(name)에 직접 있거나 같은 품목군인 상품만 고른다.
    보조 장소·상황 단어(냉장고·주방·청소…)만 겹치는 상품은 고르지 않는다.
    맞는 상품이 없으면 지면(쇼핑 홈·선착순특가) 링크로 대신하고(allow_zone), 지면 링크도 없으면 None.
    allow_zone=False(상품 영상 글처럼 특정 상품을 다루는 글)면 지면 링크를 쓰지 않는다.
    """
    pool = toss_pool()
    terms = _core_subject_terms(d)
    scored = []
    for item in pool["links"]:
        if not toss_match_ok(d, item):
            continue
        name_norm = _norm_item_text(item.get("name"))
        hits = sum(1 for term in terms if _term_matches_name(term, name_norm))
        scored.append((hits, -int(item.get("uses") or 0), item))
    if scored:
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return dict(scored[0][2])
    if allow_zone and pool["fallback"]:
        zone = dict(sorted(pool["fallback"], key=lambda x: int(x.get("uses") or 0))[0])
        zone["zone"] = True
        return zone
    return None


LINK_SOURCES = ("coupang", "toss")


def _previous_link_source(slot):
    """이 회차보다 앞서 나간 글 중 마지막으로 제휴 링크를 단 글의 종류."""
    prev = None
    for p in DRAFT_DIR.glob("*.json"):
        try:
            x = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if x.get("status") in ("skipped", "failed") or not x.get("publish_at") or not x.get("link_source"):
            continue
        at = datetime.fromisoformat(x["publish_at"])
        if at >= slot:
            continue
        if prev is None or at > prev[0]:
            prev = (at, x["link_source"])
    return prev[1] if prev else None


def link_turn(slot):
    """이 회차에 달 제휴 링크 — 직전 글과 번갈아 쿠팡 ↔ 토스쇼핑."""
    prev = _previous_link_source(slot)
    if prev == "coupang":
        return "toss"
    return "coupang"  # 직전 글이 토스였거나, 앞선 글이 없을 때


def assign_link(d):
    """새 초안에 첫 댓글 링크를 정해 넣는다 (쿠팡·토스 번갈아).

    토스 차례라도 이 글과 맞는 토스 상품이 없으면 억지로 붙이지 않는다.
    쿠팡 상품이 있으면 쿠팡 상품으로 자동 폴백(reply_source 'coupang'),
    상품 없는 일반 글만 토스 지면(쇼핑 홈·선착순특가) 링크를 쓰고,
    상품 영상 글(best_of)은 지면 링크도 쓰지 않는다.
    """
    if not (d.get("products") or toss_pool()["links"]):
        d.pop("link_source", None)
        return
    if _no_coupang(d):  # 21시 글은 링크 없이 (인스타 홍보 댓글) — 링크 돌리기도 건너뜀
        d.pop("link_source", None)
        d.pop("toss_links", None)
        return
    if link_turn(publish_time(d)) == "toss":
        allow_zone = not d.get("products") and not d.get("best_of")
        item = pick_toss_link(d, allow_zone=allow_zone)
        if item:
            d["link_source"] = "toss"
            d["toss_links"] = [item]
            _mark_toss_used(item["url"])
            return
        if d.get("products"):
            print(f"[draft] 토스 맞는 상품 없음 → 쿠팡 상품 폴백 ({d.get('id', '?')}: {d.get('subject')})")
        else:
            print(f"[draft] 토스 맞는 상품 없음 → 링크 없이 ({d.get('id', '?')}: {d.get('subject')})")
    d["link_source"] = "coupang"
    d.pop("toss_links", None)


INSTA_HOURS = {21}  # 쿠팡 없는 21시 글엔 인스타 홍보 첫 댓글
INSTA_URL = "https://www.instagram.com/salim.kkultip/"
INSTA_COMMENTS = [  # 매번 같은 문장이면 광고처럼 보여서 날마다 돌려 씀
    "살림템 직접 써보는 영상은 인스타에 올리고 있어 📷",
    "말로만 하면 감이 안 오지? 영상은 인스타에 올려놨어 📷",
    "이런 살림 꿀팁 영상으로 보고 싶으면 인스타로 와 📷",
]


def wants_insta(d):
    return publish_time(d).hour in INSTA_HOURS and not wants_coupang(d) and not wants_toss(d)


def insta_comment(d):
    when = publish_time(d)
    line = INSTA_COMMENTS[(when.toordinal() * 2 + (when.hour > 12)) % len(INSTA_COMMENTS)]
    return f"{line}\n{INSTA_URL}"


def chosen_product(d):
    products = d.get("products") or []
    return products[d.get("product", 0)] if products else None


def caption(d):
    ensure_comment_link(d)  # 오매칭 링크가 메시지에 보이지 않게 표시 직전에도 검사
    when = publish_time(d)
    lines = [
        f"📝 {when:%m/%d} {when:%H:%M} 게시 예정",
        f"상태: {STATUS_LABEL[d['status']]}",
        *(["🔒 승인해야 올라가요 (✅ 승인 또는 🚀 지금 게시)"]
          + [f"⚠️ 검수: {x}" for x in review_issues(d)] if needs_ok(d) and d["status"] == "pending" else []),
        "",
        d["text"],
        f"({len(d['text'])}자{', 직접 고친 글' if d.get('edited_by_hand') else ''})",
        "",
        f"🔥 이슈: {d.get('issue', '')}",
        *([f"📊 벤치마킹: {d['benchmark_note']}"] if d.get("benchmark_note") else []),
        *([media.label(d["media"])] if d.get("media") else [f"🖼 사진: {d.get('image_note', '')}"]),
        *(["⚠️ 사진이 글의 물건과 안 맞아서 기본은 사진 없이 올라가요. "
           "'🖼 다른 사진'을 누르거나, 그래도 쓰려면 사진 형태를 고르세요."] if photo_mismatch(d) else []),
        *([EDIT_NOTE] if d.get("edited_media") else []),
        *([f"🙏 {d['credit']}"] if d.get("credit") else []),
        f"📦 형태: {format_label(d)}",
        *(["🔥 오늘의 대박 공식 글 (모두 쓰는 가전 + 의견 갈리는 질문)"] if d.get("viral") else []),
        *([f"🔗 첫 댓글: {first_comment_label(d)} — {toss_link(d)['name'][:34]}"] if wants_toss(d) else []),
        *([f"🔗 첫 댓글: {first_comment_label(d)} — {chosen_product(d)['name'][:34]}"]
          if wants_coupang(d) and chosen_product(d) else []),
        *(["📷 첫 댓글: 인스타 홍보"] if wants_insta(d) else []),
    ]
    products = d.get("products") or []
    if products:
        lines += ["", "🛒 쿠팡 후보"]
        for i, p in enumerate(products):
            mark = "👉" if i == d.get("product", 0) else "  "
            price = f"{p['price']:,}원" if isinstance(p.get("price"), int) else ""
            lines.append(f"{mark} {i + 1}. {p['name'][:38]} {price}")
    if d.get("permalink"):
        lines += ["", f"🔗 {d['permalink']}"]
    if d.get("error"):
        lines += ["", f"⚠️ {d['error'][:200]}"]
    if d["status"] == "pending":
        lines += ["", "그대로 두면 예정 시간에 자동으로 올라가요. 올리기 싫으면 ⏭ 건너뛰기를 눌러 주세요.",
                  "형태와 상품은 버튼으로 바꿀 수 있어요.",
                  "✏️ 글을 직접 고치려면 이 메시지에 '답장'으로 고친 글을 보내 주세요.",
                  "(버튼은 20분마다 확인해요)"]
    return "\n".join(lines)


def _btn(d, label, kind, value, selected=False):
    return {"text": ("✔ " if selected else "") + label, "callback_data": f"{d['id']}|{kind}|{value}"}


def keyboard(d):
    if d["status"] == "failed":
        return [[_btn(d, "🔁 다시 게시", "a", "now"), _btn(d, "⏭ 건너뛰기", "a", "skip")]]
    if d["status"] == "approved":
        return [[_btn(d, "🚀 지금 게시", "a", "now"), _btn(d, "↩️ 승인 취소", "a", "undo")]]
    if d["status"] != "pending":
        return []
    if d.get("media"):
        rows = [[_btn(d, f"🛒 {first_comment_label(d).split()[0]} 댓글", "f", "coupang", d["format"] == "coupang"),
                 _btn(d, "📝 댓글 없이", "f", "text", d["format"] == "text")]]
        products = d.get("products") or []
        if products:
            rows.append([_btn(d, f"상품 {i + 1}", "p", str(i), d.get("product", 0) == i)
                         for i in range(len(products))])
        if d["media"].get("product_video"):
            return rows + [
                [_btn(d, "🎬 영상 다시 만들기", "a", "pvideo"), _btn(d, "↩️ 사진 글로", "a", "pvoff")],
                [_btn(d, "✅ 승인", "a", "ok"), _btn(d, "🚀 지금 게시", "a", "now")],
                [_btn(d, "⏭ 건너뛰기", "a", "skip")],
            ]
        return rows + [
            [_btn(d, "🔁 글만 다시", "a", "retext")]
            + ([] if d.get("extra") else [_btn(d, "🎬 영상 빼기", "a", "nomedia")]),
            [_btn(d, "🔁 링크 쿠팡↔토스", "a", "flip")],
            [_btn(d, "✅ 승인", "a", "ok"), _btn(d, "🚀 지금 게시", "a", "now")],
            [_btn(d, "⏭ 건너뛰기", "a", "skip")],
        ]
    if d.get("extra"):  # gil이 보낸 사진 글: 사진은 그대로, 쿠팡만 고름
        rows = [[_btn(d, formats(d)["both"], "f", "both", d["format"] == "both"),
                 _btn(d, formats(d)["photo"], "f", "photo", d["format"] == "photo")]]
        products = d.get("products") or []
        if products:
            rows.append([_btn(d, f"상품 {i + 1}", "p", str(i), d.get("product", 0) == i)
                         for i in range(len(products))])
        return rows + [
            [_btn(d, "🔁 글만 다시", "a", "retext")]
            + ([_btn(d, "🎬 상품 영상으로", "a", "pvideo")] if products else []),
            [_btn(d, "🔁 링크 쿠팡↔토스", "a", "flip")],
            [_btn(d, "✅ 승인", "a", "ok"), _btn(d, "🚀 지금 게시", "a", "now")],
            [_btn(d, "⏭ 건너뛰기", "a", "skip")],
        ]
    rows = [
        [_btn(d, formats(d)["both"], "f", "both", d["format"] == "both"),
         _btn(d, formats(d)["photo"], "f", "photo", d["format"] == "photo")],
        [_btn(d, formats(d)["coupang"], "f", "coupang", d["format"] == "coupang"),
         _btn(d, formats(d)["text"], "f", "text", d["format"] == "text")],
    ]
    products = d.get("products") or []
    if products:
        rows.append([_btn(d, f"상품 {i + 1}", "p", str(i), d.get("product", 0) == i)
                     for i in range(len(products))])
    rows += [
        [_btn(d, "🔁 같은 이슈로 다시", "a", "retext"), _btn(d, "🆕 새 이슈로", "a", "rewrite")],
        [_btn(d, "🔁 링크 쿠팡↔토스", "a", "flip")],
        [_btn(d, "🖼 다른 사진", "a", "photo")]
        + ([_btn(d, "🎬 상품 영상으로", "a", "pvideo")] if products else []),
        [_btn(d, "✅ 승인", "a", "ok"), _btn(d, "🚀 지금 게시", "a", "now")],
        [_btn(d, "⏭ 건너뛰기", "a", "skip")],
    ]
    return rows


def send(d):
    """초안을 새 메시지로 보낸다 (처음, 다시 쓰기, 다른 사진)."""
    old = d.get("message")
    if old:
        try:
            telegram.edit_draft(old, "↓ 아래 새 초안으로 바뀌었어요", [])
        except RuntimeError as e:
            print(f"[draft] 옛 메시지 정리 실패: {e}")
    photo = None if d.get("media") else photo_bytes(d)  # 영상 글엔 예전 사진을 안 보여 줌
    quiet = datetime.now(KST).hour < 7  # 새벽에는 알림 소리 없이
    msg = telegram.send_draft(caption(d), photo, keyboard(d), silent=quiet)
    d["message"] = {"message_id": msg["message_id"], "has_photo": bool(photo)}
    save(d)


def refresh(d):
    """보낸 메시지의 상태·버튼만 바꾼다."""
    if d.get("message"):
        telegram.edit_draft(d["message"], caption(d), keyboard(d))
