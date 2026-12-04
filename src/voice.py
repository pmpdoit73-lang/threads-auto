"""AI 목소리. ⓪ ElevenLabs(ELEVENLABS_API_KEY가 있을 때만, 가장 사람 같음, 유료) → ① 무료 edge-tts(마이크로소프트 엣지 '소리 내어 읽기'의 한국어 목소리, 키 필요 없음)
→ ② 제미나이 TTS(결제 필요할 수 있음). 모두 실패하면 None → 영상은 자막만으로 만든다.

edge-tts는 공식 유료 API가 아니라서 언젠가 막힐 수 있어요. 그래서 제미나이를 예비로 둔다.
제미나이 TTS는 이름·주소가 자주 바뀌어서, 새 방식(Interactions)과 예전 방식(generateContent)을
차례로 시도한다. 결과는 24kHz 모노 16비트 WAV 바이트.
"""

import base64
import io
import os
import wave

import requests

# 더 사람 같은 새 목소리(현수, 다국어 신경망)를 먼저, 안 되면 예전 남자 목소리(인준)로
EDGE_VOICES = [v for v in (os.environ.get("EDGE_TTS_VOICE", "").strip(),
                           "ko-KR-HyunsuMultilingualNeural", "ko-KR-InJoonNeural") if v]
EDGE_VOICE = EDGE_VOICES[0]
ELEVEN_VOICE = os.environ.get("ELEVENLABS_VOICE_ID", "").strip() or "pNInz6obpgDQGcFmaJgB"  # 기본 남자 목소리
ELEVEN_MODEL = "eleven_multilingual_v2"
EDGE_TIMEOUT = 45  # 초. edge-tts가 가끔 응답 없이 멈춰서 (12-04 초안 실행이 30분 멈춤)
EDGE_RATE = "+20%"  # 쇼츠라 빠르게 (gil 요청 12-04), 문장 사이엔 editor.VOICE_GAP만큼 쉼

VOICE = os.environ.get("GEMINI_TTS_VOICE", "Achird")  # Friendly (친근한 목소리)
STYLE = "친한 동네 언니·형이 살림 꿀팁 알려주듯 밝고 빠르게, 짧은 쇼츠 내레이션처럼 읽어 줘"
NEW_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
OLD_MODELS = ["gemini-2.5-flash-preview-tts", "gemini-2.5-flash-tts"]
BASE = "https://generativelanguage.googleapis.com/v1beta"


def _as_wav(data):
    if data[:4] == b"RIFF":
        return data
    buf = io.BytesIO()  # 머리 없는 PCM이면 WAV 머리를 붙임
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(data)
    return buf.getvalue()


def _new_api(key, model, text):
    body = {"model": model,
            "input": [{"type": "user_input", "content": [{"type": "text", "text": text,
                       "annotations": [{"type": "speech_metadata", "style": STYLE}]}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": VOICE}]}}
    resp = requests.post(f"{BASE}/interactions", headers={"x-goog-api-key": key}, json=body, timeout=120)
    resp.raise_for_status()
    found = None
    for step in resp.json().get("steps", []):
        for c in step.get("content", []) or []:
            if c.get("type") == "audio" and c.get("data"):
                found = c["data"]
    if not found:
        raise RuntimeError("응답에 소리가 없음")
    return base64.b64decode(found)


def _old_api(key, model, text):
    body = {"contents": [{"parts": [{"text": f"{STYLE}: {text}"}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}}}}
    resp = requests.post(f"{BASE}/models/{model}:generateContent", params={"key": key}, json=body, timeout=120)
    resp.raise_for_status()
    for cand in resp.json().get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            data = part.get("inlineData") or part.get("inline_data")
            if data and data.get("data"):
                return base64.b64decode(data["data"])
    raise RuntimeError("응답에 소리가 없음")


def _edge(text):
    """edge-tts로 mp3를 받아 ffmpeg로 WAV로 바꾼다."""
    import asyncio
    import subprocess
    import tempfile
    from pathlib import Path

    import edge_tts

    import editor
    editor.ensure_tools(video=True)
    with tempfile.TemporaryDirectory() as tmp:
        mp3, wav = Path(tmp, "v.mp3"), Path(tmp, "v.wav")
        for v in EDGE_VOICES:
            try:
                asyncio.run(asyncio.wait_for(edge_tts.Communicate(text, v, rate=EDGE_RATE).save(str(mp3)), EDGE_TIMEOUT))
                if mp3.exists() and mp3.stat().st_size > 1000:
                    print(f"[voice] edge-tts 목소리: {v}")
                    break
            except Exception as e:
                print(f"[voice] edge-tts {v} 실패: {str(e)[:80]}")
        if not mp3.exists() or mp3.stat().st_size < 1000:
            raise RuntimeError("edge-tts 소리 파일이 비었음")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3), "-ac", "1", "-ar", "24000", str(wav)],
                       check=True, capture_output=True, timeout=120)
        return wav.read_bytes()


def _eleven(text):
    """ElevenLabs (유료 키가 있을 때만). mp3를 받아 WAV로 바꾼다."""
    import subprocess
    import tempfile
    from pathlib import Path

    import editor
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY 없음")
    resp = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVEN_VOICE}",
                         params={"output_format": "mp3_44100_128"}, headers={"xi-api-key": key},
                         json={"text": text, "model_id": ELEVEN_MODEL, "language_code": "ko",
                               "voice_settings": {"stability": 0.4, "similarity_boost": 0.75, "speed": 1.15}},
                         timeout=120)
    resp.raise_for_status()
    editor.ensure_tools(video=True)
    with tempfile.TemporaryDirectory() as tmp:
        mp3, wav = Path(tmp, "v.mp3"), Path(tmp, "v.wav")
        mp3.write_bytes(resp.content)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3), "-ac", "1", "-ar", "24000", str(wav)],
                       check=True, capture_output=True, timeout=120)
        return wav.read_bytes()


def speak(text):
    """한국어 문장 → WAV 바이트. 모두 실패하면 None."""
    if not text.strip():
        return None
    errors = []
    if os.environ.get("ELEVENLABS_API_KEY", "").strip():
        try:
            wav = _eleven(text)
            print("[voice] ElevenLabs 목소리 성공")
            return wav
        except Exception as e:
            errors.append(f"ElevenLabs: {str(e)[:120]}")
    try:
        wav = _edge(text)
        print("[voice] edge-tts 목소리 성공")
        return wav
    except Exception as e:
        errors.append(f"edge-tts: {str(e)[:120]}")
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        print(f"[voice] 목소리 실패, 자막만으로 만들어요: {errors}")
        return None
    for fn, models in ((_new_api, NEW_MODELS), (_old_api, OLD_MODELS)):
        for model in models:
            try:
                wav = _as_wav(fn(key, model, text))
                print(f"[voice] {model} 목소리 성공")
                return wav
            except Exception as e:
                errors.append(f"{model}: {str(e)[:80]}")
    print(f"[voice] 목소리 실패, 자막만으로 만들어요: {errors}")
    return None
