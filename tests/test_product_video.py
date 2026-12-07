"""쿠팡 상품 영상·베스트 상품 고르기."""

import io
import shutil

import pytest
from PIL import Image

import editor
import tempfile
from pathlib import Path
_TMP = Path(tempfile.mkdtemp())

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
    monkeypatch.setattr(draft.coupang, "download_image", lambda url: pytest.fail("쿠팡 사진은 안 씀 (12-07)"))
    monkeypatch.setattr(draft, "path", lambda i, ext="json": _TMP / f"{i}.{ext}")
    monkeypatch.setattr(draft.images, "get_checked_image", lambda d, prefer_free=False: (_jpg(), "생활 사진", True))
    scenes = [{"caption": "문제", "narration": "a", "photo": "bag in a backpack", "photo_subject": "가방", "photo_subject_en": "bag"},
              {"caption": "이유", "narration": "b", "photo": "thin plastic", "photo_subject": "비닐", "photo_subject_en": "plastic"},
              {"caption": "해결", "narration": "c", "photo": "product", "photo_subject": "", "photo_subject_en": ""},
              {"caption": "댓글", "narration": "d", "photo": "clean bag", "photo_subject": "가방", "photo_subject_en": "bag"}]
    monkeypatch.setattr(draft.writer, "product_video_script", lambda text, p: scenes)
    made = iter([(b"ai1", "ok"), (None, "불일치"), (b"ai1", "ok")])  # 둘째는 실패, 넷째는 첫째와 같은 사진
    monkeypatch.setattr(draft.images, "scene_photo", lambda *a: next(made))
    monkeypatch.setattr(draft.voice, "speak", lambda text: None)
    got = {}
    monkeypatch.setattr(editor, "product_video",
                        lambda *a, scene_images=None, voice_wavs=None: got.update(pics=scene_images) or b"\x00\x00\x00\x18ftypmp42" + b"0" * 2000)
    monkeypatch.setattr(draft.telegram, "send_media_preview",
                        lambda items, caption="": got.update(items=items) or ["VID", "P0", "P1", "P2"][:len(items)])
    monkeypatch.setattr(draft, "save", lambda d: None)
    d = {"id": "t", "text": "글", "format": "both", "product": 0, "publish_at": "2026-12-04T11:00:00+09:00",
         "products": [{"name": "세제", "price": 10990, "url": "u", "image": "i"}]}
    draft.make_product_video(d)
    assert d["media"]["file_id"] == "VID" and d["media"]["product_video"] and d["format"] == "coupang"
    assert got["pics"] == [b"ai1", _jpg(), _jpg(), b"ai1"]  # 실패한 장면은 상품 사진으로
    assert [s["_kind"] for s in scenes] == ["photo", "product", "product", "photo"]
    assert [x for _, x in got["items"][1:]] == [_jpg(), b"ai1"]  # 같은 사진은 한 장만
    assert [f["type"] for f in d["media"]["album"]] == ["video", "photo", "photo"]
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


def test_publish_product_video_as_carousel(monkeypatch):
    import poll
    sent = {}
    monkeypatch.setattr(poll, "album_urls", lambda d, files=None: [(f["type"], "u") for f in files])
    monkeypatch.setattr(poll.threads_api, "post_carousel", lambda text, items: sent.setdefault("items", items) and "PID")
    monkeypatch.setattr(poll.threads_api, "post", lambda *a, **k: "RID")
    monkeypatch.setattr(poll.threads_api, "permalink", lambda pid: "link")
    d = {"id": "t", "text": "글", "format": "text", "status": "approved", "products": [], "publish_at": "2026-12-04T15:20:00+09:00",
         "media": {"kind": "video", "file_id": "V", "product_video": True,
                   "album": [{"type": "video", "file_id": "V"}, {"type": "photo", "file_id": "P"}]}}
    poll.publish(d)
    assert [k for k, _ in sent["items"]] == ["video", "photo"] and d["status"] == "published"


@needs_tools
def test_stills_from_video():
    out = editor.product_video(_jpg(), [{"caption": "후킹", "narration": "a"}], "1,000원", bgm=False)
    shots = editor.stills(out)
    assert len(shots) == 2 and shots[0][:2] == b"\xff\xd8"


