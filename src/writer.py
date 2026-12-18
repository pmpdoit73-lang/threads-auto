"""Claude로 이슈를 고르고, 2초 후킹으로 시작하는 살림 고수 글을 쓴다."""

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

# 모델 나눠 쓰기 (2026-11-24 gil 요청: 낮은 모델로 돼도 되는 건 바꾸기)
# 2026-12-08 gil 요청 "API를 적게 쓰는 방식으로" — 글쓰기까지 Sonnet으로 내리고(Opus는 같은 토큰에 몇 배 비쌈),
# 사진 검수·캡처 읽기·톤 검수·댓글 답글 같은 단순 작업은 Haiku로 내린다.
# 품질이 아쉬우면 저장소 Variables에 THREADS_MODEL / THREADS_LIGHT_MODEL을 넣어 코드 수정 없이 되돌린다.
MODEL = os.environ.get("THREADS_MODEL") or "claude-sonnet-5-5"        # 글쓰기 (초안·조회 공식·리메이크·다시 쓰기)
LIGHT_MODEL = os.environ.get("THREADS_LIGHT_MODEL") or "claude-haiku-5-5"  # 단순 작업 (사진 검수·캡처 읽기·톤 검수·댓글 답글) — 가장 싼 모델
USAGE_LOG = Path(__file__).resolve().parent.parent / "state" / "api_usage.jsonl"
USAGE_KEEP = 3000  # 사용량 기록은 최근 이만큼 줄만 남김
PERSONA = (Path(__file__).resolve().parent.parent / "prompts" / "persona.md").read_text(encoding="utf-8")

SCHEMA = {
    "type": "object",
    "properties": {
        "issue": {"type": "string", "description": "고른 이슈 원문 제목"},
        "angle": {"type": "string", "description": "어떤 손해·몰랐던 점을 짚었는지 한 줄"},
        "category": {"type": "string", "enum": ["살림템·가전", "주방", "청소·세탁·정리", "날씨·계절·난방", "최근 이슈"],
                     "description": "글 주제 분류. 보일러·전기장판·패딩·난방·날씨 얘기면 '날씨·계절·난방'"},
        "subject": {"type": "string",
                    "description": "글의 주인공인 가전·물건 이름을 본문에 쓴 그대로 짧게. 예: 에어프라이어, 드럼세탁기"},
        "hooks": {"type": "array", "items": {"type": "string"},
                  "description": "후킹 문법별 첫 줄 후보 5개, 각 끝에 (점수/10) 표시"},
        "text": {"type": "string", "description": "가장 센 후킹으로 시작하는 쓰레드 본문 (100~150자, 3~5줄)"},
        "subject_en": {"type": "string",
                       "description": "subject를 사진에 그대로 찍힐 수 있게 쓴 정확한 영어 이름. 비슷한 다른 물건과 헷갈리지 않게 "
                                      "생김새까지 넣어. 예: 휴대용 가스버너 → 'portable single-burner butane camping stove "
                                      "(tabletop cassette stove)', 가정용 가스레인지가 아님"},
        "image_prompt": {"type": "string", "description": "사진 생성용 영어 프롬프트. 첫 문장은 반드시 subject_en 물건이 화면 가운데 또렷이 보인다는 말로 시작. "
                                                          "내가 집에서 폰으로 직접 찍은 듯한 평범한 실사 장면 묘사 (구체적인 물건·장소·상황 위주, 삐딱한 구도·대충 찍은 느낌, "
                                                          "예쁜 연출·광고 사진 느낌 금지). 비슷하지만 다른 물건(예: 휴대용 버너 글에 가스레인지)이 주인공이 되면 안 됨. "
                                                          "사람 얼굴·글자·로고 없이"},
        "photo_query": {"type": "string", "description": "무료 사진 검색용 영어 키워드 2~4단어. 글의 물건을 정확히 (예: 'portable butane stove', 'gas stove'처럼 넓게 쓰지 말 것)"},
        "product_keyword": {"type": "string", "description": "쿠팡에서 검색할 한국어 상품 키워드"},
        "benchmark_note": {"type": "string",
                           "description": "조회수 높았던 글에서 무엇을 가져왔는지 한 줄 (참고 글이 없으면 빈 문자열)"},
        "comment_hook": {"type": "string",
                         "description": "첫 댓글 [광고] 아래에 들어갈 후킹 한 줄. 글·상품과 자연스럽게 이어지는 짧은 문구 + 어울리는 이모지 1개 "
                                        "(예: '설거지·주방 정리 시간 확 줄여줄 꿀템✨', '올 겨울을 편하고 따뜻하게 만들어줄 핫템💕'). "
                                        "25자 안팎 한 줄, '최고'·'강추'·가격·브랜드·직접 써 본 척 금지"},
    },
    "required": ["issue", "angle", "category", "subject", "subject_en", "hooks", "text", "image_prompt", "photo_query", "product_keyword",
                 "benchmark_note", "comment_hook"],
    "additionalProperties": False,
}


def _benchmark_text(benchmarks):
    """조회수 높은 글·낮은 글을 프롬프트용 글로 만든다."""
    if not benchmarks or len(benchmarks) < 4:
        return ""
    top, low = benchmarks[:5], benchmarks[-3:]
    fmt = lambda p: f"[조회 {p['views']} · 좋아요 {p['likes']} · 댓글 {p['replies']}]\n{p['text'][:300]}"
    return (
        "\n\n## 벤치마킹: 내 쓰레드에서 조회수가 높았던 글\n"
        + "\n\n".join(fmt(p) for p in top)
        + "\n\n## 조회수가 낮았던 글 (피할 패턴)\n"
        + "\n\n".join(fmt(p) for p in low)
        + "\n\n벤치마킹 규칙: 높았던 글의 첫 줄 방식, 줄 나눔, 길이, 말 끝맺음, 질문 넣는 방식처럼 '형식'만 가져와.\n"
          "내용·문장은 절대 베끼지 말고, 페르소나와 주제(가전·주방·생활 팁)·금지 사항은 그대로 지켜.\n"
          "낮았던 글과 닮은 형식은 피해. 무엇을 가져왔는지 benchmark_note에 한 줄로 적어."
    )


