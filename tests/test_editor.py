"""재편집 기능: 사진·영상 편집 결과 크기, '편집' 명령 읽기, 초안 미디어 교체."""

import io
import shutil
import subprocess

import pytest
from PIL import Image

import editor

needs_font = pytest.mark.skipif(editor._font_path() is None, reason="한글 폰트 없음")
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")


def _png(w, h):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 120, 60)).save(buf, "PNG")
    return buf.getvalue()


@needs_font
def test_edit_photo_is_vertical_4_5():
    out = editor.edit_photo(_png(1600, 900), ["이거 모르면", "전기세 두 배"])
    assert Image.open(io.BytesIO(out)).size == editor.PHOTO_SIZE


@needs_font
def test_long_caption_shrinks_to_fit():
    cap = editor.caption_image(["아주아주 긴 자막 한 줄이 화면 폭을 넘어가는 경우"], 1080)
    assert cap.width == 1080


@needs_font
@needs_ffmpeg
def test_edit_video_vertical_and_trimmed(tmp_path):
    src = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=4",
                    "-f", "lavfi", "-i", "sine=duration=4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(src)],
                   check=True)
    out = editor.edit_video(src.read_bytes(), ["세탁기 온도", "30년 잘못 눌렀다"], max_seconds=2)
    dst = tmp_path / "out.mp4"
    dst.write_bytes(out)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:format=duration", "-of", "default=nw=1", str(dst)],
                           capture_output=True, text=True).stdout
    assert "width=1080" in probe and "height=1920" in probe
    assert float(probe.split("duration=")[1].split()[0]) <= 2.2


def test_edit_word_parsing():
    import poll
    assert poll.edit_memo("편집 실리콘 랩 뚜껑\n출처: @someone") == ("실리콘 랩 뚜껑\n출처: @someone", True)
    assert poll.edit_memo("편집자 추천 물건") == ("편집자 추천 물건", False)
    assert poll.edit_memo("실리콘 랩") == ("실리콘 랩", False)
    assert poll.post_topic({"caption": "편집 손톱 줄"}) == "손톱 줄"
    assert poll.post_topic({"caption": "글 손톱 줄"}) == "손톱 줄"
    assert poll.post_topic({"caption": "그냥 캡처"}) is None
    assert poll.wants_edit([{"caption": "편집: 컵 건조대"}])
    assert not poll.wants_edit([{"caption": "글 컵 건조대"}, {}])


def test_apply_edit_replaces_video_with_preview(monkeypatch, tmp_path):
    import draft
    saved = {}
    monkeypatch.setattr(draft.writer, "overlay_hook", lambda text: ["후킹", "자막"])
    monkeypatch.setattr(draft.media, "fetch", lambda item: b"orig")
    monkeypatch.setattr(editor, "edit_video", lambda data, hook: b"\x00\x00\x00\x18ftypmp42" + b"0" * 2000)
    monkeypatch.setattr(draft.telegram, "send_media_preview", lambda items, caption="": ["NEW_ID"])
    monkeypatch.setattr(draft, "save", lambda d: saved.update(d))
    d = {"id": "t1v", "text": "글", "media": {"kind": "video", "file_id": "OLD", "url": ""}}
    assert draft.apply_edit(d) == ["후킹", "자막"]
    assert d["media"]["file_id"] == "NEW_ID" and d["media"]["edited"]
    assert d["edited_media"] and saved["id"] == "t1v"


def test_apply_edit_album_caption_only_on_first(monkeypatch, tmp_path):
    import draft
    hooks = []
    monkeypatch.setattr(draft.writer, "overlay_hook", lambda text: ["후킹"])
    monkeypatch.setattr(draft.telegram, "download_file", lambda fid: b"img-" + fid.encode())
    monkeypatch.setattr(editor, "edit_photo", lambda data, hook: hooks.append(tuple(hook)) or b"jpg")
    monkeypatch.setattr(draft.telegram, "send_media_preview", lambda items, caption="": ["N1", "N2"])
    monkeypatch.setattr(draft, "path", lambda i, ext: tmp_path / f"{i}.{ext}")
    monkeypatch.setattr(draft, "save", lambda d: None)
    d = {"id": "t2v", "text": "글", "album": [{"type": "photo", "file_id": "A"}, {"type": "photo", "file_id": "B"}]}
    draft.apply_edit(d)
    assert hooks == [("후킹",), ()]
    assert [f["file_id"] for f in d["album"]] == ["N1", "N2"]
    assert (tmp_path / "t2v.png").read_bytes() == b"jpg" and d["has_photo"]
