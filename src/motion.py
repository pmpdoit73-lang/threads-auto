"""고급스러운 모션 그래픽 상품 영상 (한 장면씩 Pillow로 그려 ffmpeg로 묶음).

장면마다 다른 사진을 쓴다 (상품 사진 1장 + 장면에 맞는 생활 사진).
- 배경: 그 장면 사진을 크게 흐리고 어둡게 깔아 천천히 흐름, 장면이 바뀌면 부드럽게 겹쳐 바뀜
- 가운데 사진 카드: 둥근 모서리·얇은 테두리·그림자, 안에서 천천히 확대·이동 (켄 번스)
  상품 장면은 흰 카드 위에 상품 + 빛줄기
- 자막: 작은 금색 라벨 → 금색 선이 그어지고 → 단어가 하나씩 아래에서 떠오름 (핵심 단어는 금색)
- 위쪽 이야기 진행 막대(장면 수만큼), 채널 이름·장면 번호, 마지막 장면엔 '댓글' 안내
- 장면이 바뀔 때 따뜻한 빛 번짐이 스치고, 카드는 살짝 커지며 사라졌다가 새 카드가 떠오름
필요한 것: Pillow, ffmpeg, 한글 폰트 (editor.ensure_tools가 설치)
"""

import io
import math
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import editor

W, H = editor.VIDEO_SIZE
FPS = 30
SCENE_SECONDS = 2.2     # 목소리가 없을 때 장면 하나 길이
FADE_IN = 0.45          # 새 장면이 떠오르는 시간
FADE_OUT = 0.22         # 장면이 빠지는 시간
GOLD = (232, 196, 120)  # 차분한 샴페인 금색
WHITE = (255, 255, 255)
CARD = 900              # 사진 카드 한 변
CARD_Y = 760            # 카드 가운데 y
TEXT_Y = 1265           # 자막 시작 y
BRAND = "살림꿀팁"


# ---------- 움직임 곡선 ----------

def ease_out_back(t, s=1.70158):
    t = min(max(t, 0), 1) - 1
    return t * t * ((s + 1) * t + s) + 1


def ease_out_cubic(t):
    t = min(max(t, 0), 1)
    return 1 - (1 - t) ** 3


def ease_in_out(t):
    t = min(max(t, 0), 1)
    return t * t * (3 - 2 * t)


# ---------- 글꼴 ----------

def _regular(size):
    """얇은 글씨 (라벨·안내). 없으면 굵은 글씨로."""
    bold = editor._font_path()
    for path in (bold[0].replace("Bold", "Regular"), bold[0].replace("Bold", "Medium")):
        if Path(path).exists():
            return ImageFont.truetype(path, size, index=bold[1])
    return editor._font(size)


def _spaced(draw, xy, text, font, fill, spacing):
    """글자 사이를 띄워 쓰기 (고급스러운 라벨용). 쓴 너비를 돌려줌."""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += font.getlength(ch) + spacing
    return x - xy[0] - spacing


def _spaced_width(text, font, spacing):
    return sum(font.getlength(c) for c in text) + spacing * (len(text) - 1)


# ---------- 미리 그려 두는 것들 ----------

def _cover(img, size):
    return ImageOps.fit(img.convert("RGB"), size, Image.LANCZOS)


