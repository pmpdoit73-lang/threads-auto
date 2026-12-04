"""텔레그램 봇: 초안 전송, 버튼, 버튼 눌림 확인."""

import json
import os

import requests

API = "https://api.telegram.org/bot{token}/{method}"
CAPTION_LIMIT = 1024


def _call(method, **kwargs):
    url = API.format(token=os.environ["TELEGRAM_BOT_TOKEN"].strip(), method=method)
    kwargs.setdefault("timeout", 120 if "files" in kwargs else 30)  # 영상 올리기는 오래 걸림
    resp = requests.post(url, **kwargs)
    body = resp.json()
    if not body.get("ok"):
        raise RuntimeError(f"텔레그램 {method} 실패: {body.get('description')}")
    return body["result"]


def bot_id():
    """토큰 앞부분(봇 번호)만. 비밀 부분은 쓰지 않음."""
    return os.environ["TELEGRAM_BOT_TOKEN"].strip().split(":")[0]


def _chat_id():
    return os.environ["TELEGRAM_CHAT_ID"]


def send_text(text, keyboard=None, silent=False):
    data = {"chat_id": _chat_id(), "text": text, "disable_web_page_preview": "true",
            "disable_notification": str(silent).lower()}
    if keyboard:
        data["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
    return _call("sendMessage", data=data)


def send_draft(caption, photo=None, keyboard=None, silent=False):
    """초안을 보내고 버튼이 달린 메시지를 돌려준다."""
    caption = caption[:CAPTION_LIMIT]
    if not photo:
        return send_text(caption, keyboard, silent)
    data = {"chat_id": _chat_id(), "caption": caption, "disable_notification": str(silent).lower()}
    if keyboard:
        data["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
    return _call("sendPhoto", data=data, files={"photo": ("draft.png", photo)})


def _largest_file_id(msg):
    if msg.get("photo"):
        return max(msg["photo"], key=lambda p: p.get("file_size", 0))["file_id"]
    return (msg.get("video") or msg.get("document") or {})["file_id"]


def send_media_preview(items, caption=""):
    """재편집한 사진·영상을 텔레그램에 미리보기로 올리고 각각의 새 file_id를 돌려준다.
    items: [("photo"|"video", 바이트), ...]. 게시할 때는 이 file_id로 다시 받는다."""
    ids = []
    for start in range(0, len(items), 10):  # 텔레그램 묶음은 10개까지
        chunk = items[start:start + 10]
        cap = caption if start == 0 else ""
        if len(chunk) == 1:
            kind, data = chunk[0]
            method, field, name = (("sendVideo", "video", "edit.mp4") if kind == "video"
                                   else ("sendPhoto", "photo", "edit.jpg"))
            data_ = {"chat_id": _chat_id(), "caption": cap[:CAPTION_LIMIT], "disable_notification": "true"}
            if kind == "video":
                data_["supports_streaming"] = "true"
            msg = _call(method, data=data_, files={field: (name, data)})
            ids.append(_largest_file_id(msg))
            continue
        media, files = [], {}
        for i, (kind, data) in enumerate(chunk):
            key = f"f{i}"
            files[key] = (f"edit{i}.{'mp4' if kind == 'video' else 'jpg'}", data)
            entry = {"type": kind, "media": f"attach://{key}"}
            if i == 0 and cap:
                entry["caption"] = cap[:CAPTION_LIMIT]
            media.append(entry)
        msgs = _call("sendMediaGroup", data={"chat_id": _chat_id(), "media": json.dumps(media),
                                             "disable_notification": "true"}, files=files)
        ids += [_largest_file_id(m) for m in msgs]
    return ids


def edit_draft(message, caption, keyboard=None):
    """이미 보낸 초안의 글자와 버튼을 바꾼다."""
    markup = json.dumps({"inline_keyboard": keyboard or []})
    base = {"chat_id": _chat_id(), "message_id": message["message_id"], "reply_markup": markup}
    try:
        if message.get("has_photo"):
            _call("editMessageCaption", data={**base, "caption": caption[:CAPTION_LIMIT]})
        else:
            _call("editMessageText", data={**base, "text": caption, "disable_web_page_preview": "true"})
    except RuntimeError as e:
        if "not modified" not in str(e):  # 같은 내용으로 다시 고치면 나는 오류는 무시
            raise


def answer(callback_id, text=""):
    try:
        _call("answerCallbackQuery", data={"callback_query_id": callback_id, "text": text})
    except RuntimeError:
        pass  # 오래된 버튼은 응답 기한이 지나 실패할 수 있음


def get_updates(offset):
    return _call("getUpdates", data={"offset": offset, "timeout": 0,
                                     "allowed_updates": json.dumps(["callback_query", "message"])})



def download_file(file_id):
    """텔레그램에 올라온 파일(사진)을 내려받는다."""
    path = _call("getFile", data={"file_id": file_id})["file_path"]
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    resp = requests.get(f"https://api.telegram.org/file/bot{token}/{path}", timeout=60)
    resp.raise_for_status()
    return resp.content
