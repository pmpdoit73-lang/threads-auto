"""gil의 PC(Windows)에서 돌리는 프로그램: 제미나이 앱(구글 AI Plus)으로 쓰레드 사진을 만든다.

하는 일 (한 번 실행할 때)
1) 저장소의 state/pc_image_queue.json 에서 '그림이 필요한 사진 글' 목록을 읽는다.
2) 전용 크롬 창(로그인 유지)에서 gemini.google.com 에 지시문을 넣고 그림을 받는다.
3) 받은 그림을 저장소 pc_images/<초안id>.jpg 로 올린다.
   → 20분마다 도는 게시 작업이 검수 후 그 글의 사진으로 바꾼다.

PC가 꺼져 있거나 한도가 끝나 그림이 안 오면, 글은 원래 사진으로 그대로 게시된다.

준비 (자세한 건 '제미나이PC-설정하기.md')
- 같은 폴더에 github_token.txt (threads-auto 'Contents 읽기·쓰기' 토큰 한 줄)
- pip install playwright requests pillow
- 처음 한 번: python pc_gemini.py --login  → 열린 크롬 창에서 구글 로그인

실행: python pc_gemini.py          (작업 스케줄러가 매시간 실행)
      python pc_gemini.py --login  (로그인 창만 열기)
      python pc_gemini.py --test   (목록과 상관없이 시험 그림 1장, 올리지 않음)
"""

import base64
import io
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from PIL import Image

REPO = "pmpdoit73-lang/threads-auto"
HERE = Path(__file__).resolve().parent
TOKEN_FILE = HERE / "github_token.txt"
LOG_FILE = HERE / "pc_gemini_log.json"      # 만든 그림 기록 (하루 장수 세기·중복 방지)
SAVE_DIR = HERE / "그림"                     # 만든 그림 사본 (gil이 직접 볼 수 있게)
PROFILE = Path(os.environ.get("LOCALAPPDATA", str(HERE))) / "threads-gemini-chrome"
PORT = 9333
KST = timezone(timedelta(hours=9))

MAX_PER_RUN = 3        # 한 번 실행에 최대 장수
DAILY_MAX = 12         # 하루 최대 장수 (플러스 한도 보호)
WAIT_IMAGE = 150       # 그림 기다리는 최대 초
MAX_SIDE = 1600
GEMINI_URL = "https://gemini.google.com/app"
LIMIT_WORDS = ("한도", "limit", "나중에 다시", "try again later", "사용량")

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]


def log(msg):
    print(f"[{datetime.now(KST):%m-%d %H:%M:%S}] {msg}", flush=True)


# ---------- GitHub ----------

def _token():
    if not TOKEN_FILE.exists():
        sys.exit(f"github_token.txt 가 없어요: {TOKEN_FILE}")
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


def _gh(method, path, **kw):
    r = requests.request(method, f"https://api.github.com/repos/{REPO}/contents/{path}",
                         headers={"Authorization": f"Bearer {_token()}",
                                  "Accept": "application/vnd.github+json"}, timeout=60, **kw)
    return r


def read_queue():
    r = _gh("GET", "state/pc_image_queue.json", params={"ref": "main"})
    if r.status_code == 404:
        return []
    r.raise_for_status()
    return json.loads(base64.b64decode(r.json()["content"]).decode("utf-8")).get("items", [])


def upload(draft_id, data):
    path = f"pc_images/{draft_id}.jpg"
    body = {"message": f"PC 제미나이 그림 {draft_id}", "content": base64.b64encode(data).decode(),
            "branch": "main"}
    old = _gh("GET", path, params={"ref": "main"})
    if old.status_code == 200:
        body["sha"] = old.json()["sha"]
    r = _gh("PUT", path, json=body)
    r.raise_for_status()


# ---------- 기록 ----------

def load_log():
    return json.loads(LOG_FILE.read_text(encoding="utf-8")) if LOG_FILE.exists() else {"done": {}, "limit_day": ""}


def save_log(lg):
    LOG_FILE.write_text(json.dumps(lg, ensure_ascii=False, indent=2), encoding="utf-8")


def today():
    return datetime.now(KST).strftime("%Y-%m-%d")


def count_today(lg):
    return sum(1 for v in lg["done"].values() if v.startswith(today()))


# ---------- 크롬 ----------

def _port_open():
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def start_chrome():
    if _port_open():
        return
    exe = next((p for p in CHROME_PATHS if Path(p).exists()), None)
    if not exe:
        sys.exit("크롬을 못 찾았어요. 구글 크롬을 설치해 주세요.")
    PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([exe, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                      "--no-first-run", "--no-default-browser-check", GEMINI_URL])
    for _ in range(30):
        if _port_open():
            return
        time.sleep(1)
    sys.exit("전용 크롬 창을 못 열었어요.")


def shrink(data):
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