def _backdrop(img):
    """장면 사진을 크게 흐리고 어둡게 → 배경 (움직일 여유를 두고 크게)."""
    big = _cover(img, (int(W * 1.12), int(H * 1.12)))
    small = big.resize((big.width // 8, big.height // 8), Image.BILINEAR).filter(ImageFilter.GaussianBlur(6))
    big = small.resize(big.size, Image.BICUBIC)
    big = ImageEnhance.Brightness(big).enhance(0.42)
    return ImageEnhance.Color(big).enhance(0.8)


def _vignette():
    """가장자리를 어둡게 + 아래쪽 글씨 자리를 더 어둡게."""
    w, h = W // 4, H // 4
    v = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(v)
    for i in range(60):  # 가장자리
        k = i / 60
        d.rectangle((int(k * w / 4), int(k * h / 4), w - int(k * w / 4), h - int(k * h / 4)),
                    outline=int(150 * (1 - k) ** 2))
    bottom = Image.new("L", (1, h), 0)  # 아래쪽 글씨 자리
    for y in range(h):
        bottom.putpixel((0, y), int(175 * max(0, (y - h * 0.58) / (h * 0.42))))
    v = ImageChops.lighter(v, bottom.resize((w, h)))
    v = v.resize((W, H), Image.BICUBIC).filter(ImageFilter.GaussianBlur(10))
    layer = Image.new("RGBA", (W, H), (6, 8, 14, 0))
    layer.putalpha(v)
    return layer


def _round_mask(size, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return m


def _shadow(size, radius):
    pad = 70
    s = Image.new("RGBA", (size[0] + pad * 2, size[1] + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(s).rounded_rectangle((pad, pad + 26, pad + size[0], pad + size[1] + 26), radius=radius,
                                        fill=(0, 0, 0, 170))
    return s.filter(ImageFilter.GaussianBlur(28)), pad


def _border(size, radius):
    b = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(b).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius,
                                        outline=(255, 255, 255, 70), width=3)
    return b


def _product_face(img):
    """흰 카드 위에 상품 (잘리지 않게 안쪽 여백)."""
    face = Image.new("RGB", (CARD, CARD), (250, 249, 246))
    pic = img.convert("RGB")
    inner = CARD - 140
    k = min(inner / pic.width, inner / pic.height)
    pic = pic.resize((max(1, int(pic.width * k)), max(1, int(pic.height * k))), Image.LANCZOS)
    face.paste(pic, ((CARD - pic.width) // 2, (CARD - pic.height) // 2))
    return face


def _shine():
    """비스듬한 빛줄기 (상품 카드 위를 지나감)."""
    band = Image.new("L", (CARD * 3, CARD), 0)
    d = ImageDraw.Draw(band)
    for i in range(70):
        d.line((CARD + i * 3, 0, CARD + i * 3, CARD), fill=int(95 * math.sin(math.pi * i / 70)), width=3)
    return band.rotate(18, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(8))


def _glow(color, radius, alpha=90):
    pad = radius
    size = radius * 2 + pad * 2
    img = Image.new("RGBA", (size, size), color + (0,))
    ImageDraw.Draw(img).ellipse((pad, pad, pad + radius * 2, pad + radius * 2), fill=color + (alpha,))
    return img.filter(ImageFilter.GaussianBlur(radius // 2))


ONE_LINE_MIN = 84   # 이 크기 이상으로 한 줄에 들어가면 한 줄
MAX_TEXT_W = W - 150


def _wrap(caption):
    """(줄 목록[단어 목록], 글씨 크기). 두 줄은 두 줄 길이가 가장 비슷해지는 띄어쓰기에서 나눈다."""
    words = caption.split() or [caption]
    for size in range(104, ONE_LINE_MIN - 1, -4):
        if editor._font(size).getlength(" ".join(words)) <= MAX_TEXT_W:
            return [words], size
    ref = editor._font(100)
    if len(words) > 1:
        best = min(range(1, len(words)), key=lambda i: max(ref.getlength(" ".join(words[:i])),
                                                           ref.getlength(" ".join(words[i:]))))
        lines = [words[:best], words[best:]]
    else:  # 띄어쓰기가 없는 긴 말은 가운데에서
        mid = len(words[0]) // 2
        lines = [[words[0][:mid]], [words[0][mid:]]]
    for size in range(100, 46, -4):
        f = editor._font(size)
        if all(f.getlength(" ".join(l)) <= MAX_TEXT_W for l in lines):
            return lines, size
    return lines, 46


class Scene:
    """장면 하나에 필요한 그림을 미리 다 만들어 둔다."""

    def __init__(self, image, scene, index, count, product):
        self.product = product
        self.bg = _backdrop(image)
        if product:
            self.face = _product_face(image)
            self.zoom_src = None
        else:  # 켄 번스: 카드보다 크게 잘라 두고 그 안에서 천천히 움직임
            self.zoom_src = _cover(image, (int(CARD * 1.14), int(CARD * 1.14)))
            self.face = None
        self.drift = (1, -1)[index % 2]  # 장면마다 움직이는 방향을 바꿈
        self.label = "MORE TIP" if index == count - 1 and count > 1 else f"POINT {index + 1:02d}"
        self.words = self._layout(scene["caption"], scene.get("highlight", ""))

    @staticmethod
    def _layout(caption, highlight):
        """단어를 줄에 배치: [(이미지, x, y)].
        한 줄에 크게 들어가면 한 줄, 아니면 띄어쓰기 기준으로 길이가 고른 두 줄 (단어 중간은 안 끊음)."""
        lines, size = _wrap(caption)
        font = editor._font(size)
        hl = (highlight or "").strip()
        placed = []
        line_h = int(size * 1.32)
        for li, line in enumerate(lines):
            total = font.getlength(" ".join(line))
            x = (W - total) / 2
            for w in line:
                ww = font.getlength(w)
                gold = bool(hl) and (w in hl.split() or (len(hl) > 1 and hl in w))
                img = Image.new("RGBA", (int(ww + 20), int(size * 1.5)), (0, 0, 0, 0))
                dr = ImageDraw.Draw(img)
                dr.text((10, 4), w, font=font, fill=(0, 0, 0, 120))  # 아주 옅은 그림자
                dr.text((8, 0), w, font=font, fill=GOLD + (255,) if gold else WHITE + (255,))
                placed.append((img, int(x) - 8, TEXT_Y + 90 + li * line_h))
                x += ww + font.getlength(" ")
        return placed


def _faded(img, alpha):
    if alpha >= 0.99:
        return img
    img = img.copy()
    img.putalpha(img.getchannel("A").point(lambda a: int(a * alpha)))
    return img


def _card_image(sc, t, dur, mask, border):
    """그 순간의 카드 그림 (RGBA, CARD×CARD)."""
    if sc.product:
        face = sc.face.copy()
    else:  # 천천히 확대하며 옆으로 흐름
        p = min(t / max(dur, 0.1), 1)
        src = sc.zoom_src
        win = int(src.width / (1.0 + 0.10 * p) * 0.88)
        win = max(CARD // 2, min(win, src.width))
        free = src.width - win
        x = int(free / 2 + sc.drift * free * 0.35 * (p - 0.5))
        y = int(free / 2 - free * 0.2 * (p - 0.5))
        face = src.crop((x, y, x + win, y + win)).resize((CARD, CARD), Image.BILINEAR)
    face = face.convert("RGBA")
    face.putalpha(mask)
    face.alpha_composite(border)
    return face


def render(images, scenes, price="", durations=None):
    """장면별 프레임을 그려 소리 없는 mp4 바이트로.

    images: 장면마다 사진 바이트 목록 (바이트 하나면 모든 장면에 같은 사진).
    scenes: [{"caption", "highlight"?, "_kind": "product"|"photo"}]. durations: 장면별 초.
    """
    editor.ensure_tools(video=True)
    if isinstance(images, (bytes, bytearray)):
        images = [images] * len(scenes)
    durations = durations or [SCENE_SECONDS] * len(scenes)
    n_scenes = len(scenes)
    pics = [Image.open(io.BytesIO(b)) for b in images]
    single = len({bytes(b) for b in images}) == 1
    built = [Scene(pics[i], s, i, n_scenes, s.get("_kind", "product" if single else "photo") == "product")
             for i, s in enumerate(scenes)]
    vignette = _vignette()
    mask = _round_mask((CARD, CARD), 44)
    border = _border((CARD, CARD), 44)
    shadow, spad = _shadow((CARD, CARD), 44)
    shine = _shine()
    leak = _glow((255, 190, 120), 520, 110)
    label_font, small = _regular(34), _regular(36)
    brand_font = editor._font(38)
    total_frames = sum(int(d * FPS) for d in durations)
    starts = [sum(int(d * FPS) for d in durations[:i]) for i in range(n_scenes)]

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp, "motion.mp4")
        ff = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        g = 0
        for si, (sc, dur) in enumerate(zip(built, durations)):
            n = int(dur * FPS)
            last = si == n_scenes - 1
            for f in range(n):
                t, T = f / FPS, g / FPS
                # 배경: 천천히 흐르고, 장면 시작에 이전 배경에서 부드럽게 바뀜
                def bg_at(s):
                    ox = int((s.bg.width - W) / 2 + s.drift * 40 * math.sin(T * 0.35))
                    oy = int((s.bg.height - H) / 2 + 30 * math.cos(T * 0.3))
                    return s.bg.crop((ox, oy, ox + W, oy + H))
                frame = bg_at(sc)
                if si > 0 and t < FADE_IN:
                    frame = Image.blend(bg_at(built[si - 1]), frame, ease_in_out(t / FADE_IN))
                frame = frame.convert("RGBA")
                frame.alpha_composite(vignette)

                # 사진 카드: 아래에서 떠오르며 나타나고, 끝에서 살짝 커지며 사라짐
                k_in = ease_out_cubic(t / FADE_IN)
                k_out = ease_in_out((t - (dur - FADE_OUT)) / FADE_OUT) if not last and t > dur - FADE_OUT else 0
                alpha = k_in * (1 - k_out)
                scale = 0.93 + 0.07 * k_in + 0.05 * k_out
                cy = CARD_Y + 60 * (1 - k_in) + 6 * math.sin(T * 1.6)
                card = _card_image(sc, t, dur, mask, border)
                if sc.product and 0.35 < t < 1.35:  # 상품 카드 위로 빛줄기
                    p = (t - 0.35) / 1.0
                    off = int((1 - p) * shine.width * 0.66)
                    light = Image.new("RGBA", (CARD, CARD), (255, 255, 255, 0))
                    band = shine.crop((off, 0, off + CARD, CARD))
                    light.putalpha(Image.composite(band, Image.new("L", (CARD, CARD), 0), mask))
                    card.alpha_composite(light)
                sh = shadow
                if abs(scale - 1) > 0.004:
                    card = card.resize((int(CARD * scale), int(CARD * scale)), Image.BILINEAR)
                    sh = shadow.resize((int(shadow.width * scale), int(shadow.height * scale)), Image.BILINEAR)
                sh, card = _faded(sh, alpha), _faded(card, alpha)
                frame.alpha_composite(sh, (int(W / 2 - sh.width / 2), int(cy - sh.height / 2)))
                frame.alpha_composite(card, (int(W / 2 - card.width / 2), int(cy - card.height / 2)))

                d = ImageDraw.Draw(frame)
                text_alpha = 1 - (ease_in_out((t - (dur - FADE_OUT)) / FADE_OUT) if not last and t > dur - FADE_OUT else 0)
                # 라벨 + 금색 선
                la = min(1, max(0, (t - 0.1) / 0.3)) * text_alpha
                lw = _spaced_width(sc.label, label_font, 6)
                if la > 0:
                    layer = Image.new("RGBA", (int(lw) + 4, 50), (0, 0, 0, 0))
                    _spaced(ImageDraw.Draw(layer), (0, 0), sc.label, label_font, GOLD + (255,), 6)
                    frame.alpha_composite(_faded(layer, la), (int(W / 2 - lw / 2), TEXT_Y - 8))
                line_k = ease_out_cubic((t - 0.2) / 0.5) * text_alpha
                if line_k > 0:
                    half = 70 * line_k
                    d.line((W / 2 - half, TEXT_Y + 58, W / 2 + half, TEXT_Y + 58),
                           fill=GOLD + (int(255 * text_alpha),), width=3)
                # 단어가 하나씩 떠오름
                for wi, (img, x, y) in enumerate(sc.words):
                    k = ease_out_cubic((t - 0.28 - wi * 0.07) / 0.38)
                    if k > 0:
                        frame.alpha_composite(_faded(img, k * text_alpha), (x, int(y + 34 * (1 - k))))
                if price and sc.product:  # 가격 (PRICE_IN_VIDEO일 때만 들어옴)
                    pk = ease_out_back((t - 0.5) / 0.4)
                    if pk > 0:
                        ptxt = f"쿠팡가 {price}"
                        pw = small.getlength(ptxt) + 60
                        px, py = W / 2 + CARD / 2 - pw - 30, CARD_Y - CARD / 2 + 30
                        d.rounded_rectangle((px, py, px + pw, py + 70), radius=35, fill=(20, 22, 30, int(220 * pk)))
                        d.text((px + 30, py + 12), ptxt, font=small, fill=GOLD + (int(255 * pk),))
                if last:  # 댓글 안내 + 아래로 움직이는 화살표
                    ck = ease_out_cubic((t - 0.6) / 0.5)
                    if ck > 0:
                        msg = "자세한 정보는 댓글에서"
                        mw = small.getlength(msg) + 90
                        bx, by = W / 2 - mw / 2, H - 250 + 20 * (1 - ck)
                        d.rounded_rectangle((bx, by, bx + mw, by + 84), radius=42,
                                            outline=GOLD + (int(255 * ck),), width=3, fill=(10, 12, 20, int(150 * ck)))
                        d.text((bx + 45, by + 17), msg, font=small, fill=WHITE + (int(255 * ck),))
                        ay = by + 108 + 10 * abs(math.sin(T * 4))
                        d.line((W / 2 - 22, ay, W / 2, ay + 20, W / 2 + 22, ay), fill=GOLD + (int(255 * ck),),
                               width=5, joint="curve")

                # 장면이 바뀔 때 따뜻한 빛 번짐이 스침
                if si > 0 and t < 0.7:
                    p = t / 0.7
                    lk = math.sin(math.pi * p)
                    frame.alpha_composite(_faded(leak, 0.7 * lk),
                                          (int(-leak.width / 2 + p * W * 1.2), int(CARD_Y - leak.height / 2 - 200)))

                # 위쪽: 이야기 진행 막대 + 채널 이름 + 장면 번호
                seg_gap, left = 10, 48
                seg_w = (W - left * 2 - seg_gap * (n_scenes - 1)) / n_scenes
                for i in range(n_scenes):
                    x0 = left + i * (seg_w + seg_gap)
                    d.rounded_rectangle((x0, 64, x0 + seg_w, 70), radius=3, fill=(255, 255, 255, 70))
                    fill = 1 if i < si else (f + 1) / n if i == si else 0
                    if fill > 0:
                        d.rounded_rectangle((x0, 64, x0 + max(6, seg_w * fill), 70), radius=3, fill=WHITE + (235,))
                d.ellipse((left, 112, left + 16, 128), fill=GOLD + (255,))
                d.text((left + 30, 96), BRAND, font=brand_font, fill=WHITE + (235,))
                num = f"{si + 1:02d} / {n_scenes:02d}"
                nw = _spaced_width(num, label_font, 4)
                _spaced(d, (W - left - nw, 100), num, label_font, (255, 255, 255, 170), 4)

                ff.stdin.write(frame.convert("RGB").tobytes())
                g += 1
        ff.stdin.close()
        err = ff.stderr.read().decode(errors="ignore")
        if ff.wait() != 0 or not out.exists():
            raise RuntimeError(f"모션 영상 만들기 실패: {err[-300:]}")
        return out.read_bytes()
