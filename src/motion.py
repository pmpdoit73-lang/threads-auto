"""고급스러운 모션 그래픽 상품 영상 (한 장면씩 Pillow로 그려 ffmpeg로 묶음).

- 어두운 그라데이션 배경 + 천천히 떠다니는 빛 번짐
- 흰 카드에 올린 상품: 장면마다 오른쪽에서 휙 들어와 살짝 튕기며 멈추고, 둥둥 떠 있음
- 카드 위로 빛줄기가 스윽 지나감 (첫 장면·가격 장면)
- 자막: 금색 띠에 글씨가 톡 커졌다 자리 잡음 (튕김 효과)
- 위쪽 진행 막대, 왼쪽 위 채널 이름, 마지막 장면 가격 도장 + '댓글' 화살표
필요한 것: Pillow, ffmpeg, 한글 폰트 (editor.ensure_tools가 설치)
"""

import io
import math
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

import editor

W, H = editor.VIDEO_SIZE
FPS = 30
SCENE_SECONDS = 1.9     # 목소리가 없을 때 장면 하나 길이 (빠른 편집)
ENTER = 0.35            # 카드가 들어오는 시간
GOLD = (255, 205, 60)
DARK = (14, 18, 32)
BRAND = "살림꿀팁"


def ease_out_back(t, s=1.70158):
    t = min(max(t, 0), 1) - 1
    return t * t * ((s + 1) * t + s) + 1


def ease_out_cubic(t):
    t = min(max(t, 0), 1)
    return 1 - (1 - t) ** 3


def _background():
    """세로 그라데이션 (남색 → 거의 검정)."""
    top, bottom = (28, 36, 64), DARK
    grad = Image.new("RGB", (1, H))
    for y in range(H):
        k = y / (H - 1)
        grad.putpixel((0, y), tuple(int(top[i] * (1 - k) + bottom[i] * k) for i in range(3)))
    return grad.resize((W, H))