VIRAL_RULE = (
    "\n\n[오늘의 대박 공식 글] 이 글은 하루 1번 쓰는 '조회수 공식' 글이야. 우리 계정 최고 글은 "
    "'세탁기 온도 버튼 30년 동안 이렇게 눌렀어…'(이틀 만에 9.9만 조회, 댓글 43개)이고, "
    "'실리콘 트레이 2천원짜리…'는 7천이었어. 스트랩·컵 건조대 같은 특이한 물건은 180 정도였어.\n"
    "이 공식을 꼭 지켜:\n"
    "1. 물건: 집집마다 다 있고 매일 쓰는 가전·살림 (세탁기·건조기·냉장고·밥솥·수건·이불 등). 특이한 물건 금지.\n"
    "2. 첫 줄: '[물건] [버튼·설정] 30년 동안 이렇게 [했어]…' 같은 실수담 고백.\n"
    "3. 사람마다 답이 다른 질문으로 끝내: '너네는 몇 도로 빨아?', '너넨 몇 번 눌러?'처럼 각자 자기 방식을 댓글로 말하고 싶게.\n"
    "4. 가능하면 구체적인 숫자·가격을 넣어 (확실하지 않으면 지어내지 마).\n"
    "5. 세탁기 온도 글의 후속편도 좋아: 건조기 온도, 수건 쉰내, 이불 세탁, 세탁기 헹굼 횟수 등.\n"
    "6. 최근 글과 같은 물건이어도 괜찮아. 단, 같은 팁·같은 버튼은 다시 쓰지 말고 각도를 바꿔."
)


def _focus_text(focus):
    """벤치마킹 시험 글: gil이 보낸 글 하나를 이번 글의 본보기로 삼는다."""
    return (
        "\n\n## ★ 이번 글의 본보기 (벤치마킹 시험, 가장 중요)\n"
        f"@{focus.get('author', '')} 글 [좋아요 {focus.get('likes', '?')} · 댓글 {focus.get('replies', '?')} · "
        f"공유 {focus.get('reposts', '?')}]\n{focus['text'][:300]}\n"
        f"→ 잘된 이유: {focus.get('why_it_works', '')}\n"
        f"→ 형식 규칙: {' / '.join(focus.get('format_rules', []))}\n\n"
        "이번 글은 위 본보기의 형식을 그대로 따라 써: 첫 줄 방식, 줄 수·줄 나눔, 문단 나누기, 말투(ㅋㅋ ;; .. 이모지), "
        "끝맺음, 질문 넣는 위치까지. 위의 '글 흐름'·'100~150자'·'정답은 셋째 줄부터' 규칙과 부딪치면 본보기 형식을 우선해.\n"
        "단 지켜야 할 것:\n"
        "- 문장·표현은 베끼지 마. 주제는 페르소나 주제(가성비 살림템·가전·주방·청소세탁)로, 누구나 아는 흔한 물건으로.\n"
        "- 첫 줄이나 둘째 줄에 물건 이름(종류)을 꼭 넣어 (subject).\n"
        "- 본보기가 사용 후기 말투여도 '내가 사서 써 봤더니 좋더라' 같은 지어낸 사용 후기는 금지야. "
        "대신 '이런 게 있었어?' 발견감, '이거 어디에 쓰는 거야?' 질문, 비싼 것과의 가격 대비처럼 같은 형식을 정보·질문으로 바꿔 써.\n"
        "- 가격·브랜드·제품명은 확실하지 않으면 지어내지 마 (브랜드·상품 이름은 본문에 안 씀).\n"
        "- benchmark_note에는 본보기에서 무엇을 가져왔는지 한 줄로 적어."
    )