def test_create_best_info_concept_with_checks(monkeypatch, tmp_path):
    import draft
    calls = {"write": [], "fill": 0}
    monkeypatch.setattr(draft, "path", lambda i, ext="json": tmp_path / f"{i}.{ext}")
    monkeypatch.setattr(draft, "save", lambda d: None)
    monkeypatch.setattr(draft, "BEST_LOG", tmp_path / "best.json")
    monkeypatch.setattr(draft, "used_topics", lambda *a, **k: [])
    monkeypatch.setattr(draft, "open_drafts", lambda: [])
    monkeypatch.setattr(draft.bench_store, "load", lambda: [])
    monkeypatch.setattr(draft.coupang, "download_image", lambda url: (_ for _ in ()).throw(RuntimeError("막힘")))
    monkeypatch.setattr(draft.coupang, "search_products", lambda kw: [])

    def write(product, used, ext, image, fix=""):
        calls["write"].append(fix)
        return {"text": "글" + fix, "subject": "봉투", "product_keyword": "봉투"}
    monkeypatch.setattr(draft.writer, "write_for_best", write)
    tones = iter([{"ad_like": True, "fake_review": False, "info_ok": False, "reason": "광고 같음", "fix": "순위 빼"},
                  {"ad_like": False, "fake_review": False, "info_ok": True, "reason": "좋음", "fix": ""}])
    monkeypatch.setattr(draft.writer, "check_tone", lambda text, name: next(tones))
    monkeypatch.setattr(draft, "_fill_photo", lambda d: calls.__setitem__("fill", calls["fill"] + 1))
    d = draft.create_best({"name": "롤 봉투", "url": "u", "image": "i"}, video=False)
    assert calls["write"] == ["", "순위 빼"]          # 톤 불합격 → 고칠 점을 넣어 한 번 다시
    assert d["tone_check"]["ok"] and calls["fill"] == 1  # 쿠팡 사진 실패 → 무료 사진
    assert "생활정보" in d["benchmark_note"]


def test_best_draft_waits_for_approval_when_gate_on(monkeypatch):
    import poll
    monkeypatch.setattr(poll.draft, "BEST_NEEDS_OK", True)
    d = {"id": "x", "status": "pending", "best_of": {"name": "n"}, "publish_at": "2026-01-01T10:00:00+09:00"}
    published = []
    monkeypatch.setattr(poll.draft, "open_drafts", lambda: [d])
    monkeypatch.setattr(poll, "STALE_AFTER", poll.timedelta(days=99999))
    monkeypatch.setattr(poll, "try_publish", lambda x: published.append(x["id"]))
    poll.process_schedule()
    assert published == []          # 승인 전엔 안 올림
    d["status"] = "approved"
    poll.process_schedule()
    assert published == ["x"]


def test_best_draft_auto_posts_by_default(monkeypatch):
    import poll
    d = {"id": "x", "status": "pending", "best_of": {"name": "n"}, "publish_at": "2026-01-01T10:00:00+09:00"}
    published = []
    monkeypatch.setattr(poll.draft, "open_drafts", lambda: [d])
    monkeypatch.setattr(poll, "STALE_AFTER", poll.timedelta(days=99999))
    monkeypatch.setattr(poll, "try_publish", lambda x: published.append(x["id"]))
    poll.process_schedule()
    assert published == ["x"]  # gil 결정 12-04: 승인 없어도 예정 시간에 올림


def test_coupang_photo_checked_against_product_name(monkeypatch, tmp_path):
    import draft
    seen = {}
    monkeypatch.setattr(draft, "path", lambda i, ext="json": tmp_path / f"{i}.{ext}")
    monkeypatch.setattr(draft, "save", lambda d: None)
    monkeypatch.setattr(draft, "BEST_LOG", tmp_path / "best.json")
    monkeypatch.setattr(draft, "used_topics", lambda *a, **k: [])
    monkeypatch.setattr(draft, "open_drafts", lambda: [])
    monkeypatch.setattr(draft.bench_store, "load", lambda: [])
    monkeypatch.setattr(draft.coupang, "download_image", lambda url: _jpg())
    monkeypatch.setattr(draft.coupang, "search_products", lambda kw: [])
    monkeypatch.setattr(draft.writer, "write_for_best",
                        lambda *a, **k: {"text": "천 턱받이 얘기", "subject": "아기 턱받이", "product_keyword": "턱받이"})
    monkeypatch.setattr(draft.writer, "check_tone", lambda t, n: {"ad_like": False, "fake_review": False,
                                                                  "info_ok": True, "reason": "", "fix": ""})
    monkeypatch.setattr(draft.writer, "check_photo",
                        lambda img, subj, en, text: seen.update(subj=subj) or {"match": True, "seen": ""})
    monkeypatch.setattr(draft.images, "get_checked_image", lambda d, prefer_free=False: (b"life", "생활 사진", True))
    d = draft.create_best({"name": "일회용 아기턱받이 30매", "url": "u", "image": "i"}, video=False)
    assert seen["subj"] == "일회용 아기턱받이 30매" and d["photo_ok"] is True
    assert (tmp_path / f"{d['id']}.png").read_bytes() == b"life"  # 12-07: 글 사진은 쿠팡 사진이 아니라 생활 사진


