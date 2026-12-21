"""Claude API로 보내는 사진 사본을 줄인다.

Anthropic API는 base64 이미지가 10MB를 넘으면 400 오류를 낸다.
(2026-12-21 실제 오류: 쿠팡 상품 사진 11,575,620 bytes → image exceeds 10 MB maximum)

검수·분석용으로 보내는 사본만 1280px·3.5MB 이하 JPEG로 줄이고,
게시용 원본(R2 업로드)은 건드리지 않는다.
"""

import base64
import io

from PIL import Image, ImageOps

MAX_SIDE = 1280          # 긴 변 최대 길이(px). 검수·분석에는 이 정도면 충분
MAX_BYTES = 3_500_000    # 원본 바이트 기준. base64로 바꾸면 약 4.67MB (한도 10MB의 절반 아래)
MAX_B64_BYTES = 5_000_000  # base64 문자열 목표 상한
QUALITIES = (88, 82, 76, 70, 64, 58, 52, 46)
MIN_SIDE = 320


def _detect_media_type(data):
    head = data[:12]
    if head[:4] == b"\x89PNG":
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:3] == b"GIF":
        return "image/gif"
    return "image/jpeg"


def _to_rgb(img):
    """JPEG로 저장할 수 있게 RGB로 바꾼다. 투명한 곳은 흰색으로 채운다."""
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB")


def _encode_jpeg(img, quality):
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


def shrink_for_api(data, max_side=MAX_SIDE, max_bytes=MAX_BYTES):
    """API로 보낼 사진 사본을 JPEG로 줄여 돌려준다.

    - EXIF 회전을 바로잡고, 긴 변을 max_side 이하로 줄인다.
    - RGB 변환 후 JPEG 품질을 낮춰 가며 max_bytes 이하로 맞춘다.
      그래도 크면 해상도를 더 줄여 다시 시도한다.
    - base64로 바꾼 길이도 MAX_B64_BYTES 이하가 되게 한다.
    - 이미지로 읽을 수 없는 입력은 원본 그대로 돌려준다(기존 동작 유지).
    """
    if not data:
        return data
    try:
        with Image.open(io.BytesIO(data)) as src:
            src.load()
            img = ImageOps.exif_transpose(src)
            img = _to_rgb(img)
    except Exception:
        return data

    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.LANCZOS)

    # 원본 바이트 한도와 base64 한도를 함께 지킨다 (base64는 원본의 약 4/3배).
    limit = min(max_bytes, (MAX_B64_BYTES // 4) * 3)
    while True:
        for q in QUALITIES:
            out = _encode_jpeg(img, q)
            if len(out) <= limit:
                return out
        w, h = img.size
        if max(w, h) <= MIN_SIDE:
            return out  # 더 줄일 수 없으면 마지막 결과라도 돌려준다
        img = img.resize((max(1, int(w * 0.8)), max(1, int(h * 0.8))), Image.LANCZOS)


def image_block(data, max_side=MAX_SIDE, max_bytes=MAX_BYTES):
    """Claude messages의 image content 블록. 원본은 그대로 두고 줄인 사본으로 만든다."""
    small = shrink_for_api(data, max_side=max_side, max_bytes=max_bytes)
    media = "image/jpeg" if small[:3] == b"\xff\xd8\xff" else _detect_media_type(small)
    return {"type": "image", "source": {"type": "base64", "media_type": media,
                                        "data": base64.b64encode(small).decode()}}