def write_post(trends, recent_issues=(), benchmarks=None, external=None, used=(), viral=False, focus=None):
    """trends: {출처: [제목...]}, recent_issues: 최근에 다룬 이슈(중복 방지)."""
    lines = []
    for source, titles in trends.items():
        lines.append(f"## {source}")
        lines.extend(f"- {t}" for t in titles)
    trend_text = "\n".join(lines)
    recent = "\n".join(f"- {r}" for r in recent_issues) or "(없음)"
    used_text = "\n".join(f"- {day} {subject}: {issue}" for day, subject, issue in used) or "(없음)"

    user_msg = (
        "아래는 오늘 한국 뉴스·검색 목록이야. 소재 참고용이야.\n\n"
        f"{trend_text}\n\n"
        f"최근에 이미 다룬 글 (주제·물건·분류가 겹치지 않게 골라):\n{recent}\n\n"
        f"최근 30일 동안 이미 올린 글 전체 (같은 물건의 같은 팁은 절대 다시 쓰지 마. 같은 물건이면 2주 안엔 아예 고르지 마):\n{used_text}\n\n"
        "주의: 요즘 글이 '필터·거름망·물때 청소'에 몰려 있어. 청소 말고 다른 각도도 골고루 골라 — "
        "몰랐던 숨은 버튼·기능, 전기요금·물값 아끼는 설정, 보관·정리법, 흔한 사용 실수, 고장 오해, 살림템 활용법.\n\n"
        "1. 주제를 이 순서로 골라 (페르소나 '다루는 주제' 참고):\n"
        "   ① 프로필('가성비있고 신박한 아이템을 리뷰합니다')에 맞는 살림템·가전 숨은 기능·주방·청소세탁 정보.\n"
        "      목록에 가전 신제품·리콜·요금·새 제도 소식이 있으면 계기로 삼고, 없어도 '이거 몰랐네' 싶은 정보면 돼.\n"
        "   ② ①로 쓸 만한 게 정말 없으면, 오늘·어제 화제가 된 깜짝 놀랄 최근 이슈 하나 (category='최근 이슈').\n"
        "   ③ 날씨·계절·난방(보일러·전기장판·패딩·한파 등)은 최근 글에 이미 있으면 절대 고르지 마. 요즘 너무 많이 썼어.\n"
        "   - 최근 글과 같은 물건(subject)이나 같은 분류가 연달아 나오지 않게 골라.\n"
        "   - issue 칸에는 고른 주제나 계기가 된 뉴스 제목을 한 줄로 적어.\n"
        "2. 페르소나의 '후킹 문법' 5가지(열린 고리, 셀프 디스 실수담, 발견감, 틀린 추측 질문)로 서로 다른 첫 줄 후킹 5개를 만들어.\n"
        "   각 후킹을 스스로 채점해: 첫 줄만 보고 '그래서 뭔데?' 하고 다음 줄을 안 읽고는 못 배기면 높은 점수.\n"
        "   첫 줄에 이유·방법(정답)이 들어 있으면 0점. 가장 높은 하나를 골라.\n"
        "3. 그 후킹으로 시작해 '글 흐름'대로 100~150자, 4~5줄 글을 써.\n"
        "   - 정답(이유·방법)은 셋째 줄부터 공개. 첫째·둘째 줄에서 답을 말하면 실패야.\n"
        "   - 주어 필수: 첫 줄에 어떤 가전·물건 얘기인지 이름을 꼭 써 ('에어프라이어', '드럼세탁기'). subject 칸에 그 이름을 적어.\n"
        "   - 구체성: 공개하는 방법에 숫자(온도·시간·횟수·금액)를 넣어. 확실하지 않은 숫자는 지어내지 마.\n"
        "   - 말투: 가르치는 명령조 대신 '나 이러고 있었네', '난 이제 이렇게 해' 같은 고백·경험 말투, 말줄임표·ㅋㅋ 자연스럽게.\n"
        "   - 안전: 제조사 설명과 다르거나 화재·감전 위험이 있는 방법은 절대 쓰지 마.\n"
        "   - 마지막 줄은 누구나 답할 열린 질문이나 살짝 틀린 추측으로 댓글을 부르게 ('나만 몰랐어?', '너네도 이랬어?ㅋㅋ').\n"
        "4. 쿠팡 상품 검색 키워드는 글에 나온 가전·주방용품이나 팁에 쓰는 물건으로 정해.\n"
        "5. 글과 어울리는 사진 프롬프트, 사진 검색어도 정해.\n"
        "6. 첫 댓글에 달 [광고] 링크 안내 위에 들어갈 후킹 한 줄(comment_hook)도 글·상품에 맞게 이모지와 함께 짧게 정해."
        + _external_text(external)
        + _benchmark_text(benchmarks)
        + (VIRAL_RULE if viral else "")
        + (_focus_text(focus) if focus else "")
    )

    post = _ask(user_msg, SCHEMA)
    if _too_much_weather(post, recent_issues):  # 날씨·난방 쏠림 막기
        print(f"[writer] 날씨·난방 주제가 또 나옴 ({post.get('subject')}) → 다시 씀")
        post = _ask(user_msg + "\n\n주의: 날씨·계절·난방 주제는 최근에 너무 많이 썼어. 이번엔 절대 쓰지 말고 "
                    "프로필 주제(살림템·가전 기능·주방·청소세탁)나 최근 이슈로 골라.", SCHEMA)
    repeat = "" if viral else _repeated(post, used)  # 공식 글은 같은 물건 다른 각도 허용
    if repeat:  # 최근에 올린 물건이 또 나오면 다시 쓴다
        print(f"[writer] 최근에 쓴 물건이 또 나옴 ({post.get('subject')} ← {repeat}) → 다시 씀")
        post = _ask(user_msg + f"\n\n주의: '{post.get('subject')}'은(는) {repeat}에 이미 올렸어. "
                    "최근 30일 목록에 없는 다른 물건으로 골라.", SCHEMA)
    if not _subject_ok(post):  # 첫 두 줄에 주어가 없으면 한 번 더 쓰게 한다
        print(f"[writer] 첫 두 줄에 주어 '{post.get('subject')}' 없음 → 다시 씀")
        post = _ask(user_msg + "\n\n주의: 지난번엔 첫 두 줄에 주어(누가/무엇이)가 빠져서 무슨 일인지 몰랐어. "
                    "첫 줄에 subject를 그대로 넣어서 다시 써.", SCHEMA)
    return post


WEATHER_WORDS = ("날씨", "난방", "보일러", "전기장판", "온수매트", "패딩", "한파", "히터", "난로", "추위", "서리", "기온")


def _too_much_weather(post, recent_issues, window=3):
    """이번 글이 날씨·난방인데 최근 글 몇 개에 이미 날씨·난방이 있으면 True."""
    this = post.get("category") == "날씨·계절·난방" or any(w in post.get("subject", "") for w in WEATHER_WORDS)
    recent = list(recent_issues)[-window:]
    return this and any(any(w in r for w in WEATHER_WORDS) for r in recent)


def _norm(text):
    return "".join(text.split())


def _repeated(post, used, days=14):
    """이번 글의 물건(subject)이 최근 N일 안에 올린 글과 같으면 그 날짜를, 아니면 ''."""
    subject = _norm(post.get("subject", ""))
    if len(subject) < 2:
        return ""
    since = (datetime.now(timezone(timedelta(hours=9))) - timedelta(days=days)).strftime("%Y-%m-%d")
    for day, old, _issue in used:
        old = _norm(old)
        if day >= since and old and (subject == old or (min(len(subject), len(old)) >= 3 and (subject in old or old in subject))):
            return day
    return ""


def _subject_ok(post):
    """subject(주인공 이름)가 본문 첫 두 줄 안에 들어 있는지."""
    subject = post.get("subject", "").replace(" ", "")
    head = "".join(post.get("text", "").splitlines()[:2]).replace(" ", "")
    words = [w for w in post.get("subject", "").split() if len(w) >= 2]
    return bool(subject) and (subject in head or any(w in head for w in words))


