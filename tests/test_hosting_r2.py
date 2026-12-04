import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import hosting  # noqa: E402


def test_r2_ready_needs_all(monkeypatch):
    for k in ("CF_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_PUBLIC_URL"):
        monkeypatch.setenv(k, "x")
    assert hosting.r2_ready()
    monkeypatch.setenv("R2_PUBLIC_URL", " ")
    assert not hosting.r2_ready()


def test_sigv4_matches_aws_example():
    # AWS 문서 'Example: GET Object'와 같은 계산 방식인지 (region만 auto) — 형식 점검
    now = datetime.datetime(2013, 5, 24, tzinfo=datetime.timezone.utc)
    h = hosting.r2_headers("PUT", "acc.r2.cloudflarestorage.com", "/b/k.png", b"abc", "image/png",
                           "AKIDEXAMPLE", "secret", now=now)
    assert h["x-amz-date"] == "20130524T000000Z"
    assert h["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20130524/auto/s3/aws4_request, "
                                         "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, Signature=")
    assert len(h["authorization"].split("Signature=")[1]) == 64
    assert "host" not in h


def test_upload_uses_r2_first(monkeypatch):
    for k in ("CF_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("R2_PUBLIC_URL", "https://pub-abc.r2.dev/")
    calls = []

    class Resp:
        status_code = 200
        text = ""

    def fake_put(url, data, headers, timeout):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(hosting.requests, "put", fake_put)
    monkeypatch.setattr(hosting, "verify", lambda url, data: True)
    url = hosting.upload_temp(b"\x89PNG....", "a.png")
    assert calls[0].startswith("https://x.r2.cloudflarestorage.com/threads-media/")
    assert url.startswith("https://pub-abc.r2.dev/") and url.endswith("-a.png")