class LimitReached(Exception):
    pass


def make_image(context, prompt):
    """제미나이 앱에서 그림 1장 → bytes."""
    page = context.new_page()
    try:
        page.goto(GEMINI_URL, wait_until="domcontentloaded")
        box = page.locator("[contenteditable='true'][role='textbox'], rich-textarea [contenteditable='true'], "
                           "div.ql-editor[contenteditable='true']").first
        try:
            box.wait_for(timeout=30000)
        except Exception:
            raise RuntimeError("입력 칸을 못 찾았어요 (로그인이 풀렸을 수 있어요: --login 으로 다시 로그인)")
        if page.get_by_role("link", name="로그인").count() or page.get_by_role("button", name="로그인").count():
            raise RuntimeError("구글 로그인이 풀렸어요: python pc_gemini.py --login")
        before = page.evaluate("[...document.images].filter(i=>i.naturalWidth>300).length")
        box.click()
        box.fill(prompt)
        page.keyboard.press("Enter")

        deadline = time.time() + WAIT_IMAGE
        src = None
        while time.time() < deadline:
            time.sleep(3)
            srcs = page.evaluate("[...document.images].filter(i=>i.naturalWidth>300 && i.complete)"
                                 ".map(i=>i.src)")
            if len(srcs) > before:
                src = srcs[-1]
                break
        if not src:
            text = page.inner_text("main") if page.locator("main").count() else ""
            if any(w in text[-600:] for w in LIMIT_WORDS):
                raise LimitReached(text[-200:])
            raise RuntimeError("시간 안에 그림이 안 나왔어요")
        time.sleep(2)

        # 1순위: 화면의 '다운로드'(원본 크기). 안 되면 화면에 보이는 그림 주소로 받기.
        try:
            img = page.locator(f"img[src='{src}']").last
            img.hover()
            page.locator("button[aria-label*='옵션 더보기'], button[aria-label*='More options'], "
                         "button[aria-label*='더보기']").last.click(timeout=5000)
            with page.expect_download(timeout=30000) as dl:
                page.get_by_text("다운로드", exact=True).or_(page.get_by_text("Download", exact=True)).first.click()
            return Path(dl.value.path()).read_bytes()
        except Exception as e:
            log(f"다운로드 버튼 실패 → 화면 그림으로 받기 ({str(e)[:80]})")
            r = context.request.get(src)
            if not r.ok:
                raise RuntimeError(f"그림 받기 실패 {r.status}")
            return r.body()
    finally:
        page.close()


def main():
    args = set(sys.argv[1:])
    start_chrome()
    if "--login" in args:
        log("열린 크롬 창에서 구글(플러스 계정)로 로그인한 뒤 창을 그대로 두세요.")
        return

    lg = load_log()
    if "--test" in args:
        items = [{"id": "test", "prompt": "이미지 생성: 세로 4:5, 한국 아파트 주방의 전기포트 안쪽 물때, "
                                          "휴대폰으로 찍은 평범한 실사, 글자 없음"}]
    else:
        if lg.get("limit_day") == today():
            log("오늘은 제미나이 한도가 끝나서 쉬어요.")
            return
        left = DAILY_MAX - count_today(lg)
        if left <= 0:
            log(f"오늘 {DAILY_MAX}장을 다 만들었어요.")
            return
        items = [i for i in read_queue() if i["id"] not in lg["done"]][:min(MAX_PER_RUN, left)]
        if not items:
            log("만들 그림이 없어요.")
            return

    from playwright.sync_api import sync_playwright
    SAVE_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
        context = browser.contexts[0]
        for it in items:
            log(f"{it['id']} 그림 만드는 중: {it.get('subject', '')}")
            try:
                data = shrink(make_image(context, it["prompt"]))
            except LimitReached as e:
                log(f"한도에 걸린 것 같아요 → 오늘은 그만: {e}")
                lg["limit_day"] = today()
                break
            except Exception as e:
                log(f"{it['id']} 실패: {e}")
                continue
            (SAVE_DIR / f"{it['id']}.jpg").write_bytes(data)
            if it["id"] == "test":
                log(f"시험 그림 저장: {SAVE_DIR / 'test.jpg'}")
                continue
            try:
                upload(it["id"], data)
            except Exception as e:
                log(f"{it['id']} 올리기 실패: {e}")
                continue
            lg["done"][it["id"]] = datetime.now(KST).isoformat(timespec="seconds")
            log(f"{it['id']} 올리기 완료")
        # 오래된 기록 정리 (14일)
        cut = (datetime.now(KST) - timedelta(days=14)).isoformat()
        lg["done"] = {k: v for k, v in lg["done"].items() if v >= cut}
        save_log(lg)
        browser.close()  # 연결만 끊음 (전용 크롬 창은 그대로)


if __name__ == "__main__":
    main()