def similarity(a, b):
    """두 글이 얼마나 같은지 0~1 (띄어쓰기·줄바꿈 무시)."""
    import difflib
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def remake_post(original, used=()):
    """조회수 잘 나온 내 글(original: {'text','views',...})을 같은 주제·후킹 구조로 새로 쓴다.

    쓰레드는 같은 글 반복을 싫어하므로 첫 줄·문장·디테일은 바꾸고, 원문과 너무 비슷하면 한 번 더 쓴다.
    """
    used_text = "\n".join(f"- {day} {subject}: {issue}" for day, subject, issue in used) or "(없음)"
    user_msg = (
        f"아래는 우리 계정에서 조회수가 크게 터진 글이야 (조회 {original.get('views', 0):,} · "
        f"좋아요 {original.get('likes', 0)} · 댓글 {original.get('replies', 0)}, {original.get('date', '')} 게시).\n\n"
        f"[원문]\n{original['text']}\n\n"
        "이 글을 '리메이크'해서 다시 올릴 거야. 같은 물건·같은 핵심 정보·같은 후킹 구조(실수담 고백 → 몰랐던 이유 → "
        "난 이제 이렇게 → 사람마다 답이 다른 질문)는 살리되, 처음 보는 사람에겐 새 글처럼 보이게 다시 써.\n"
        "리메이크 규칙:\n"
        "1. 첫 줄은 원문과 다른 말로 시작해. 원문 첫 줄의 표현('30년 동안 이렇게' 같은 문구)을 그대로 쓰지 마. "
        "같은 실수를 다른 장면·다른 말로 고백해 (예: 엄마한테 배운 대로, 신혼 때부터, 버튼 위치 등).\n"
        "2. 문장 순서·길이·말끝을 바꿔. 원문 문장을 거의 그대로 가져오면 실패야. 겹치는 단어가 적을수록 좋아.\n"
        "3. 핵심 정보(숫자·방법)는 사실 그대로 유지하되 표현을 바꿔. 새 숫자를 지어내지 마.\n"
        "4. 마지막 질문도 원문과 다른 말로, 그래도 사람마다 답이 다른 질문으로 끝내.\n"
        "5. 길이는 원문과 비슷하게 (100~150자, 4~5줄). 첫 줄에 물건 이름(subject) 꼭.\n"
        "6. 페르소나의 '후킹 문법'으로 첫 줄 후보 5개를 만들고 채점해서 가장 센 걸 골라. 첫 줄에 정답 있으면 0점.\n"
        "7. issue 칸에는 '리메이크: ' 뒤에 원문 첫 줄을 적어. benchmark_note에는 원문에서 무엇을 살리고 무엇을 바꿨는지 한 줄.\n"
        "8. 사진은 원문과 다른 장면으로 (image_prompt·photo_query는 같은 물건이지만 다른 각도·다른 상황).\n\n"
        f"참고: 최근 30일 올린 글 (이 글들과도 문장이 겹치지 않게):\n{used_text}"
    )
    post = _ask(user_msg, SCHEMA, task="리메이크")
    first_new = (post.get("text", "").splitlines() or [""])[0]
    first_old = (original["text"].splitlines() or [""])[0]
    sim = similarity(post.get("text", ""), original["text"])
    if sim > 0.5 or similarity(first_new, first_old) > 0.6 or not _subject_ok(post):
        print(f"[writer] 리메이크가 원문과 너무 비슷함 (전체 {sim:.2f}) 또는 주어 없음 → 다시 씀")
        post = _ask(user_msg + "\n\n주의: 지난번 결과가 원문과 너무 비슷했어. 첫 줄과 문장을 완전히 다른 말로, "
                    "첫 줄엔 물건 이름을 넣어서 다시 써.", SCHEMA, task="리메이크")
    post["remake_similarity"] = round(similarity(post.get("text", ""), original["text"]), 2)
    return post


TEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "hooks": SCHEMA["properties"]["hooks"],
        "text": SCHEMA["properties"]["text"],
    },
    "required": ["hooks", "text"],
    "additionalProperties": False,
}


def rewrite_text(issue, angle, old_text):
    """같은 이슈로 후킹과 문장만 새로 쓴다."""
    user_msg = (
        f"이슈: {issue}\n"
        f"살림 시선: {angle}\n\n"
        f"지난번 글:\n{old_text}\n\n"
        "같은 주제로 글만 다시 써 줘. 페르소나의 '후킹 문법'(열린 고리, 셀프 디스 실수담, 발견감, 틀린 추측 질문)으로\n"
        "첫 줄 후보 5개를 만들고 스스로 채점해. 첫 줄만 보고 다음 줄을 안 읽고는 못 배기면 높은 점수,\n"
        "첫 줄에 이유·방법(정답)이 들어 있으면 0점. 가장 높은 하나로 시작해 '글 흐름'대로 100~150자, 4~5줄로 써.\n"
        "정답은 셋째 줄부터 공개하고, 첫 줄에 가전·물건 이름은 꼭 넣어. 지난번 문장은 되풀이하지 마."
    )
    return _ask(user_msg, TEXT_SCHEMA, task="다시 쓰기")


MEDIA_SCHEMA = {
    "type": "object",
    "properties": {k: SCHEMA["properties"][k] for k in
                   ("issue", "angle", "category", "subject", "hooks", "text", "product_keyword", "comment_hook")},
    "required": ["issue", "angle", "category", "subject", "hooks", "text", "product_keyword", "comment_hook"],
    "additionalProperties": False,
}


def write_for_media(about, kind, used=(), external=None, images=(), videos=0):
    """gil이 보낸 영상·사진(또는 인용할 글) 위에 얹을 글을 쓴다. about: gil이 적은 물건·주제."""
    used_text = "\n".join(f"- {day} {subject}: {issue}" for day, subject, issue in used) or "(없음)"
    if kind == "photo":
        return _write_for_photo(about, used_text, external, images, videos)
    where = ("이 글은 다른 사람의 쓰레드 영상 글을 '인용'해서 그 위에 얹는 글이야. 영상은 아래에 따로 보여."
             if kind == "quote" else "이 글은 영상과 함께 올라가. 영상에서 물건을 직접 써 보는 장면이 나와.")
    user_msg = (
        f"{where}\n영상 속 물건 (gil 메모): {about}\n\n"
        f"최근 30일 동안 올린 글 (같은 문장·같은 팁은 되풀이하지 마):\n{used_text}\n\n"
        "1. 영상 내용은 위 메모로만 알 수 있어. 메모에 없는 기능·숫자·가격은 지어내지 마.\n"
        "2. 페르소나의 '후킹 문법'으로 첫 줄 후보 5개를 만들고 스스로 채점해. 첫 줄에 정답이 있으면 0점.\n"
        "   불편 장면으로 시작해 '나만 그래?' 같은 공감을 부르는 방식이 잘 맞아.\n"
        "3. 가장 센 후킹으로 시작해 100~150자, 4~5줄로 써. 첫 줄에 물건 이름(subject)을 꼭 넣어.\n"
        "   해결(이 물건)은 셋째 줄부터. 영상을 가리키는 말('영상 봐봐', '이거 봐')을 한 번 넣어.\n"
        "4. 마지막 줄은 누구나 답할 쉬운 질문으로 댓글을 불러.\n"
        "5. issue 칸에는 '영상: ' 뒤에 물건을 한 줄로, product_keyword는 쿠팡에서 같은 물건을 찾을 키워드로."
        + _external_text(external)
    )
    post = _ask(user_msg, MEDIA_SCHEMA, task="사진 글")
    if not _subject_ok(post):
        post = _ask(user_msg + "\n\n주의: 첫 두 줄에 물건 이름이 빠졌어. 첫 줄에 subject를 그대로 넣어서 다시 써.",
                    MEDIA_SCHEMA, task="사진 글")
    return post


