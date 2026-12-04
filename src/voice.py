"""AI 목소리 (제미나이 TTS). 실패하면 None → 영상은 목소리 없이 자막만으로 만든다.

제미나이 TTS는 이름·주소가 자주 바뀌어서, 새 방식(Interactions)과 예전 방식(generateContent)을
차례로 시도한다. 결과는 24kHz 모노 16비트 WAV 바이트.
"""

import base64
import io
import os
import wave

import requests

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


def speak(text):
    """한국어 문장 → WAV 바이트. 키가 없거나 모두 실패하면 None."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or not text.strip():
        return None
    errors = []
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
