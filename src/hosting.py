"""사진을 인터넷 주소(URL)로 올린다.

쓰레드 API는 사진 파일을 직접 받지 않고 공개 URL만 받는다.
무료 사진 저장소 몇 곳을 차례로 시도해서, 처음 성공한 곳의 주소를 쓴다.

실행: python src/hosting.py  → 저장소마다 시험 업로드 결과를 보여 줌
"""

import datetime
import hashlib
import hmac
import os
import time
import urllib.parse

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


def _catbox(image_bytes, filename):
    """catbox.moe 영구 저장 (litterbox와 같은 곳의 다른 서버, 익명 업로드)."""
    resp = requests.post("https://catbox.moe/user/api.php", headers=HEADERS, timeout=TIMEOUT,
                         data={"reqtype": "fileupload"},
                         files={"fileToUpload": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    return resp.text.strip()


def _0x0(image_bytes, filename):
    """0x0.st 임시 저장 (용량에 따라 30일~1년 보관)."""
    resp = requests.post("https://0x0.st", headers={"User-Agent": "threads-auto/1.0"}, timeout=TIMEOUT,
                         files={"file": (filename, image_bytes, _mime(filename, image_bytes))})
    resp.raise_for_status()
    return resp.text.strip()


def _simple_form(url):
    """curl -F file=@... 방식으로 받는 0x0 계열 저장소 (x0.at, envs.sh). 응답 = 파일 주소."""
    def upload(image_bytes, filename):
        resp = requests.post(url, headers={"User-Agent": "curl/8.5.0"}, timeout=TIMEOUT,
                             files={"file": (filename, image_bytes, _mime(filename, image_bytes))})
        resp.raise_for_status()
        return resp.text.strip()
    return upload


# ── Cloudflare R2 (gil 전용 저장소, 12-04) ─────────────────────────────
# 무료 임시 저장소가 모두 막혀서 만든 우리 전용 저장소. 시크릿이 있으면 맨 먼저 쓴다.
#   CF_ACCOUNT_ID        클라우드플레어 계정 ID (이미 있음)
#   R2_ACCESS_KEY_ID     R2 API 토큰의 Access Key ID
#   R2_SECRET_ACCESS_KEY R2 API 토큰의 Secret Access Key
#   R2_PUBLIC_URL        버킷 공개 주소 (예: https://pub-xxxx.r2.dev)
#   R2_BUCKET            버킷 이름 (없으면 threads-media)
R2_DEFAULT_BUCKET = "threads-media"


def r2_ready():
    return all(os.environ.get(k, "").strip() for k in
               ("CF_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_PUBLIC_URL"))


def _sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def r2_headers(method, host, path, body, content_type, access_key, secret_key, now=None):
    """S3 방식(AWS SigV4) 서명 헤더 — boto3 없이 requests만으로 올리려고 직접 만든다."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"content-type": content_type, "host": host,
               "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, path, "",
                           "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                           signed, payload_hash])
    scope = f"{day}/auto/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(("AWS4" + secret_key).encode(), day)
    for part in ("auto", "s3", "aws4_request"):
        k = _sign(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                                f"SignedHeaders={signed}, Signature={signature}")
    del headers["host"]  # requests가 알아서 넣는다
    return headers


def _r2(image_bytes, filename):
    account = os.environ["CF_ACCOUNT_ID"].strip()
    bucket = os.environ.get("R2_BUCKET", "").strip() or R2_DEFAULT_BUCKET
    key = f"{time.strftime('%Y%m')}/{int(time.time())}-{filename}"
    path = "/" + bucket + "/" + urllib.parse.quote(key)
    host = f"{account}.r2.cloudflarestorage.com"
    headers = r2_headers("PUT", host, path, image_bytes, _mime(filename, image_bytes),
                         os.environ["R2_ACCESS_KEY_ID"].strip(),
                         os.environ["R2_SECRET_ACCESS_KEY"].strip())
    resp = requests.put(f"https://{host}{path}", data=image_bytes, headers=headers, timeout=TIMEOUT)
    if resp.status_code >= 300:
        raise RuntimeError(f"R2 {resp.status_code}: {resp.text[:150]}")
    return os.environ["R2_PUBLIC_URL"].strip().rstrip("/") + "/" + urllib.parse.quote(key)


# 12-04: litterbox 500·uguu 접속 안 됨·tmpfiles는 파일 대신 페이지를 줘서 게시 실패 → 저장소를 늘림.
# 올린 뒤 verify로 진짜 파일이 나오는지 확인하니, 안 되는 곳은 저절로 건너뜀
HOSTS = [("litterbox", _litterbox), ("x0.at", _simple_form("https://x0.at/")),
         ("envs.sh", _simple_form("https://envs.sh/")), ("catbox", _catbox), ("0x0", _0x0),
         ("uguu", _uguu), ("tmpfiles", _tmpfiles)]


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


class UploadFailed(RuntimeError):
    """모든 저장소에 올리기 실패 — poll이 이걸 보고 '글만 게시'로 넘어간다."""


def upload_temp(image_bytes, filename="post.png"):
    filename = _real_name(image_bytes, filename)
    errors = []
    hosts = ([("r2", _r2)] if r2_ready() else []) + HOSTS
    for name, upload in hosts:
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
    raise UploadFailed("사진·영상 업로드 실패 (" + " / ".join(errors) + ")")


if __name__ == "__main__":
    import base64
    # 1x1 픽셀 PNG
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    for name, upload in HOSTS:
        try:
            print(name, "→", upload(png, "test.png"))
        except Exception as e:
            print(name, "실패:", e)