def _write_for_photo(topic, used_text, external, images, videos=0):
    """gil이 직접 고른 사진과 주제로 글을 쓴다. 사진은 Claude가 함께 본다."""
    many = ""
    if len(images) + videos > 1:
        many = (f"사진 {len(images)}장" + (f"과 영상 {videos}개" if videos else "")
                + "가 한 글에 넘겨 보기로 올라가. 영상은 너에게 안 보이니 사진과 메모로만 판단해.\n")
    user_msg = (
        "이 글은 gil이 직접 보낸 사진과 함께 올라가. 사진을 보고, 아래 주제로 써.\n"
        f"{many}"
        f"제품명·주제 (gil 메모): {topic}\n(제품명이면 그 물건이 주인공이야. 첫 줄 subject에 그 물건 이름을 넣어.)\n\n"
        f"최근 30일 동안 올린 글 (같은 문장·같은 팁은 되풀이하지 마):\n{used_text}\n\n"
        "1. 주제와 사진에서 보이는 것만 써. 확실하지 않은 기능·숫자·가격은 지어내지 마.\n"
        "2. 페르소나의 '후킹 문법'으로 첫 줄 후보 5개를 만들고 스스로 채점해. 첫 줄에 정답이 있으면 0점.\n"
        "3. 가장 센 후킹으로 시작해 '글 흐름'대로 100~150자, 4~5줄로 써. 첫 줄에 물건 이름(subject)을 꼭 넣어.\n"
        "   정답(방법·이유)은 셋째 줄부터. 안전하지 않은 방법은 절대 쓰지 마.\n"
        "4. 마지막 줄은 누구나 답할 쉬운 질문으로 댓글을 불러.\n"
        "5. issue 칸에는 '사진: ' 뒤에 주제를 한 줄로, product_keyword는 이 글과 어울리는 쿠팡 상품 검색어로."
        + _external_text(external)
    )
    content = user_msg
    if images:
        content = [{"type": "image", "source": {"type": "base64",
                                                "media_type": "image/png" if img[:4] == b"\x89PNG" else "image/jpeg",
                                                "data": base64.b64encode(img).decode()}}
                   for img in images[:10]] + [{"type": "text", "text": user_msg}]
    post = _ask(content, MEDIA_SCHEMA, task="사진 글")
    if not _subject_ok(post):
        retry = "\n\n주의: 첫 두 줄에 물건 이름이 빠졌어. 첫 줄에 subject를 그대로 넣어서 다시 써."
        post = _ask(content[:-1] + [{"type": "text", "text": user_msg + retry}] if images else user_msg + retry,
                    MEDIA_SCHEMA, task="사진 글")
    return post


HOOK_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {"type": "array", "items": {"type": "string"},
                  "description": "화면 위에 크게 얹을 자막 1~2줄. 줄마다 공백 포함 12자 안팎"},
    },
    "required": ["lines"],
    "additionalProperties": False,
}


def _short_lines(text, width=12):
    """글 첫 줄을 자막 두 줄로 자른다 (Claude가 안 될 때 쓰는 예비)."""
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
        if len(lines) == 2:
            break
    if cur and len(lines) < 2:
        lines.append(cur)
    return lines[:2]


def overlay_hook(text):
    """재편집한 사진·영상 첫 화면에 얹을 짧은 후킹 자막 (1~2줄)."""
    msg = ("아래 쓰레드 글과 함께 올라갈 사진·영상의 첫 화면에 크게 얹을 후킹 자막을 만들어.\n"
           "- 1~2줄, 줄마다 공백 포함 12자 안팎. 화면을 넘기던 손가락이 멈출 만큼 궁금하게.\n"
           "- 글의 정답은 자막에 쓰지 마 (정답은 글에서). 글에 없는 숫자·가격은 지어내지 마.\n"
           "- 이모지·따옴표·해시태그 없이.\n\n"
           f"글:\n{text}")
    try:
        lines = [x.strip() for x in _ask(msg, HOOK_SCHEMA, model=LIGHT_MODEL, task="후킹 자막")["lines"] if x.strip()]
        if lines:
            return lines[:2]
    except Exception as e:
        print(f"[writer] 후킹 자막 실패, 글 첫 줄로 대신: {e}")
    return _short_lines(text.strip().splitlines()[0] if text.strip() else "")


SCENES_SCHEMA = {
    "type": "object",
    "properties": {
        "scenes": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "caption": {"type": "string", "description": "화면 말풍선 자막, 공백 포함 12자 안팎"},
                "narration": {"type": "string", "description": "AI 목소리로 읽을 한 문장, 25자 안팎 반말"},
                "highlight": {"type": "string", "description": "자막에서 금색으로 강조할 핵심 단어 하나 (자막에 그대로 있는 말)"},
                "photo": {"type": "string", "description": "'product' = 이 장면엔 그 물건이 집에서 쓰이는 생활 사진. 아니면 이 장면에 어울리는 생활 사진을 영어 한두 문장으로 (사람 얼굴·글자 없이)"},
                "photo_subject": {"type": "string", "description": "그 생활 사진의 주인공 물건·장면을 한국어로 짧게 (product면 빈칸)"},
                "photo_subject_en": {"type": "string", "description": "photo_subject의 영어 (product면 빈칸)"},
            },
            "required": ["caption", "narration", "highlight", "photo", "photo_subject", "photo_subject_en"],
            "additionalProperties": False}},
    },
    "required": ["scenes"],
    "additionalProperties": False,
}


