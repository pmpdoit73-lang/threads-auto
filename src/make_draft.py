"""초안을 만들어 버튼과 함께 텔레그램으로 보낸다.

실행: python src/make_draft.py
"""

import os
import sys
import traceback
from datetime import datetime

import draft
import telegram


def main():
    redo = os.environ.get("REDO_ID", "").strip()
    if redo:  # 이미 보낸 초안을 다른 이슈로 다시 쓰기 (🆕 버튼과 같음), REDO_MODE=text면 주제는 두고 글만
        d = draft.load(redo)
        if os.environ.get("REDO_MODE", "").strip() == "text":
            draft.retext(d)
        else:
            draft.rewrite(d)
        draft.send(d)
        print(f"[make_draft] 초안 {redo} 새 이슈로 다시 보냄")
        return
    remake = os.environ.get("REMAKE", "").strip()
    if remake:  # 조회수 잘 나온 글을 조금 바꿔서 다시 올리기 (숫자 = 몇 개)
        picks = draft.pick_remake_sources(int(remake) if remake.isdigit() else 1)
        if not picks:
            telegram.send_text("🔁 리메이크할 글이 없어요 (조회 1000 넘는 글이 없거나 2주 안에 이미 다시 올림)")
            return
        for original in picks:
            d = draft.create_remake(original)
            draft.send(d)
            print(f"[make_draft] 리메이크 초안 {d['id']} 전송 (게시 예정 {d['publish_at']})")
        return
    bench = os.environ.get("BENCH", "").strip()
    if bench:  # gil이 보낸 벤치마킹 캡처를 본보기로 시험 글 만들기 (숫자 = 몇 개)
        focuses = draft.pick_bench_focus(int(bench) if bench.isdigit() else 1)
        if not focuses:
            telegram.send_text("🧪 본보기로 쓸 벤치마킹 캡처가 없어요")
            return
        for focus in focuses:
            d = draft.create_bench(focus)
            draft.send(d)
            print(f"[make_draft] 벤치마킹 시험 초안 {d['id']} 전송 (게시 예정 {d['publish_at']})")
        return
    best = os.environ.get("BEST", "").strip()
    if best:  # 쿠팡 살림 카테고리 베스트 상품으로 글 + 상품 영상 (숫자 = 몇 개, 예약 시간 밖 추가 글)
        make_best([None] * (int(best) if best.isdigit() else 1))
        return
    force = os.environ.get("FORCE") == "1"  # Actions 탭에서 수동 실행하면 바로 만듦
    now = datetime.now(draft.KST)
    slot = draft.slot_to_fill(now, force)
    if slot:
        d = draft.create(slot)
        draft.send(d)
        print(f"[make_draft] 초안 {d['id']} 전송 완료 (게시 예정 {d['publish_at']})")
    else:
        print("[make_draft] 지금 채울 기존 글 회차가 없어요 (이미 초안이 있거나 아직 이름)")
    best_slots = draft.best_slots_to_fill(now)  # 새 버전 영상 글 회차 (하루 4번)
    if best_slots:
        try:
            make_best(best_slots)
        except Exception as e:  # 영상 글이 실패해도 기존 글은 이미 보냈음
            print(f"[make_draft] 영상 글 실패: {e}")
            telegram.send_text(f"⚠️ 인기상품 영상 글 만들기 실패: {e}")


def make_best(slots):
    """slots마다 인기상품 영상 글 하나씩 (None이면 예약 시간 밖 추가 글). 사진 검수에서 떨어지면 다음 후보로."""
    picks = draft.pick_best(len(slots) + 4, per_category=3)  # 사진 검수에서 떨어질 때를 대비한 예비 후보
    made, skipped = 0, []
    for product in picks:
        if made >= len(slots) or len(skipped) >= 4:
            break
        try:
            d = draft.create_best(product, slot=slots[made])
        except draft.SkipProduct as e:
            skipped.append(f"{product['name'][:20]}: {e}")
            print(f"[make_draft] 건너뜀 — {product['name'][:30]}: {e}")
            continue
        draft.send(d)
        made += 1
        print(f"[make_draft] 베스트 상품 초안 {d['id']} 전송 (게시 예정 {d['publish_at']})")
    if not made:
        telegram.send_text("🏆 이번엔 사진 검수를 통과한 인기상품이 없어요.\n" + "\n".join(skipped[:4]))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[make_draft] 실패: {e}")
        # Actions 로그를 못 볼 때를 위해 오류 내용을 저장소에 남김 (비밀값은 안 들어감)
        os.makedirs("state", exist_ok=True)
        with open("state/last_draft_error.txt", "w", encoding="utf-8") as f:
            f.write(f"{datetime.now(draft.KST).isoformat()}\n{traceback.format_exc()}")
        try:
            telegram.send_text(f"⚠️ 초안 만들기 실패: {e}")
        except Exception:
            pass
        sys.exit(1)
