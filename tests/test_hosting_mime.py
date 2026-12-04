"""임시 사진 저장소에 올릴 때 형식을 맞게 알려 주는지 (Cloudflare FLUX는 JPEG로 준다)."""

import hosting

JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png"


def test_mime_is_sniffed_from_bytes():
    assert hosting._mime("1234.png", PNG) == "image/png"
    assert hosting._mime("1234.png", JPEG) == "image/jpeg"   # .png 이름이어도 내용이 JPEG
    assert hosting._mime("1234.mp4", b"....ftyp") == "video/mp4"


def test_upload_name_is_fixed_for_jpeg():
    assert hosting._real_name(JPEG, "20261201-1401.png") == "20261201-1401.jpg"
    assert hosting._real_name(PNG, "20261201-1401.png") == "20261201-1401.png"
    assert hosting._real_name(b"....ftyp", "clip.mp4") == "clip.mp4"


def test_upload_temp_sends_jpeg_name_and_type(monkeypatch):
    sent = {}

    def fake_upload(image_bytes, filename):
        sent["filename"] = filename
        sent["mime"] = hosting._mime(filename, image_bytes)
        return "https://files.test/abc.jpg"

    monkeypatch.setattr(hosting, "HOSTS", [("fake", fake_upload)])
    monkeypatch.setattr(hosting, "verify", lambda url, data: True)
    url = hosting.upload_temp(JPEG, "20261201-1401.png")

    assert url == "https://files.test/abc.jpg"
    assert sent == {"filename": "20261201-1401.jpg", "mime": "image/jpeg"}


def test_upload_temp_falls_through_and_raises(monkeypatch):
    def broken(image_bytes, filename):
        raise RuntimeError("boom")

    monkeypatch.setattr(hosting, "HOSTS", [("fake", broken)])
    try:
        hosting.upload_temp(PNG, "x.png")
    except RuntimeError as e:
        assert "업로드 실패" in str(e)
    else:
        raise AssertionError("실패해야 하는데 성공으로 끝났다")


def test_upload_skips_host_that_serves_a_page(monkeypatch):
    monkeypatch.setattr(hosting, "HOSTS", [("html", lambda d, f: "https://bad/x.jpg"),
                                           ("good", lambda d, f: "https://good/x.jpg")])
    monkeypatch.setattr(hosting, "verify", lambda url, data: url.startswith("https://good"))
    assert hosting.upload_temp(JPEG, "a.png") == "https://good/x.jpg"


def test_looks_same_rejects_html():
    assert hosting._looks_same(JPEG[:64], JPEG)
    assert not hosting._looks_same(b"<!DOCTYPE html><html>", JPEG)