def product_video_script(text, product):
    """상품 사진 한 장으로 만드는 10초 안팎 쇼츠의 4장면 자막·내레이션 (생활정보 컨셉)."""
    msg = ("살림 생활정보 쇼츠를 10초 안팎으로 만들 거야. 장면 4개의 자막과 내레이션을 써.\n"
           "컨셉: 상품 광고가 아니라 '살림 꿀팁'. 흐름: ① 누구나 겪는 불편·실수 장면 (후킹, 정답 없이) → "
           "② 왜 그런지 / 몰랐던 사실 → ③ 해결 방법 (이 물건은 방법 중 하나로 자연스럽게) → "
           "④ '자세한 건 댓글에' 같은 마무리.\n"
           "- 자막은 12자 안팎, 내레이션은 25자 안팎의 반말 한 문장. 이모지·해시태그 없이.\n"
           "- 순위·가격·'강추'·'구매' 같은 광고 말투 금지. 직접 써 본 척('써봤는데', '샀는데') 금지.\n"
           "- 글·상품명에 없는 기능·숫자는 지어내지 마. 아래 글과 같은 이야기를 짧고 리듬감 있게.\n"
           "- 장면마다 다른 사진이 나와. ③ 해결 장면 하나만 photo='product'(물건 사진), 나머지 장면은 "
           "그 장면 내용에 맞는 서로 다른 생활 사진을 영어로 묘사해 (불편한 상황, 원인, 깔끔해진 결과 등). "
           "photo_subject는 그 사진의 주인공 물건 (예: 가방 안에 묶어 둔 기저귀 봉투).\n\n"
           f"물건: {product.get('name', '')}\n글:\n{text}")
    scenes = _ask(msg, SCENES_SCHEMA, model=LIGHT_MODEL, task="상품 영상 대본")["scenes"]
    return [x for x in scenes if x.get("caption", "").strip()][:5]


BEST_SCHEMA = {
    "type": "object",
    "properties": {k: SCHEMA["properties"][k] for k in
                   ("issue", "angle", "category", "subject", "subject_en", "hooks", "text",
                    "image_prompt", "photo_query", "product_keyword", "comment_hook")},
    "required": ["issue", "angle", "category", "subject", "subject_en", "hooks", "text",
                 "image_prompt", "photo_query", "product_keyword", "comment_hook"],
    "additionalProperties": False,
}


def write_for_best(product, used=(), external=None, image=None, fix=""):
    """쿠팡 인기 상품을 계기로 '생활정보' 글을 쓴다. 상품은 해결책 중 하나로만, 링크는 첫 댓글.
    fix: 톤 검수에서 돌려받은 고칠 점 (다시 쓸 때)."""
    used_text = "\n".join(f"- {day} {subject}: {issue}" for day, subject, issue in used) or "(없음)"
    user_msg = (
        "이 글은 상품 홍보가 아니라 '살림 생활정보' 글이야. 아래 물건이 많이 팔린다는 걸 계기로, "
        "그 물건이 해결하는 생활 속 불편과 꿀팁을 알려 줘. 쿠팡 링크는 첫 댓글에 따로 달려.\n"
        f"물건: {product['name']}\n\n"
        f"최근 30일 동안 올린 글 (같은 주제·같은 팁은 되풀이하지 마):\n{used_text}\n\n"
        "1. 주인공은 '생활 문제와 해결 정보'야. 물건은 셋째 줄 이후에 해결 방법 중 하나로 자연스럽게 한 번만 나와.\n"
        "   상품명 전체를 쓰지 말고 '롤 봉투', '냄새 차단 봉투'처럼 물건의 종류로 불러.\n"
        "2. 순위·'1위'·가격·'강추'·'사세요'·'할인' 같은 광고 말투 금지. 직접 써 본 후기처럼 쓰지 마 (지어낸 경험 금지).\n"
        "3. 확실한 일반 상식과 사진·물건 이름으로 알 수 있는 것만 써. 숫자·기능은 지어내지 마. 안전하지 않은 방법 금지.\n"
        "4. 페르소나의 '후킹 문법'으로 첫 줄 후보 5개를 만들고 스스로 채점해. 첫 줄에 정답이 있으면 0점.\n"
        "5. 가장 센 후킹으로 시작해 100~150자, 4~5줄. subject는 생활 속 물건 종류(예: 음식물 쓰레기 봉투)로, 첫 줄에 넣어.\n"
        "6. 마지막 줄은 누구나 답할 쉬운 경험 질문으로 댓글을 불러.\n"
        "7. issue는 '생활정보: ' 뒤에 주제 한 줄, product_keyword는 이 물건을 쿠팡에서 찾을 짧은 검색어.\n"
        "8. image_prompt·photo_query는 이 물건이 실제 집에서 쓰이는 장면 (쿠팡 사진이 없을 때 씀)."
        + (f"\n\n지난번 검수에서 지적된 점 (꼭 고쳐): {fix}" if fix else "")
        + _external_text(external)
    )
    content = user_msg
    if image:
        content = [{"type": "image", "source": {"type": "base64",
                                                "media_type": "image/png" if image[:4] == b"\x89PNG" else "image/jpeg",
                                                "data": base64.b64encode(image).decode()}},
                   {"type": "text", "text": user_msg}]
    return _ask(content, BEST_SCHEMA, task="생활정보 글")


TONE_SCHEMA = {
    "type": "object",
    "properties": {
        "ad_like": {"type": "boolean", "description": "광고·홍보처럼 읽히면 true (순위·가격·구매 권유·상품명 나열·과장)"},
        "fake_review": {"type": "boolean", "description": "직접 써 본 것처럼 지어낸 경험이 있으면 true"},
        "info_ok": {"type": "boolean", "description": "생활정보·꿀팁이 글의 중심이면 true"},
        "reason": {"type": "string", "description": "판단 이유 한 줄"},
        "fix": {"type": "string", "description": "문제가 있으면 다시 쓸 때 고칠 점 한두 문장, 없으면 빈 문자열"},
    },
    "required": ["ad_like", "fake_review", "info_ok", "reason", "fix"],
    "additionalProperties": False,
}


def check_tone(text, product_name=""):
    """글이 '생활정보' 컨셉에 맞는지 검수 (광고 말투·지어낸 후기·정보 중심 여부). 가벼운 모델."""
    msg = ("아래 쓰레드 글을 깐깐하게 검수해. 이 계정은 살림 생활정보 계정이고, 상품 링크는 첫 댓글에만 달려. "
           "본문이 광고처럼 읽히거나 직접 써 본 척 지어낸 경험이 있으면 안 돼.\n"
           f"관련 물건: {product_name}\n글:\n{text}")
    return _ask(msg, TONE_SCHEMA, model=LIGHT_MODEL, task="톤 검수")


