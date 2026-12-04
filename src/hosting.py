"""사진을 인터넷 주소(URL)로 올린다.

쓰레드 API는 사진 파일을 직접 받지 않고 공개 URL만 받는다.
무료 사진 저장소 몇 곳을 차례로 시도해서, 처음 성공한 곳의 주소를 쓴다.

실행: python src/hosting.py  → 저장소마다 시험 업로드 결과를 보여 줌
"""

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (threads-auto)"}
TIMEOUT = 60


def _mime(filename, data=b""):
    """올릴 때 알려 줄 형식 — 파일 이름보다 실제 내용(매직 바이트)을 먼저 본다."""
    if filename.endswith(".mp4"):
        return "video/mp4"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"   # Cloudflare FLUX는 JPEG로 만든다
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _litterbox(image_bytes, filename):
    resp = requests.post("https://litterbox.catbox.moe/resources/internals/api.php",
                         headers=HEADERS, timeout=TIMEOUT,
                         data={"reqtype": "fileupload", "time": "72h"},
                         files={"fileToUpload": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    return resp.text.strip()


def _uguu(image_bytes, filename):
    resp = requests.post("https://uguu.se/upload", headers=HEADERS, timeout=TIMEOUT,
                         files={"files[]": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    return resp.json()["files"][0]["url"]


def _tmpfiles(image_bytes, filename):
    resp = requests.post("https://tmpfiles.org/api/v1/upload", headers=HEADERS, timeout=TIMEOUT,
                         files={"file": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    url = resp.json()["data"]["url"]
    return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)  # 사진 자체로 바로 가는 주소


HOSTS = [("litterbox", _litterbox), ("uguu", _uguu), ("tmpfiles", _tmpfiles)]


def _real_name(image_bytes, filename):
    """JPEG 내용을 .png 이름으로 올리면 서버·쓰레드가 잘못 알아볼 수 있어 이름을 맞춰 준다."""
    if filename.endswith(".png") and image_bytes[:3] == b"\xff\xd8\xff":
        return filename[:-4] + ".jpg"
    return filename


def _looks_same(head, data):
    """받은 앞부분이 올린 파일의 앞부분과 같은가 (오류 페이지·HTML이 아닌지)."""
    return bool(head) and head[:16] == data[:16]


def verify(url, data):
    """올린 주소를 다시 받아서 진짜 그 파일이 나오는지 확인한다.
    쓰레드는 주소에서 HTML(안내·오류 페이지)이 나오면 'image format is not supported'로 실패한다 (12-04 tmpfiles)."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT, stream=True)
        head = next(resp.iter_content(64), b"")
        resp.close()
        return resp.status_code == 200 and _looks_same(head, data)
    except Exception as e:
        print(f"[hosting] 확인 실패 {url}: {str(e)[:80]}")
        return False


def upload_temp(image_bytes, filename="post.png"):
    filename = _real_name(image_bytes, filename)
    errors = []
    for name, upload in HOSTS:
        try:
            url = upload(image_bytes, filename)
            if not url.startswith("https://"):
                errors.append(f"{name}: {url[:100]}")
            elif not verify(url, image_bytes):
                errors.append(f"{name}: 주소에서 파일이 안 나옴 ({url})")
            else:
                print(f"[hosting] {name} 업로드 성공: {url}")
                return url
        except Exception as e:
            errors.append(f"{name}: {str(e)[:100]}")
        print(f"[hosting] {errors[-1]}")
    raise RuntimeError("사진·영상 업로드 실패 (" + " / ".join(errors) + ")")


if __name__ == "__main__":
    import base64
    # 1x1 픽셀 PNG
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    for name, upload in HOSTS:
        try:
            print(name, "→", upload(png, "test.png"))
        except Exception as e:
            print(name, "실패:", e)
