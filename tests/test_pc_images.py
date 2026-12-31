"""PC 제미나이 앱 그림으로 사진 글 사진 바꾸기 (12-31 gil 결정)."""
import io
import json
from datetime import datetime, timedelta

import pytest
from PIL import Image


@pytest.fixture
def env(tmp_path, monkeypatch):
    import draft, pc_images
    monkeypatch.setattr(draft, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.setattr(pc_images, "PC_DIR", tmp_path / "pc")
    monkeypatch.setattr(pc_images, "QUEUE_FILE", tmp_path / "state" / "q.json")
    (tmp_path / "pc").mkdir()
    return draft, pc_images, tmp_path


def _d(draft, **kw):
    at = (datetime.now(draft.KST) + timedelta(hours=2)).isoformat()
    d = {"id": "20261231-1401", "status": "pending", "publish_at": at, "image_prompt": "kettle limescale",
         "subject": "전기포트", "subject_en": "electric kettle", "text": "글", "format": "photo",
         "has_photo": True, "photo_ok": True, "products": []}
    d.update(kw)
    draft.save(d)
    return d


def _jpg(w=2000, h=2500):
    b = io.BytesIO(); Image.new("RGB", (w, h), "white").save(b, "PNG"); return b.getvalue()


def test_queue_only_plain_photo_posts(env):
    draft, pc, tmp = env
    _d(draft)
    _d(draft, id="v", media={"kind": "video"})
    _d(draft, id="b", best_of=True)
    _d(draft, id="soon", publish_at=(datetime.now(draft.KST) + timedelta(minutes=5)).isoformat())
    _d(draft, id="done", pc_image="done")
    items = pc.write_queue()
    assert [i["id"] for i in items] == ["20261231-1401"]
    assert items[0]["prompt"].startswith("이미지 생성: ")
    assert "Square 1:1" not in items[0]["prompt"]
    assert json.loads(pc.QUEUE_FILE.read_text(encoding="utf-8"))["items"] == items


def test_apply_replaces_photo(env, monkeypatch):
    draft, pc, tmp = env
    _d(draft)
    (pc.PC_DIR / "20261231-1401.png").write_bytes(_jpg())
    monkeypatch.setattr(pc.images, "_verify", lambda *a: {"match": True, "text_boxes": []})
    assert pc.apply_ready(notify=False) == ["20261231-1401"]
    d = draft.load("20261231-1401")
    assert d["pc_image"] == "done" and d["image_note"].startswith("제미나이 앱")
    img = Image.open(draft.path(d["id"], "png"))
    assert img.format == "JPEG" and max(img.size) == pc.MAX_SIDE
    assert not list(pc.PC_DIR.iterdir())


def test_mismatch_keeps_old_photo(env, monkeypatch):
    draft, pc, tmp = env
    _d(draft)
    draft.path("20261231-1401", "png").write_bytes(b"OLD")
    (pc.PC_DIR / "20261231-1401.jpg").write_bytes(_jpg(100, 100))
    monkeypatch.setattr(pc.images, "_verify", lambda *a: {"match": False, "seen": "cup"})
    assert pc.apply_ready(notify=False) == []
    assert draft.path("20261231-1401", "png").read_bytes() == b"OLD"
    assert draft.load("20261231-1401")["pc_image"] == "mismatch"