def tone_ok(v):
    return bool(v) and v["info_ok"] and not v["ad_like"] and not v["fake_review"]


def _ask(user_msg, schema, model=MODEL, task="글쓰기"):
    """user_msg는 글자, 또는 사진이 섞인 내용 목록."""
    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        system=PERSONA,
        messages=[{"role": "user", "content": user_msg}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude가 이번 글쓰기를 거절했어요.")
    _log_usage(task, response)
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def _log_usage(task, response):
    """호출마다 모델·토큰 수를 state/api_usage.jsonl에 한 줄씩 남긴다 (비용 점검용, 글 내용은 안 남김)."""
    try:
        u = response.usage
        row = {"t": datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M"), "task": task,
               "model": response.model, "in": u.input_tokens, "out": u.output_tokens,
               "cache_r": getattr(u, "cache_read_input_tokens", 0) or 0}
        lines = USAGE_LOG.read_text(encoding="utf-8").splitlines() if USAGE_LOG.exists() else []
        lines = (lines + [json.dumps(row, ensure_ascii=False)])[-USAGE_KEEP:]
        USAGE_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as e:  # 기록 실패가 글쓰기를 막으면 안 됨
        print(f"[writer] 사용량 기록 실패: {e}")


SNAP_SCHEMA = {
    "type": "object",
    "properties": {
        "is_post": {"type": "boolean", "description": "쓰레드(SNS) 글 화면이 맞는지"},
        "author": {"type": "string", "description": "작성자 아이디 (안 보이면 빈 문자열)"},
        "text": {"type": "string", "description": "본문 글자 그대로 (줄바꿈 유지, 댓글 제외)"},
        "views": {"type": "integer", "description": "조회수 (안 보이면 -1, '1.2만'은 12000)"},
        "likes": {"type": "integer", "description": "좋아요 수 (안 보이면 -1)"},
        "replies": {"type": "integer", "description": "댓글 수 (안 보이면 -1)"},
        "reposts": {"type": "integer", "description": "리포스트 수 (안 보이면 -1)"},
        "hook_type": {"type": "string", "description": "첫 줄 후킹 유형 (숫자 충격/반전/손해 경고/질문/비밀 공개/공감/기타)"},
        "why_it_works": {"type": "string", "description": "이 글이 잘 퍼진 이유를 형식 관점에서 1~2문장"},
        "format_rules": {"type": "array", "items": {"type": "string"},
                         "description": "다른 글에 옮겨 쓸 수 있는 형식 규칙 2~4개 (줄 수, 첫 줄 길이, 끝맺음 등)"},
    },
    "required": ["is_post", "author", "text", "views", "likes", "replies", "reposts",
                 "hook_type", "why_it_works", "format_rules"],
    "additionalProperties": False,
}


def read_snapshot(image_bytes, note=""):
    """쓰레드 인기글 스냅샷(사진)을 읽어 글·숫자·잘된 이유를 뽑는다."""
    media = "image/png" if image_bytes[:4] == b"\x89PNG" else "image/jpeg"
    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model=LIGHT_MODEL,
        max_tokens=8000,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media,
                                         "data": base64.b64encode(image_bytes).decode()}},
            {"type": "text", "text": "이건 벤치마킹할 쓰레드 인기글 스냅샷이야. 화면에 보이는 대로 읽고 분석해 줘."
                                     + (f"\n보낸 사람 메모: {note}" if note else "")},
        ]}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SNAP_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    _log_usage("캡처 읽기", response)
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "seen": {"type": "string", "description": "사진의 주인공 물건이 무엇인지 한국어로 짧게 (예: 가정용 빌트인 가스레인지)"},
        "match": {"type": "boolean",
                  "description": "글의 물건(subject)이 사진에 또렷이 보이고, 비슷한 다른 물건이 아니면 true"},
        "reason": {"type": "string", "description": "판단 이유 한 줄 (한국어)"},
        "fix": {"type": "string",
                "description": "match가 false면, 다시 생성할 때 덧붙일 영어 지시 한두 문장 (무엇을 빼고 무엇을 보여야 하는지). true면 빈 문자열"},
        "text_boxes": {
            "type": "array",
            "description": "사진 속에 글자(한글·영어·숫자·깨진 글자 모양·상표 글씨)가 보이는 곳마다 상자 하나. "
                           "사진 전체를 0~1로 본 비율 좌표(x0,y0 왼쪽 위, x1,y1 오른쪽 아래). 글자가 없으면 빈 배열",
            "items": {"type": "object",
                      "properties": {"x0": {"type": "number"}, "y0": {"type": "number"},
                                     "x1": {"type": "number"}, "y1": {"type": "number"}},
                      "required": ["x0", "y0", "x1", "y1"], "additionalProperties": False},
        },
    },
    "required": ["seen", "match", "reason", "fix", "text_boxes"],
    "additionalProperties": False,
}


def check_photo(image_bytes, subject, subject_en="", text=""):
    """사진이 글의 물건과 맞는지 Claude가 눈으로 확인한다. {seen, match, reason, fix}"""
    head = image_bytes[:12]
    media = ("image/png" if head[:4] == b"\x89PNG" else "image/webp" if head[8:12] == b"WEBP"
             else "image/gif" if head[:3] == b"GIF" else "image/jpeg")
    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model=LIGHT_MODEL,
        max_tokens=4000,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media,
                                         "data": base64.b64encode(image_bytes).decode()}},
            {"type": "text", "text": (
                "이 사진은 아래 쓰레드 글에 붙일 사진이야. 사진이 글과 맞는지 깐깐하게 검수해 줘.\n"
                f"글의 물건(subject): {subject}" + (f" ({subject_en})" if subject_en else "") + "\n"
                f"글:\n{text}\n\n"
                "규칙: 사진의 주인공이 정확히 그 물건이어야 match=true. 비슷하지만 다른 물건이면 false "
                "(예: 휴대용 가스버너 글인데 집에 붙박이된 가스레인지·인덕션, 세탁기 글인데 건조기). "
                "물건이 아주 작거나 잘려서 무엇인지 알아보기 어려워도 false. 분위기·구도·화질은 따지지 마.\n"
                "그리고 사진 속 글자(포장·라벨·간판·화면의 글씨, 깨진 한글 같은 글자 모양 포함)를 작은 것까지 모두 찾아 "
                "text_boxes에 넉넉한 상자로 적어 줘. 글자가 없으면 빈 배열.")},
        ]}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": CHECK_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    _log_usage("사진 검수", response)
    text_out = next(b.text for b in response.content if b.type == "text")
    return json.loads(text_out)


