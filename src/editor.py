"""gil이 봇으로 보낸 사진·영상 재편집: 세로 화면 맞추기, 길이 줄이기, 후킹 자막, 색감 보정.

- 내 글·직접 찍은 것·원작자에게 허락받은 미디어에만 쓴다 (남의 글 자동 다운로드는 만들지 않음).
- 좌우 뒤집기·워터마크 지우기 같은 '출처 숨기기' 편집은 일부러 넣지 않는다.
- 필요한 프로그램: ffmpeg(영상), Pillow(사진), 한글 폰트(Noto Sans CJK). 없으면 처음 쓸 때 자동 설치.
"""

import io
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

VIDEO_SIZE = (1080, 1920)  # 9:16 세로 영상
PHOTO_SIZE = (1080, 1350)  # 4:5 세로 사진 (쓰레드 피드에서 가장 크게 보임)
MAX_SECONDS = 60           # 영상은 앞에서 이만큼만 씀 (2Mbps 상한이라 텔레그램 20MB 안에 들어감)
HOOK_SECONDS = 4           # 영상 첫 장면에 후킹 자막을 보여 주는 시간
CAPTION_TOP = 150          # 자막 위치 (위에서 px)

FONT_CANDIDATES = [
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 1),  # index 1 = 한국어(KR)
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc", 1),
    ("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf", 0),
]


# ---------- 준비물 ----------

def _install(*packages):
    print(f"[editor] {packages} 설치 중 (처음 한 번, 1분쯤)")
    sudo = ["sudo", "-n"] if shutil.which("sudo") else []
    subprocess.run(sudo + ["apt-get", "update", "-q"], check=False, capture_output=True)
    subprocess.run(sudo + ["apt-get", "install", "-y", "-q", *packages], check=False, capture_output=True)


def _font_path():
    for path, index in FONT_CANDIDATES:
        if Path(path).exists():
            return path, index
    return None


def ensure_tools(video=False):
    missing = []
    if not _font_path():
        missing.append("fonts-noto-cjk")
    if video and not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if missing:
        _install(*missing)
    if not _font_path():
        raise RuntimeError("한글 폰트를 설치하지 못했어요")
    if video and not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg를 설치하지 못했어요")


def _font(size):
    path, index = _font_path()
    return ImageFont.truetype(path, size, index=index)


# ---------- 후킹 자막 ----------

def caption_image(lines, width, max_size=86):
    """흰 글씨 + 검은 테두리 자막 (투명 배경 PNG). 긴 줄은 글씨를 줄여서 폭 안에 맞춘다."""
    lines = [x.strip() for x in lines if x and x.strip()][:2]
    if not lines:
        return None
    size = max_size
    while size > 40:
        font = _font(size)
        if all(font.getlength(x) <= width * 0.88 for x in lines):
            break
        size -= 4
    font = _font(size)
    stroke = max(4, size // 12)
    line_h = int(size * 1.3)
    img = Image.new("RGBA", (width, line_h * len(lines) + stroke * 2 + 10), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for i, text in enumerate(lines):
        w = font.getlength(text)
        draw.text(((width - w) / 2, stroke + i * line_h), text, font=font, fill="white",
                  stroke_width=stroke, stroke_fill="black")
    return img


# ---------- 사진 ----------

def _fit_on_blur(img, size):
    """원본을 자르지 않고 가운데 두고, 빈 곳은 같은 사진을 흐리게 깔아 채운다."""
    w, h = size
    bg = img.copy()
    scale = max(w / bg.width, h / bg.height)
    bg = bg.resize((round(bg.width * scale), round(bg.height * scale)), Image.LANCZOS)
    left, top = (bg.width - w) // 2, (bg.height - h) // 2
    bg = bg.crop((left, top, left + w, top + h)).filter(ImageFilter.GaussianBlur(30))
    bg = ImageEnhance.Brightness(bg).enhance(0.85)
    fg = img.copy()
    fg.thumbnail(size, Image.LANCZOS)
    if fg.width < w * 0.98 or fg.height < h * 0.98:  # 작은 사진도 화면 쪽으로 키움
        scale = min(w / fg.width, h / fg.height)
        fg = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    bg.paste(fg, ((w - fg.width) // 2, (h - fg.height) // 2))
    return bg


def _color(img):
    img = ImageEnhance.Contrast(img).enhance(1.05)
    img = ImageEnhance.Color(img).enhance(1.12)
    return ImageEnhance.Sharpness(img).enhance(1.1)


def edit_photo(data, hook_lines=()):
    """사진 → 4:5 세로, 색감 보정, (있으면) 위쪽 후킹 자막. JPEG 바이트를 돌려준다."""
    ensure_tools()
    img = Image.open(io.BytesIO(data)).convert("RGB")
    out = _fit_on_blur(_color(img), PHOTO_SIZE)
    cap = caption_image(hook_lines, PHOTO_SIZE[0]) if hook_lines else None
    if cap:
        out.paste(cap, (0, CAPTION_TOP - 60), cap)
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=92)
    return buf.getvalue()


# ---------- 영상 ----------

def _duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=60)
        return float(out.stdout.strip())
    except (ValueError, subprocess.SubprocessError, FileNotFoundError):
        return MAX_SECONDS


def edit_video(data, hook_lines=(), max_seconds=MAX_SECONDS):
    """영상 → 9:16 세로(빈 곳은 흐린 배경), 앞 max_seconds초, 색감 보정, 첫 장면 후킹 자막. mp4 바이트."""
    ensure_tools(video=True)
    w, h = VIDEO_SIZE
    with tempfile.TemporaryDirectory() as tmp:
        src, dst, cap_png = Path(tmp, "in.mp4"), Path(tmp, "out.mp4"), Path(tmp, "cap.png")
        src.write_bytes(data)
        seconds = min(_duration(src), max_seconds)
        base = (f"[0:v]split=2[a][b];"
                f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:2,"
                f"eq=brightness=-0.06[bg];"
                f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease,eq=contrast=1.05:saturation=1.12[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
        cap = caption_image(hook_lines, w) if hook_lines else None
        inputs = ["-i", str(src)]
        if cap:
            cap.save(cap_png)
            inputs += ["-loop", "1", "-i", str(cap_png)]
            graph = (f"{base}[v0];[v0][1:v]overlay=0:{CAPTION_TOP}:"
                     f"enable='lt(t,{HOOK_SECONDS})':shortest=1,format=yuv420p[v]")
        else:
            graph = f"{base},format=yuv420p[v]"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", graph,
               "-map", "[v]", "-map", "0:a?", "-t", f"{seconds:.2f}",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-maxrate", "2000k", "-bufsize", "4000k", "-r", "30",
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode != 0 or not dst.exists():
            raise RuntimeError(f"영상 편집 실패: {result.stderr[-300:]}")
        return dst.read_bytes()