def _blob(color, radius):
    pad = radius  # 흐림이 잘려 네모로 보이지 않게 여백을 둠
    size = radius * 2 + pad * 2
    img = Image.new("RGBA", (size, size), color + (0,))
    ImageDraw.Draw(img).ellipse((pad, pad, pad + radius * 2, pad + radius * 2), fill=color + (80,))
    return img.filter(ImageFilter.GaussianBlur(radius // 2))


def _card(product, width=860):
    """둥근 흰 카드 + 그림자에 올린 상품 사진 (RGBA)."""
    img = product.convert("RGB")
    inner = width - 80
    scale = min(inner / img.width, inner / img.height)
    img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    ch = img.height + 80
    card = Image.new("RGBA", (width + 60, ch + 60), (0, 0, 0, 0))
    shadow = Image.new("RGBA", card.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((30, 42, width + 30, ch + 42), radius=48, fill=(0, 0, 0, 150))
    card.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    face = Image.new("RGBA", (width, ch), (0, 0, 0, 0))
    ImageDraw.Draw(face).rounded_rectangle((0, 0, width - 1, ch - 1), radius=48, fill=(255, 255, 255, 255))
    face.paste(img, ((width - img.width) // 2, 40))
    card.alpha_composite(face, (30, 30))
    return card


def _shine(size):
    """비스듬한 빛줄기 (카드 위를 지나감)."""
    w, h = size
    band = Image.new("L", (w * 3, h), 0)
    d = ImageDraw.Draw(band)
    for i in range(60):
        a = int(110 * math.sin(math.pi * i / 60))
        d.line((w + i * 3, 0, w + i * 3, h), fill=a, width=3)
    band = band.rotate(20, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))
    return band


def _caption(text, max_w=960):
    """금색 띠 + 검은 굵은 글씨."""
    size = 88
    while size > 46 and editor._font(size).getlength(text) > max_w - 100:
        size -= 4
    font = editor._font(size)
    tw = font.getlength(text)
    bw, bh = int(tw + 90), int(size * 1.55)
    img = Image.new("RGBA", (bw + 16, bh + 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((10, 12, bw + 10, bh + 12), radius=bh // 2, fill=(0, 0, 0, 120))
    d.rounded_rectangle((0, 0, bw, bh), radius=bh // 2, fill=GOLD + (255,))
    d.text(((bw - tw) / 2, (bh - size * 1.25) / 2), text, font=font, fill=(20, 20, 20))
    return img


def _price_stamp(price):
    font = editor._font(64)
    r = 150
    img = Image.new("RGBA", (r * 2 + 20, r * 2 + 20), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((10, 10, r * 2 + 10, r * 2 + 10), fill=(225, 40, 50, 255), outline=(255, 255, 255, 255), width=8)
    small = editor._font(38)
    d.text((r + 10 - small.getlength("쿠팡가") / 2, r - 70), "쿠팡가", font=small, fill="white")
    d.text((r + 10 - font.getlength(price) / 2, r - 20), price, font=font, fill="white")
    return img


def _brand_chip():
    font = editor._font(40)
    tw = font.getlength(BRAND)
    img = Image.new("RGBA", (int(tw + 60), 70), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, tw + 59, 69), radius=35, fill=(255, 255, 255, 40), outline=(255, 255, 255, 120), width=2)
    d.text((30, 8), BRAND, font=font, fill=(255, 255, 255, 230))
    return img


def _paste_scaled(frame, img, cx, cy, scale, alpha=1.0):
    if scale <= 0.01 or alpha <= 0.01:
        return
    if abs(scale - 1) > 0.005:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.BILINEAR)
    if alpha < 0.99:
        img = img.copy()
        img.putalpha(img.getchannel("A").point(lambda a: int(a * alpha)))
    frame.alpha_composite(img, (int(cx - img.width / 2), int(cy - img.height / 2)))


def render(image_bytes, scenes, price="", durations=None):
    """장면별 프레임을 그려 소리 없는 mp4 바이트로. durations: 장면별 초 (없으면 SCENE_SECONDS)."""
    editor.ensure_tools(video=True)
    durations = durations or [SCENE_SECONDS] * len(scenes)
    total_frames = sum(int(d * FPS) for d in durations)
    bg = _background()
    blobs = [(_blob((90, 120, 255), 380), 0.0), (_blob((255, 170, 60), 300), 2.1)]
    card = _card(Image.open(io.BytesIO(image_bytes)))
    shine = _shine(card.size)
    chip = _brand_chip()
    stamp = _price_stamp(price) if price else None
    caps = [_caption(s["caption"]) for s in scenes]
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp, "motion.mp4")
        ff = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        g = 0  # 전체 프레임 번호
        for si, (scene, dur) in enumerate(zip(scenes, durations)):
            n = int(dur * FPS)
            last = si == len(scenes) - 1
            for f in range(n):
                t, T = f / FPS, g / FPS
                frame = bg.copy().convert("RGBA")
                for blob, phase in blobs:  # 떠다니는 빛 번짐
                    x = W / 2 + 330 * math.sin(T * 0.6 + phase)
                    y = H * 0.45 + 420 * math.cos(T * 0.45 + phase)
                    frame.alpha_composite(blob, (int(x - blob.width / 2), int(y - blob.height / 2)))
                # 카드: 오른쪽에서 휙 들어와 튕기며 멈춤, 장면 끝에서 왼쪽으로 살짝 빠짐
                k = ease_out_back(t / ENTER)
                cx = W / 2 + (1 - k) * W * 0.9
                if not last and t > dur - 0.12:
                    cx -= ease_out_cubic((t - (dur - 0.12)) / 0.12) * W * 0.25
                cy = H * 0.5 + 14 * math.sin(T * 2.2)
                scale = 0.94 + 0.06 * ease_out_cubic(t / 0.5) + 0.015 * t
                _paste_scaled(frame, card, cx, cy, scale)
                if si in (0, len(scenes) - 1) and 0.25 < t < 1.05:  # 빛줄기
                    p = (t - 0.25) / 0.8
                    sw = shine.crop((int((1 - p) * shine.width * 0.66), 0,
                                     int((1 - p) * shine.width * 0.66) + card.width, card.height))
                    sw = sw.resize((int(card.width * scale), int(card.height * scale)))
                    light = Image.new("RGBA", sw.size, (255, 255, 255, 0))
                    light.putalpha(sw)
                    frame.alpha_composite(light, (int(cx - sw.width / 2), int(cy - sw.height / 2)))
                # 자막: 톡 튀어나옴 (위·아래 번갈아)
                cap_y = 330 if si % 2 == 0 else H - 360
                ck = ease_out_back(max(0, t - 0.08) / 0.3, 2.2)
                _paste_scaled(frame, caps[si], W / 2, cap_y, 0.5 + 0.5 * ck, min(1, t / 0.12))
                if last and stamp:  # 가격 도장: 돌면서 쾅
                    sk = ease_out_back(max(0, t - 0.3) / 0.35, 2.5)
                    if sk > 0:
                        st = stamp.rotate(-12 + 30 * (1 - sk), resample=Image.BICUBIC, expand=True)
                        _paste_scaled(frame, st, W * 0.76, H * 0.33, 0.4 + 0.6 * sk)
                if last:  # 아래로 통통 튀는 화살표 (댓글 보라는 뜻)
                    ay = H - 190 + 18 * abs(math.sin(T * 6))
                    ImageDraw.Draw(frame).polygon([(W / 2 - 40, ay - 30), (W / 2 + 40, ay - 30), (W / 2, ay + 20)],
                                                  fill=GOLD + (255,))
                frame.alpha_composite(chip, (48, 120))
                bar = int(W * (g + 1) / total_frames)  # 진행 막대
                ImageDraw.Draw(frame).rectangle((0, 70, bar, 80), fill=GOLD + (255,))
                ff.stdin.write(frame.convert("RGB").tobytes())
                g += 1
        ff.stdin.close()
        err = ff.stderr.read().decode(errors="ignore")
        if ff.wait() != 0 or not out.exists():
            raise RuntimeError(f"모션 영상 만들기 실패: {err[-300:]}")
        return out.read_bytes()