def _engagement(x):
    """조회수가 있으면 조회수, 없으면 좋아요·댓글·공유로 대신 잰 인기 점수."""
    if x.get("views", -1) >= 0:
        return x["views"]
    return sum(max(x.get(k, -1), 0) for k in ("likes", "replies", "reposts")) * 10


def _external_text(external):
    """gil이 보내 준 다른 계정 인기글 스냅샷 분석을 프롬프트용 글로 만든다."""
    if not external:
        return ""
    # 최근 7일 안에 보낸 글은 조회수를 몰라도(-1) 꼭 넣는다. 예전엔 조회수 순으로만 골라서
    # 조회수 없는 새 캡처가 빠지는 문제가 있었음 (2026-11-24).
    since = (datetime.now() - timedelta(days=7)).isoformat()
    fresh = [x for x in external if x.get("added_at", "") >= since]
    fresh.sort(key=lambda x: x.get("added_at", ""), reverse=True)
    rest = sorted([x for x in external if x not in fresh], key=_engagement, reverse=True)
    picks = (fresh + rest)[:6]
    parts = []
    for x in picks:
        views = f"조회 {x['views']:,}" if x.get("views", -1) >= 0 else "조회 ?"
        parts.append(f"[{views} · 좋아요 {x.get('likes', '?')} · 후킹: {x.get('hook_type', '')}]\n"
                     f"{x['text'][:300]}\n→ 잘된 이유: {x.get('why_it_works', '')}\n"
                     f"→ 형식 규칙: {' / '.join(x.get('format_rules', []))}")
    return ("\n\n## 벤치마킹: 다른 계정에서 조회수가 높았던 글 (gil이 직접 고른 것, 가장 중요)\n"
            + "\n\n".join(parts)
            + "\n\n이 글들의 '형식 규칙'과 후킹 방식을 우선 따라 해. 내용·문장은 절대 베끼지 마.")


REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "replies": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "댓글 id 그대로"},
                "skip": {"type": "boolean", "description": "광고·스팸·욕설·시비·뜻 없는 댓글이라 답하지 않는 게 나으면 true"},
                "reason": {"type": "string", "description": "skip이면 이유 한 줄, 아니면 빈 문자열"},
                "reply": {"type": "string", "description": "답글 (skip이어도 무난한 답 하나는 써 둠)"},
                "vague": {"type": "boolean", "description": "뜻이 애매해서 무슨 말인지 모르겠는 댓글이면 true (답 안 하고 그냥 넘김)"},
                "auto_ok": {"type": "boolean", "description": "확인 없이 바로 올려도 되는 단순 공감·칭찬·경험 나눔 댓글이면 true"},
            },
            "required": ["id", "skip", "reason", "reply", "vague", "auto_ok"],
            "additionalProperties": False,
        }},
    },
    "required": ["replies"],
    "additionalProperties": False,
}

REPLY_RULE = """내 쓰레드 글에 달린 댓글에 답글을 써 줘. 댓글마다 따로.

답글 규칙:
- 편한 반말. 동네 친한 언니/형이 대댓글 다는 느낌. 1~2문장, 15~60자
- 댓글 내용을 꼭 짚어서 답함 (아무 댓글에나 붙일 수 있는 "감사해~" 같은 말만 쓰지 않음)
- 질문이면 아는 만큼 짧게 답함. 확실하지 않은 숫자·제품 정보는 지어내지 않고 "나는 이렇게 해 봤어" 식으로
- 상대가 꿀팁을 더 알려 주면 고마움 + 나도 해 보겠다는 반응
- 링크·URL·해시태그·상품명·브랜드·"프로필 보러 와" 같은 홍보는 절대 넣지 않음
- 이모지는 0~1개. 느낌표 남발 금지
- 아래 '최근에 단 답글'과 같은 문장·같은 시작 말을 되풀이하지 않음
- 광고·스팸·욕설·시비·정치 얘기는 skip=true (그래도 reply엔 무난한 답 하나)

vague (아예 무시할 댓글):
- true: 무슨 뜻인지 애매한 댓글. 맥락 없는 한두 글자, 'ㅋㅋ'·'ㅎ'·이모지만, 글과 상관없는 말, 비꼬는지 칭찬인지 모를 말
- false: 짧아도 뜻이 분명한 공감("몰랐네", "대박 꿀팁"), 질문·불만·문의처럼 뜻이 분명한 댓글

auto_ok (주인 확인 없이 바로 올려도 되는지):
- true: 단순 공감("나도 그래", "몰랐네"), 칭찬·고마움, 자기 경험·꿀팁 나눔처럼 어떤 답을 해도 문제없는 댓글
- false: 질문(물음표가 없어도 묻는 말), 가격·구매처·링크·제품명 문의, 불만·지적·반박·틀렸다는 말,
  건강·안전·돈·사고처럼 민감한 얘기, vague=true·skip=true인 댓글
- 조금이라도 헷갈리면 false"""


def write_replies(comments, recent_sent=(), force=False):
    """댓글 목록 → [{"id", "skip", "reason", "reply"}]. force=True면 skip 없이 꼭 답을 씀."""
    rows = "\n\n".join(
        f"[댓글 id: {c['id']}]\n내 글: {c['post_text'][:200]}\n@{c['user']} 댓글: {c['text']}" for c in comments)
    recent = "\n".join(f"- {t}" for t in recent_sent[-30:]) or "(없음)"
    extra = "\n- 이번엔 skip하지 말고 앞과 다른 말투로 새로 써 줘" if force else ""
    msg = f"{REPLY_RULE}{extra}\n\n## 최근에 단 답글\n{recent}\n\n## 댓글들\n{rows}"
    return _ask(msg, REPLY_SCHEMA, model=LIGHT_MODEL, task="댓글 답글")["replies"]
