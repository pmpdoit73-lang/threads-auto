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


# ---------- 쿠팡 상품 사진 → 재미있는 짧은 세로 영상 ----------
# 장면마다 움직임(확 당기기·옆으로 훑기·뒤로 빠지기·두근두근)과 말풍선 자막을 달고,
# 장면 사이는 밀기·원형 열기 같은 전환으로 잇는다. 목소리(있으면)에 맞춰 장면 길이를 나눈다.

FPS = 30
SCENE_SECONDS = 2.6      # 목소리가 없을 때 장면 하나 길이
TRANSITION = 0.3         # 장면 전환 길이
MOTIONS = ["punch", "pan", "zoomout", "pulse"]
TRANSITIONS = ["slideleft", "circleopen", "smoothup", "fadewhite"]
BUBBLE = (255, 221, 0)   # 말풍선 노란색


def bubble_image(text, width, sub="", fill=BUBBLE):
    """노란 말풍선 + 검은 굵은 글씨 (아래 작은 글씨 sub는 흰 바탕). 투명 배경 PNG."""
    text = (text or "").strip()
    if not text:
        return None
    size = 92
    while size > 44 and _font(size).getlength(text) > width * 0.82:
        size -= 4
    font = _font(size)
    pad_x, pad_y = size // 2, size // 3
    tw = font.getlength(text)
    box_w, box_h = int(tw + pad_x * 2), int(size * 1.25 + pad_y * 2)
    sub_font = _font(46) if sub else None
    sub_h = 80 if sub else 0
    img = Image.new("RGBA", (width, box_h + sub_h + 20), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x0 = (width - box_w) // 2
    draw.rounded_rectangle((x0 + 8, 8, x0 + box_w + 8, box_h + 8), radius=28, fill=(0, 0, 0, 110))  # 그림자
    draw.rounded_rectangle((x0, 0, x0 + box_w, box_h), radius=28, fill=fill + (255,))
    draw.text(((width - tw) / 2, pad_y), text, font=font, fill="black")
    if sub:
        sw = sub_font.getlength(sub)
        sx = (width - sw - 40) / 2
        draw.rounded_rectangle((sx, box_h + 14, sx + sw + 40, box_h + 14 + 66), radius=20, fill=(255, 255, 255, 235))
        draw.text((sx + 20, box_h + 18), sub, font=sub_font, fill=(220, 30, 30))
    return img


def _stage(product):
    """상품 사진을 세로 화면 가운데 크게 놓은 바탕 (2배 크기 — 확대해도 덜 뭉개지게)."""
    w, h = VIDEO_SIZE[0] * 2, VIDEO_SIZE[1] * 2
    img = _color(product.convert("RGB"))
    bg = _fit_on_blur(img, (w, h))
    bg = ImageEnhance.Brightness(bg).enhance(0.75)
    fg = img.copy()
    scale = min(w * 0.86 / fg.width, h * 0.55 / fg.height)
    fg = fg.resize((round(fg.width * scale), round(fg.height * scale)), Image.LANCZOS)
    card = Image.new("RGB", (fg.width + 40, fg.height + 40), "white")  # 흰 카드에 올려 상품이 또렷하게
    card.paste(fg, (20, 20))
    bg.paste(card, ((w - card.width) // 2, int(h * 0.47 - card.height / 2)))
    return bg


def _zoompan(motion, frames):
    n = max(frames - 1, 1)
    center = "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
    if motion == "punch":    # 확 당겼다가 천천히
        return f"z='if(lt(on,6),1+0.05*on,1.3+0.0015*(on-6))':{center}"
    if motion == "pan":      # 가까이서 왼쪽→오른쪽으로 훑기
        return f"z='1.45':x='(iw-iw/zoom)*on/{n}':y='ih/2-(ih/zoom/2)'"
    if motion == "zoomout":  # 가까이에서 뒤로 빠지며 전체 보여 주기
        return f"z='max(1.6-0.6*on/{n},1)':{center}"
    return f"z='1.08+0.04*sin(on/3)':{center}"  # pulse: 두근두근


def _scene_clip(stage_png, bubble_png, motion, seconds, out, y_bubble):
    frames = max(int(seconds * FPS), 10)
    w, h = VIDEO_SIZE
    inputs = ["-loop", "1", "-t", f"{seconds:.2f}", "-i", str(stage_png)]
    graph = f"[0:v]zoompan={_zoompan(motion, frames)}:d={frames}:s={w}x{h}:fps={FPS},setsar=1"
    if bubble_png:
        inputs += ["-loop", "1", "-t", f"{seconds:.2f}", "-i", str(bubble_png)]
        # 말풍선은 0.15초 동안 아래에서 톡 올라옴
        graph += (f"[bg];[bg][1:v]overlay=0:'{y_bubble}+max(0,60-400*t)':shortest=1")
    graph += ",format=yuv420p[v]"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", graph, "-map", "[v]",
           "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-r", str(FPS), str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"장면 만들기 실패: {r.stderr[-300:]}")


# ---------- 배경음 (직접 만든 소리라 저작권 걱정 없음) ----------

BGM_BPM = 112
BGM_CHORDS = [  # C - G - Am - F, 밝고 가벼운 진행 (각 음의 주파수 Hz)
    (261.63, 329.63, 392.00), (196.00, 246.94, 293.66), (220.00, 261.63, 329.63), (174.61, 220.00, 261.63)]


def make_bgm(seconds, rate=24000):
    """통통 튀는 아르페지오 + 부드러운 베이스 + 살짝 찰랑이는 소리로 된 밝은 배경음 (WAV 바이트)."""
    import array
    import math
    import random
    import wave

    n = int(seconds * rate)
    out = array.array("f", bytes(4 * n))
    beat = 60 / BGM_BPM
    step = beat / 2  # 8분음표
    bar = beat * 4
    rnd = random.Random(7)

    def add(start, dur, freq, amp, decay, wave_fn=math.sin):
        s0, length = int(start * rate), int(dur * rate)
        w = 2 * math.pi * freq / rate
        for i in range(length):
            j = s0 + i
            if j >= n:
                break
            env = math.exp(-decay * i / rate) * min(1.0, i / (0.005 * rate))
            out[j] += amp * env * wave_fn(w * i)

    t = 0.0
    k = 0
    while t < seconds:
        chord = BGM_CHORDS[int(t / bar) % len(BGM_CHORDS)]
        notes = [chord[0] * 2, chord[1] * 2, chord[2] * 2, chord[1] * 2]
        add(t, step * 1.5, notes[k % 4], 0.22, 7)  # 아르페지오 (톡톡)
        if k % 4 == 0:  # 박마다 베이스
            add(t, beat * 1.5, chord[0] / 2, 0.30, 3)
        if k % 2 == 1:  # 엇박에 찰랑 (짧은 잡음)
            s0 = int(t * rate)
            for i in range(int(0.04 * rate)):
                if s0 + i < n:
                    out[s0 + i] += 0.05 * (rnd.random() * 2 - 1) * math.exp(-90 * i / rate)
        t += step
        k += 1
    peak = max(1e-6, max(abs(x) for x in out))
    fade = int(min(1.0, seconds / 4) * rate)
    pcm = array.array("h", bytes(2 * n))
    for i in range(n):
        g = min(1.0, (n - i) / fade) if fade else 1.0  # 끝에서 서서히 작아짐
        pcm[i] = int(32000 * 0.9 * out[i] / peak * g)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _wav_seconds(wav):
    try:
        import wave
        with wave.open(io.BytesIO(wav)) as f:
            return f.getnframes() / f.getframerate()
    except Exception:
        return 0


VOICE_GAP = 0.45   # 문장(장면) 사이에 쉬는 시간 — 국어책 읽듯 이어지지 않게 (gil 요청 12-04)
VOICE_MIN_SCENE = 1.3


def _pcm(wav):
    import wave
    with wave.open(io.BytesIO(wav)) as f:
        return f.readframes(f.getnframes()), f.getframerate(), f.getsampwidth(), f.getnchannels()


def _trim(pcm, rate, width=2, threshold=500, margin=0.04):
    """앞뒤 조용한 부분을 잘라 낸다 (16비트 모노). 쉼 길이를 우리가 정하려고."""
    import array
    if width != 2:
        return pcm
    a = array.array("h", pcm)
    loud = [i for i in range(0, len(a), max(1, rate // 200)) if abs(a[i]) > threshold]
    if not loud:
        return pcm
    pad = int(rate * margin)
    lo, hi = max(0, loud[0] - pad), min(len(a), loud[-1] + pad)
    return a[lo:hi].tobytes()


def voice_track(wavs, gap=VOICE_GAP, min_scene=VOICE_MIN_SCENE):
    """장면마다 따로 읽은 목소리 → (한 줄로 이은 WAV, 장면별 길이).
    문장 끝마다 gap초 쉬고, 다음 장면은 다음 문장과 함께 시작해서 자막과 목소리가 딱 맞는다."""
    import wave
    rate = None
    parts, durations = [], []
    for w in wavs:
        pcm, r, width, ch = _pcm(w)
        if rate is None:
            rate, sw, chans = r, width, ch
        if (r, width, ch) != (rate, sw, chans):
            raise RuntimeError("목소리 형식이 서로 달라요")
        pcm = _trim(pcm, rate, width) if ch == 1 else pcm
        seconds = len(pcm) / (rate * width * chans)
        dur = max(min_scene, seconds + gap)
        silence = b"\x00" * (int((dur - seconds) * rate) * width * chans)
        parts.append(pcm + silence)
        durations.append(dur)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(chans)
        f.setsampwidth(sw)
        f.setframerate(rate)
        f.writeframes(b"".join(parts))
    return buf.getvalue(), durations


BGM_VOLUME_WITH_VOICE = 0.18  # 목소리가 있으면 배경음은 작게
BGM_VOLUME_ALONE = 0.45


def product_video(image_bytes, scenes, price="", voice_wav=None, bgm=True, scene_images=None, voice_wavs=None):
    """쿠팡 상품 사진 → 고급 모션 그래픽 세로 영상 (motion.py). 실패하면 예전 단순 영상으로.
    scene_images: 장면마다 쓸 사진 목록 (없으면 모든 장면에 상품 사진)."""
    import motion
    ensure_tools(video=True)
    scenes = [s for s in scenes if s.get("caption")][:5]
    if not scenes:
        raise RuntimeError("장면 자막이 없어요")
    voice_len = _wav_seconds(voice_wav) if voice_wav else 0
    if voice_wavs and len(voice_wavs) == len(scenes):  # 장면마다 따로 읽은 목소리: 문장 사이 쉼 + 장면 맞춤
        voice_wav, durations = voice_track(voice_wavs)
    elif voice_len:  # 목소리 길이를 글자 수 비율로 장면에 나눔 (목소리 끝나면 0.4초 뒤 끝)
        weights = [max(len(s.get("narration") or s["caption"]), 4) for s in scenes]
        total = voice_len + 0.4
        durations = [max(1.3, total * wt / sum(weights)) for wt in weights]
    else:
        durations = [motion.SCENE_SECONDS] * len(scenes)
    try:
        pics = scene_images if scene_images and len(scene_images) >= len(scenes) else image_bytes
        silent = motion.render(pics if isinstance(pics, bytes) else pics[:len(scenes)], scenes, price, durations)
    except Exception as e:
        print(f"[editor] 모션 영상 실패, 단순 영상으로: {e}")
        return product_video_simple(image_bytes, scenes, price, voice_wav, bgm)
    return add_audio(silent, sum(durations), voice_wav, bgm)


def stills(video_bytes, fractions=(0.2, 0.97)):
    """영상의 몇 장면을 사진(JPEG)으로 뽑는다 (넘겨 보기 글에 영상과 함께 올릴 사진)."""
    ensure_tools(video=True)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp, "v.mp4")
        src.write_bytes(video_bytes)
        dur = _duration(src)
        shots = []
        for i, f in enumerate(fractions):
            dst = Path(tmp, f"s{i}.jpg")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{dur * f:.2f}", "-i", str(src),
                            "-frames:v", "1", "-q:v", "2", str(dst)], capture_output=True, timeout=60)
            if dst.exists():
                shots.append(dst.read_bytes())
        return shots


def add_audio(video_bytes, seconds, voice_wav=None, bgm=True):
    """소리 없는 영상에 목소리(0.15초 뒤 시작)와 배경음을 섞는다."""
    if not voice_wav and not bgm:
        return video_bytes
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src, out = tmp / "v.mp4", tmp / "out.mp4"
        src.write_bytes(video_bytes)
        inputs, parts, tracks, idx = ["-i", str(src)], [], [], 1
        if voice_wav:
            (tmp / "voice.wav").write_bytes(voice_wav)
            inputs += ["-i", str(tmp / "voice.wav")]
            parts.append(f"[{idx}:a]adelay=150|150,apad[voice]")
            tracks.append("[voice]")
            idx += 1
        if bgm:
            (tmp / "bgm.wav").write_bytes(make_bgm(seconds + 0.5))
            inputs += ["-i", str(tmp / "bgm.wav")]
            parts.append(f"[{idx}:a]volume={BGM_VOLUME_WITH_VOICE if voice_wav else BGM_VOLUME_ALONE}[bgm]")
            tracks.append("[bgm]")
        parts.append(f"{''.join(tracks)}amix=inputs={len(tracks)}:duration=longest:normalize=0[a]"
                     if len(tracks) == 2 else f"{tracks[0]}anull[a]")
        cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(parts),
               "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
               "-t", f"{seconds:.2f}", "-movflags", "+faststart", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not out.exists():
            raise RuntimeError(f"소리 넣기 실패: {r.stderr[-300:]}")
        return out.read_bytes()


def product_video_simple(image_bytes, scenes, price="", voice_wav=None, bgm=True):
    """쿠팡 상품 사진 한 장 → 4장면 세로 영상 (mp4 바이트).
    scenes: [{"caption": 화면 말풍선, "narration": 읽을 문장}, ...]. 마지막 장면엔 가격을 작게 붙임."""
    ensure_tools(video=True)
    scenes = [s for s in scenes if s.get("caption")][:5]
    if not scenes:
        raise RuntimeError("장면 자막이 없어요")
    voice_len = _wav_seconds(voice_wav) if voice_wav else 0
    if voice_len:  # 목소리 길이를 글자 수 비율로 장면에 나눔
        weights = [max(len(s.get("narration") or s["caption"]), 4) for s in scenes]
        total = voice_len + 0.6 + TRANSITION * (len(scenes) - 1)
        durations = [max(1.6, total * wt / sum(weights)) for wt in weights]
    else:
        durations = [SCENE_SECONDS] * len(scenes)
    product = Image.open(io.BytesIO(image_bytes))
    w, h = VIDEO_SIZE
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        stage = tmp / "stage.png"
        _stage(product).save(stage)
        clips = []
        for i, (s, sec) in enumerate(zip(scenes, durations)):
            last = i == len(scenes) - 1
            bub = bubble_image(s["caption"], w, sub=price if last else "")
            bub_png = None
            if bub:
                bub_png = tmp / f"b{i}.png"
                bub.save(bub_png)
            y = 230 if i % 2 == 0 else int(h * 0.74)  # 위·아래 번갈아 (상품을 가리지 않게)
            clip = tmp / f"s{i}.mp4"
            _scene_clip(stage, bub_png, MOTIONS[i % len(MOTIONS)], sec, clip, y)
            clips.append(clip)
        # 장면 잇기 (전환 효과)
        inputs, parts, prev, offset = [], [], "[0:v]", 0.0
        for c in clips:
            inputs += ["-i", str(c)]
        for i in range(1, len(clips)):
            offset += durations[i - 1] - TRANSITION
            label = f"[x{i}]"
            parts.append(f"{prev}[{i}:v]xfade=transition={TRANSITIONS[(i - 1) % len(TRANSITIONS)]}:"
                         f"duration={TRANSITION}:offset={offset:.2f}{label}")
            prev = label
        video_label = prev
        graph = ";".join(parts) if parts else "[0:v]null[x0]"
        if not parts:
            video_label = "[x0]"
        total = sum(durations) - TRANSITION * (len(clips) - 1)
        audio, tracks, idx = [], [], len(clips)
        if voice_wav:
            wav = tmp / "voice.wav"
            wav.write_bytes(voice_wav)
            inputs += ["-i", str(wav)]
            graph += f";[{idx}:a]adelay=300|300,apad[voice]"
            tracks.append("[voice]")
            idx += 1
        if bgm:
            music = tmp / "bgm.wav"
            music.write_bytes(make_bgm(total + 0.5))
            inputs += ["-i", str(music)]
            vol = BGM_VOLUME_WITH_VOICE if voice_wav else BGM_VOLUME_ALONE
            graph += f";[{idx}:a]volume={vol}[bgm]"
            tracks.append("[bgm]")
        if len(tracks) == 2:
            graph += f";{tracks[0]}{tracks[1]}amix=inputs=2:duration=longest:normalize=0[a]"
        elif tracks:
            graph += f";{tracks[0]}anull[a]"
        if tracks:
            audio = ["-map", "[a]", "-c:a", "aac", "-b:a", "128k"]
        out = tmp / "out.mp4"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", graph,
               "-map", video_label, *audio, "-t", f"{total:.2f}",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "2500k", "-bufsize", "5000k",
               "-pix_fmt", "yuv420p", "-r", str(FPS), "-movflags", "+faststart", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not out.exists():
            raise RuntimeError(f"영상 잇기 실패: {r.stderr[-300:]}")
        return out.read_bytes()
