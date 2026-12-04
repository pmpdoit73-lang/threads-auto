"""텔레그램 연결 점검: 버튼 신호가 왜 안 들어오는지 기록한다 (비밀값은 기록하지 않음)."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import telegram

out = {"checked_at": datetime.now(timezone.utc).isoformat()}
_t = os.environ.get("TELEGRAM_BOT_TOKEN", "")
out["token_shape"] = {  # 토큰 값은 남기지 않고 모양만 기록
    "length": len(_t), "stripped_length": len(_t.strip()), "colons": _t.count(":"),
    "first_part_is_digits": _t.strip().split(":")[0].isdigit(),
    "has_space_inside": " " in _t.strip(),
    "part_lengths": [len(x) for x in _t.strip().split(":")],
    "first_part_kind": ("digits" if _t.strip().split(":")[0].isdigit() else
                        "has_digits_and_letters" if any(c.isdigit() for c in _t.strip().split(":")[0]) else "letters_only"),
    "has_slash_or_dot": any(c in _t for c in "/."), "starts_with_bot": _t.strip().lower().startswith("bot"),
}
_th = os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
out["threads_token_shape"] = {"length": len(_th), "starts_with_TH": _th.startswith("TH"),
                              "colons": _th.count(":"), "has_slash_or_dot": any(c in _th for c in "/."),
                              "first_part_is_digits": _th.split(":")[0].isdigit()}
if _th:
    try:
        import threads_api
        me = threads_api._get("me", fields="username")
        out["threads_login_ok"] = me.get("username")
        prof = threads_api._get("me", fields="username,name,threads_biography")
        out["threads_profile"] = {"name": prof.get("name"), "bio": prof.get("threads_biography")}
        out["my_posts"] = [{k: p[k] for k in ("date", "views", "likes", "replies", "text")}
                           for p in threads_api.my_posts_with_views(limit=60)]
    except Exception as e:
        out["threads_login_error"] = str(e)[:200]
    try:  # 댓글 읽기 권한(threads_read_replies) 시험: 최근 글 3개의 댓글을 읽어 본다
        tests = []
        for p in threads_api._get("me/threads", fields="id,text", limit=3).get("data", []):
            r = threads_api._get(f"{p['id']}/replies", fields="id,text,username,timestamp")
            tests.append({"post": (p.get("text") or "")[:30], "reply_count": len(r.get("data", [])),
                          "sample": [{"user": x.get("username"), "text": (x.get("text") or "")[:40]}
                                     for x in r.get("data", [])[:3]]})
        out["read_replies_ok"] = True
        out["read_replies_test"] = tests
    except Exception as e:
        out["read_replies_ok"] = False
        out["read_replies_error"] = str(e)[:300]
def _cf_check():
    """Cloudflare Workers AI 열쇠 점검: 값은 남기지 않고 모양과 '맞는지'만 기록한다."""
    import requests
    acc = os.environ.get("CF_ACCOUNT_ID", "")
    tok = os.environ.get("CF_API_TOKEN", "")
    a, t = acc.strip(), tok.strip()
    res = {
        "account_id_shape": {"length": len(acc), "stripped_length": len(a), "is_32_hex": len(a) == 32 and all(c in "0123456789abcdefABCDEF" for c in a),
                             "has_at_sign": "@" in a, "has_space_inside": " " in a},
        "token_shape": {"length": len(tok), "stripped_length": len(t), "has_space_inside": " " in t,
                        "has_newline": "\n" in tok, "is_hex_only": bool(t) and all(c in "0123456789abcdef" for c in t)},
    }
    if not (a and t):
        res["ready"] = False
        return res
    h = {"Authorization": f"Bearer {t}"}
    base = "https://api.cloudflare.com/client/v4"
    try:  # 사용자 토큰 확인
        r = requests.get(f"{base}/user/tokens/verify", headers=h, timeout=30)
        res["user_token_verify"] = {"http": r.status_code, "status": (r.json().get("result") or {}).get("status"),
                                    "errors": [e.get("code") for e in r.json().get("errors", [])]}
    except Exception as e:
        res["user_token_verify_error"] = str(e)[:200]
    try:  # 계정 소유 토큰 확인 (이 계정 ID로)
        r = requests.get(f"{base}/accounts/{a}/tokens/verify", headers=h, timeout=30)
        res["account_token_verify"] = {"http": r.status_code, "status": (r.json().get("result") or {}).get("status"),
                                       "errors": [e.get("code") for e in r.json().get("errors", [])]}
    except Exception as e:
        res["account_token_verify_error"] = str(e)[:200]
    try:  # 토큰으로 볼 수 있는 계정 중에 CF_ACCOUNT_ID가 있는지 (ID 자체는 기록 안 함)
        r = requests.get(f"{base}/accounts", headers=h, timeout=30)
        ids = [x.get("id") for x in (r.json().get("result") or [])]
        res["accounts_visible"] = {"http": r.status_code, "count": len(ids), "account_id_matches": a in ids}
    except Exception as e:
        res["accounts_error"] = str(e)[:200]
    try:  # 실제 그림 한 장 시험 (아주 짧은 프롬프트)
        r = requests.post(f"{base}/accounts/{a}/ai/run/@cf/black-forest-labs/flux-1-schnell", headers=h,
                          json={"prompt": "a white mug on a kitchen table", "steps": 1}, timeout=90)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        res["ai_run"] = {"http": r.status_code, "success": body.get("success"),
                         "errors": [{"code": e.get("code"), "message": (e.get("message") or "")[:120]} for e in body.get("errors", [])],
                         "has_image": bool((body.get("result") or {}).get("image"))}
    except Exception as e:
        res["ai_run_error"] = str(e)[:200]
    return res


def _r2_check():
    """R2 저장소 점검: 값은 남기지 않고 모양 + 1x1 사진 시험 업로드·다시 받기 결과만 기록."""
    import base64
    import hosting
    shapes = {k: {"length": len(os.environ.get(k, "").strip())} for k in
              ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_PUBLIC_URL")}
    pub = os.environ.get("R2_PUBLIC_URL", "").strip()
    shapes["R2_PUBLIC_URL"]["starts_https"] = pub.startswith("https://")
    shapes["R2_PUBLIC_URL"]["is_r2_dev"] = ".r2.dev" in pub
    res = {"ready": hosting.r2_ready(), "shapes": shapes, "bucket": os.environ.get("R2_BUCKET", "") or hosting.R2_DEFAULT_BUCKET}
    if not res["ready"]:
        return res
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    try:
        url = hosting._r2(png, "diag-test.png")
        res["upload_ok"] = True
        res["public_url_works"] = hosting.verify(url, png)
    except Exception as e:
        res["upload_ok"] = False
        res["upload_error"] = str(e)[:300]
    return res


try:
    out["r2"] = _r2_check()
except Exception as e:
    out["r2_error"] = str(e)[:200]

try:
    out["cloudflare"] = _cf_check()
except Exception as e:
    out["cloudflare_error"] = str(e)[:200]

try:
    info = telegram._call("getWebhookInfo")
    out["webhook_set"] = bool(info.get("url"))
    out["pending_update_count"] = info.get("pending_update_count")
    out["last_error_message"] = info.get("last_error_message")
    out["allowed_updates"] = info.get("allowed_updates")
except Exception as e:
    out["webhook_error"] = str(e)
try:
    ups = telegram._call("getUpdates", data={"timeout": 0, "limit": 100})  # 오프셋 없이 보기만 함
    out["updates_waiting"] = len(ups)
    out["updates"] = [{"update_id": u["update_id"], "kinds": [k for k in u if k != "update_id"],
                       "date": (u.get("callback_query", {}).get("message", {}) or u.get("message", {})).get("date")}
                      for u in ups[-10:]]
except Exception as e:
    out["updates_error"] = str(e)
Path(__file__).resolve().parent.parent.joinpath("state", "diag.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=1))
print(out)