@needs_tools
def test_motion_uses_different_scene_photos():
    import motion
    from PIL import Image as Im
    def solid(c):
        b = io.BytesIO(); Im.new("RGB", (400, 400), c).save(b, "JPEG"); return b.getvalue()
    scenes = [{"caption": "첫 장면", "highlight": "첫", "_kind": "photo"},
              {"caption": "상품 장면", "highlight": "", "_kind": "product"}]
    out = motion.render([solid((200, 30, 30)), solid((30, 30, 200))], scenes, durations=[0.6, 0.6])
    assert out[4:8] == b"ftyp"


def _tone(seconds, rate=24000, quiet=0.3):
    import array, math, wave
    a = array.array("h", [0] * int(rate * quiet) + [int(8000 * math.sin(i / 5)) for i in range(int(rate * seconds))]
                    + [0] * int(rate * quiet))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate); f.writeframes(a.tobytes())
    return buf.getvalue()


def test_voice_track_pauses_between_sentences():
    wav, durs = editor.voice_track([_tone(1.0), _tone(0.5)])
    # 앞뒤 조용한 0.3초는 잘라 내고, 문장마다 VOICE_GAP만큼 쉼 (짧은 문장은 최소 장면 길이)
    assert abs(durs[0] - (1.0 + editor.VOICE_GAP)) < 0.1
    assert durs[1] == editor.VOICE_MIN_SCENE
    assert abs(editor._wav_seconds(wav) - sum(durs)) < 0.01


def test_caption_wraps_into_balanced_two_lines():
    import motion
    lines, size = motion._wrap("기저귀 봉투 꽉 묶었는데 가방에서 냄새가 나")
    assert len(lines) == 2 and all(lines)
    assert " ".join(sum(lines, [])) == "기저귀 봉투 꽉 묶었는데 가방에서 냄새가 나"  # 단어는 안 끊김
    one, _ = motion._wrap("세제 눈금선")
    assert len(one) == 1


def test_best_slots_fill_within_ahead(monkeypatch, tmp_path):
    import draft
    from datetime import datetime
    monkeypatch.setattr(draft, "DRAFT_DIR", tmp_path)
    now = datetime(2026, 12, 5, 8, 2, tzinfo=draft.KST)  # 08시 실행: 13·16시 영상 글 (19시는 아직 멂)
    assert [t.hour for t in draft.best_slots_to_fill(now)] == [13, 16]
    (tmp_path / "x.json").write_text('{"publish_at": "2026-12-05T13:00:00+09:00"}', encoding="utf-8")
    assert [t.hour for t in draft.best_slots_to_fill(now)] == [16]
    assert [t.hour for t in draft.upcoming_slots(now)][:2] == [11, 21]


def test_time_limit_stops_slow_work():
    import time
    import draft
    with pytest.raises(draft._TimeUp):
        with draft._time_limit(1):
            time.sleep(3)


def test_only_drafts_failing_review_wait_for_ok(monkeypatch):
    import draft
    monkeypatch.setattr(draft, "BEST_NEEDS_OK", False)
    good = {"best_of": {"name": "n"}, "tone_check": {"ok": True, "reason": ""}, "photo_ok": True}
    assert not draft.needs_ok(good)
    assert draft.needs_ok({**good, "tone_check": {"ok": False, "reason": "지어낸 경험"}})
    assert draft.needs_ok({**good, "photo_ok": False})
    assert draft.needs_ok({**good, "error": "영상 실패"})
    assert draft.needs_ok({"photo_ok": False})          # 기존 글도 사진이 틀리면 기다림
    assert not draft.needs_ok({"error": "쿠팡 댓글 실패"})  # 기존 글의 게시 오류는 검수 문제가 아님
