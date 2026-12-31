"""20분마다 실행: 텔레그램 버튼 눌림을 반영하고, 시간이 된 초안을 쓰레드에 올린다.

실행: python src/poll.py
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import benchmarks
import draft
import hosting
import media
import pc_images
import replies
import telegram
import threads_api
import writer

OFFSET_FILE = Path(__file__).resolve().parent.parent / "state" / "telegram_offset.txt"


def _bot_id():
    return telegram.bot_id()


def read_offset():
    """저장된 위치를 읽는다. 봇이 바뀌었으면 처음(0)부터."""
    try:
        text = OFFSET_FILE.read_text().strip()
        if ":" not in text:  # 예전 형식(봇 번호 없음)은 지금 봇 것으로 봄
            return int(text)
        bot, value = text.split(":")
        return int(value) if bot == _bot_id() else 0
    except (FileNotFoundError, ValueError):
        return 0


def write_offset(value):
    OFFSET_FILE.parent.mkdir(exist_ok=True)
    OFFSET_FILE.write_text(f"{_bot_id()}:{value}")


def bot_changed():
    """봇을 새로 바꿨는지 (저장된 봇 번호와 다르면 바뀐 것)."""
    try:
        text = OFFSET_FILE.read_text().strip()
    except FileNotFoundError:
        return False
    return ":" in text and text.split(":")[0] != _bot_id()


def resend_open_drafts():
    """봇을 바꾸면 옛 봇 메시지의 버튼은 새 봇에 안 닿으니, 열린 초안을 새 봇으로 다시 보낸다."""
    for d in draft.open_drafts():
        if d["status"] in ("pending", "approved"):
            draft.send(d)
            print(f"[poll] 새 봇으로 {d['id']} 다시 보냄")


# ---------- 게시 ----------

def _media_problem(e):
    """사진·영상 때문에 실패했는가 (그럼 글만이라도 올린다, 12-04 gil '발행이 되는 게 중요')."""
    if isinstance(e, hosting.UploadFailed):
        return True
    msg = str(e).lower()
    return any(k in msg for k in ("not supported", "media not found", "2207", "쓰레드 준비 실패"))


# 12-04 gil: "글만 올리면 의미가 없어" → 글만 게시는 끔. 사진·영상이 안 올라가면 게시하지 않고
# 다음 확인(20분마다) 때 다시 시도, 예정보다 STALE_AFTER(6시간) 넘게 늦으면 건너뜀.
TEXT_ONLY_FALLBACK = False


class MediaWait(RuntimeError):
    """사진·영상 업로드가 안 돼서 이번엔 게시하지 않고 기다림."""


def publish(d):
    """사진·영상까지 올린다. 사진·영상 때문에 안 되면 기다리거나(기본) 글만 게시(TEXT_ONLY_FALLBACK)."""
    try:
        post_id = _post_main(d)
    except Exception as e:
        if not _media_problem(e):
            raise
        if not TEXT_ONLY_FALLBACK:
            raise MediaWait(str(e)) from e
        print(f"[poll] {d['id']} 사진·영상 없이 글만 게시 (이유: {str(e)[:200]})")
        post_id = threads_api.post(draft.final_text(d))
        d["media_dropped"] = str(e)[:300]
    _finish(d, post_id)


def _post_main(d):
    image_url = video_url = quote_id = link_url = None
    item = d.get("media")
    carousel = bool(item and len(item.get("album") or []) > 1)  # 상품 영상 + 사진 넘겨 보기
    if carousel:
        post_id = threads_api.post_carousel(draft.final_text(d), album_urls(d, item["album"]))
    elif item and item["kind"] == "video":
        video_url = hosting.upload_temp(media.fetch(item), f"{d['id']}.mp4")
    elif item and item["kind"] == "quote":
        quote_id, link_url = item.get("quote_id"), None if item.get("quote_id") else item["url"]
    elif draft.wants_photo(d) and len(d.get("album") or []) > 1:
        post_id = threads_api.post_carousel(draft.final_text(d), album_urls(d))
    elif draft.wants_photo(d):
        image_url = hosting.upload_temp(draft.photo_bytes(d), f"{d['id']}.png")
    if not carousel and not (draft.wants_photo(d) and len(d.get("album") or []) > 1):
        post_id = threads_api.post(draft.final_text(d), image_url=image_url, video_url=video_url,
                                   quote_post_id=quote_id, link_url=link_url)
    return post_id


def _finish(d, post_id):
    d["threads_id"] = post_id
    d["permalink"] = threads_api.permalink(post_id)

    comment = draft.first_comment(d)
    if comment:
        label = draft.first_comment_label(d)
        try:  # 본문은 이미 올라갔으니, 댓글이 실패해도 '게시 실패'로 두지 않음 (다시 게시하면 글이 두 번 올라감)
            d["reply_id"] = threads_api.post(comment, reply_to_id=post_id)
            d["reply_source"] = draft.link_source(d)
        except Exception as e:
            print(f"[poll] {d['id']} 첫 댓글({label}) 실패: {e}")
            d["error"] = f"본문은 올라갔지만 첫 댓글({label})은 실패했어요: {e}"
    elif draft.wants_insta(d):
        try:  # 쿠팡 댓글과 같은 이유로 실패해도 게시 완료로 둠
            d["reply_id"] = threads_api.post(draft.insta_comment(d), reply_to_id=post_id)
        except Exception as e:
            print(f"[poll] {d['id']} 인스타 댓글 실패: {e}")
            d["error"] = f"본문은 올라갔지만 인스타 댓글은 실패했어요: {e}"
    d["status"] = "published"
    d["published_at"] = datetime.now(draft.KST).isoformat()
    if d.get("media_dropped"):
        note = "사진·영상 업로드가 안 돼서 글만 올렸어요"
        d["error"] = f"{note}. {d['error']}" if d.get("error") else note


def album_urls(d, files=None):
    """여러 장 글의 사진·영상을 텔레그램에서 다시 받아 공개 주소로 올린다."""
    items = []
    for i, f in enumerate(files or d["album"]):
        data = telegram.download_file(f["file_id"])
        ext = "mp4" if f["type"] == "video" else "png"
        if f["type"] == "video":
            media._check_video(data)
        items.append((f["type"], hosting.upload_temp(data, f"{d['id']}-{i + 1}.{ext}")))
    return items


def try_publish(d):
    d.pop("error", None)
    draft.ensure_comment_link(d)  # 게시 직전 첫 댓글 링크 안전장치 (오매칭이면 쿠팡 폴백·차단)
    try:
        publish(d)
        print(f"[poll] {d['id']} 게시 완료: {d.get('permalink')}")
    except MediaWait as e:  # 실패로 두지 않고 다음 확인 때 다시 (상태 그대로)
        d["media_wait"] = d.get("media_wait", 0) + 1
        d["error"] = f"{draft.MEDIA_WAIT_NOTE} ({d['media_wait']}번째, 20분 뒤 다시 시도)"
        print(f"[poll] {d['id']} 사진·영상 업로드 실패로 게시 보류: {str(e)[:200]}")
    except Exception as e:
        print(f"[poll] {d['id']} 게시 실패: {e}")
        d["status"] = "failed"
        d["error"] = str(e)
    draft.save(d)
    draft.refresh(d)


# ---------- 버튼 처리 ----------

def handle(callback):
    try:
        draft_id, kind, value = callback["data"].split("|")
    except ValueError:
        return "알 수 없는 버튼이에요"
    d = draft.load(draft_id)
    if not d:
        return "초안을 찾을 수 없어요"
    if d["status"] == "failed" and value not in ("now", "skip"):
        return "게시 실패한 초안은 🔁 다시 게시 또는 ⏭ 건너뛰기만 돼요"
    if d["status"] not in ("pending", "approved", "failed"):
        return f"이미 처리된 초안이에요 ({draft.STATUS_LABEL[d['status']]})"

    if kind == "f":
        if value in ("both", "photo") and not d.get("has_photo"):
            return "사진이 없어요. 🖼 다른 사진을 먼저 눌러 주세요"
        if value in ("both", "coupang") and not d.get("products") and not draft.toss_links(d):
            return "링크 후보가 없어요"
        d["format"] = value
        msg = f"{draft.format_label(d)} 선택"
    elif kind == "p":
        d["product"] = int(value)
        msg = f"상품 {int(value) + 1} 선택"
    elif value == "ok":
        d["status"] = "approved"
        msg = "승인! 예약 시간에 올릴게요"
    elif value == "undo":
        d["status"] = "pending"
        msg = "승인 취소"
    elif value == "flip":
        msg = draft.flip_link_source(d)
    elif value == "skip":
        d["status"] = "skipped"
        msg = "이번 회차는 건너뛸게요"
    elif value == "now":
        try_publish(d)
        return "게시 완료!" if d["status"] == "published" else "게시 실패, 메시지를 확인해 주세요"
    elif value == "rewrite":
        draft.rewrite(d)
        draft.send(d)
        return "새 이슈로 새로 썼어요"
    elif value == "retext":
        draft.retext(d)
        draft.send(d)
        return "같은 이슈로 글만 새로 썼어요"
    elif value == "pvideo":
        try:
            draft.make_product_video(d)
        except Exception as e:
            print(f"[poll] 상품 영상 실패: {e}")
            return f"상품 영상 실패: {str(e)[:150]}"
        draft.send(d)
        return "상품 영상을 만들었어요"
    elif value == "pvoff":
        draft.drop_product_video(d)
        draft.send(d)
        return "영상을 빼고 사진 글로 되돌렸어요"
    elif value == "nomedia":
        draft.detach(d)
        draft.send(d)
        return "영상을 빼고 사진 글로 다시 썼어요"
    elif value == "photo":
        draft.new_photo(d)
        draft.send(d)
        return "사진을 바꿨어요"
    else:
        return "알 수 없는 버튼이에요"

    draft.save(d)
    draft.refresh(d)
    return msg


def find_by_message(message_id):
    for d in draft.open_drafts():
        if (d.get("message") or {}).get("message_id") == message_id:
            return d
    return None


def handle_text(message):
    """초안 메시지에 답장으로 보낸 글 → 그 초안의 글을 바꾼다."""
    target = (message.get("reply_to_message") or {}).get("message_id")
    if target and replies.set_text(target, message.get("text", "")):  # 댓글 답글 초안을 고친 것
        return
    if not target:
        item = media.parse_link(message.get("text", ""))
        if item:
            add_media(item)
        elif media.load_pending():  # 제품명 없이 먼저 보낸 영상이 있으면 이 글을 제품명으로
            item = media.pop_pending()
            memo, edit = edit_memo(message.get("text", ""))
            item["memo"] = memo
            item["edit"] = item.get("edit") or edit
            print("[poll] 기다리던 영상에 제품명 받음")
            add_media(item)
        return  # 링크 없이 그냥 보낸 대화는 무시
    d = find_by_message(target)
    if not d:
        telegram.send_text("✏️ 이 메시지는 지금 고칠 수 있는 초안이 아니에요. 가장 최근 초안 메시지에 답장해 주세요.")
        return
    try:
        draft.set_text(d, message.get("text", ""))
    except ValueError as e:
        telegram.send_text(f"✏️ 글을 못 바꿨어요: {e}")
        return
    draft.send(d)
    print(f"[poll] {d['id']} 글을 직접 고친 글로 바꿈")


def handle_snapshot(message):
    """그냥 보낸 사진 → 벤치마킹할 인기글 스냅샷으로 읽어 저장한다."""
    if message.get("photo"):
        file_id = max(message["photo"], key=lambda p: p.get("file_size", 0))["file_id"]
    else:  # 사진을 '파일'로 보낸 경우
        file_id = message["document"]["file_id"]
    image = telegram.download_file(file_id)
    info = writer.read_snapshot(image, message.get("caption", ""))
    if not info["is_post"] or not info["text"].strip():
        telegram.send_text("📊 쓰레드 글 화면이 아닌 것 같아요. 글 본문과 조회수가 보이게 캡처해서 다시 보내 주세요.")
        return
    total = benchmarks.add(info)
    views = f"{info['views']:,}" if info["views"] >= 0 else "안 보임"
    rules = "\n".join(f"• {r}" for r in info["format_rules"])
    telegram.send_text(
        f"📊 벤치마킹 글 저장 ({total}개째)\n\n"
        f"👀 조회 {views} · ❤️ {info['likes']} · 💬 {info['replies']}\n"
        f"🎣 후킹: {info['hook_type']}\n"
        f"💡 잘된 이유: {info['why_it_works']}\n\n"
        f"다음 초안부터 이 형식을 참고할게요:\n{rules}"
    )
    print(f"[poll] 벤치마킹 글 저장: 조회 {views}")


MEMO_HELP = ("영상 속 제품명을 한 줄 같이 보내 주세요.\n"
             "예) 360도 돌아가는 자석 충전 케이블\n출처: 판매자 OO (허락받음)")


def add_media(item):
    """gil이 보낸 영상·링크로 예약 글과 따로 추가 초안을 만든다."""
    if not media.split_memo(item.get("memo", ""))[0]:  # 제품명은 다음 메시지로 받음
        media.save_pending(item)
        print("[poll] 제품명 없는 영상·링크 받음, 제품명 기다림")
        telegram.send_text(("📷 사진" if item["kind"] == "photo" else "🎬 영상") + " 받았어요! 이제 제품명·주제를 한 줄 보내 주세요.\n"
                           "예) 360도 돌아가는 자석 충전 케이블\n출처: 직접 촬영")
        return
    if item["kind"] == "quote":
        item["quote_id"] = media.resolve_quote_id(item["shortcode"])
    elif not item.get("file_id"):
        media.probe(item["url"])  # 영상이 맞는지 미리 확인 (게시 때 실패하지 않게)
    d = draft.create_extra(item)
    edit_failed = ""
    if item.get("edit") and item["kind"] in ("photo", "video"):
        try:
            hook = draft.apply_edit(d)
            print(f"[poll] {d['id']} 재편집 완료, 자막: {hook}")
        except Exception as e:
            print(f"[poll] {d['id']} 재편집 실패: {e}")
            edit_failed = f"\n✂️ 재편집은 실패해서 보낸 원본 그대로 올라가요: {str(e)[:120]}"
    draft.send(d)
    when = draft.publish_time(d)
    print(f"[poll] 추가 초안 {d['id']} 만듦 (게시 {when:%m/%d %H:%M})")
    icon = "📷" if item["kind"] == "photo" else "🎬"
    remind = ("\n🙏 남의 사진·영상이면 원작자 허락을 받고 '출처: @아이디'를 꼭 적어 주세요."
              if item.get("edit") and not media.split_memo(item.get("memo", ""))[1] else "")
    telegram.send_text(f"{icon} 접수! 예약 글과 따로 추가 초안을 만들었어요. 그대로 두면 {when:%m/%d %H:%M}에 올라가요.\n"
                       "바로 올리려면 🚀 지금 게시, 안 올리려면 ⏭ 건너뛰기를 눌러 주세요." + edit_failed + remind)


POST_WORD = "글"     # 사진 설명란이 이 말로 시작하면 게시용 사진
EDIT_WORD = "편집"   # 이 말로 시작하면 게시용 + 재편집 (세로 화면·색감·후킹 자막)


def _starts_with(text, word):
    """text가 word로 시작하면 나머지를, 아니면 None. ('글자'·'편집자' 같은 말은 아님)"""
    text = (text or "").strip()
    if not text.startswith(word):
        return None
    rest = text[len(word):]
    if rest and rest[0] not in " :\n":
        return None
    return rest.lstrip(" :\n")


def edit_memo(text):
    """'편집 제품명' → ("제품명", True), 그 밖에는 (text, False)."""
    rest = _starts_with(text, EDIT_WORD)
    return (rest, True) if rest is not None else (text, False)


def post_topic(message):
    """게시용 사진이면 주제를, 벤치마킹 캡처면 None을 돌려준다. '편집'도 게시용."""
    caption = message.get("caption")
    rest = _starts_with(caption, EDIT_WORD)
    return rest if rest is not None else _starts_with(caption, POST_WORD)


def wants_edit(messages):
    return any(_starts_with(m.get("caption"), EDIT_WORD) is not None for m in messages)


def is_photo(msg):
    return bool(msg.get("photo") or (msg.get("document") or {}).get("mime_type", "").startswith("image/"))


def is_video(msg):
    return bool(msg.get("video") or (msg.get("document") or {}).get("mime_type", "").startswith("video/"))


def media_file(msg):
    """메시지 속 사진·영상 하나 → {"type", "file_id"}."""
    if msg.get("photo"):
        return {"type": "photo", "file_id": max(msg["photo"], key=lambda p: p.get("file_size", 0))["file_id"]}
    if msg.get("video"):
        return {"type": "video", "file_id": msg["video"]["file_id"], "size": msg["video"].get("file_size", 0)}
    doc = msg["document"]
    kind = "video" if doc.get("mime_type", "").startswith("video/") else "photo"
    return {"type": kind, "file_id": doc["file_id"], "size": doc.get("file_size", 0)}


def handle_photo_post(messages, topic, edit=None):
    """설명란이 '글'로 시작하는 사진(여러 장 묶음이면 묶음 전체) → 그 사진들과 주제로 추가 초안."""
    files = [media_file(m) for m in messages]
    big = [f for f in files if f.get("size", 0) > media.TELEGRAM_MB << 20]
    if big:
        telegram.send_text(f"🎬 텔레그램으로는 {media.TELEGRAM_MB}MB까지만 받을 수 있어서 큰 영상 {len(big)}개는 빼고 만들게요.")
        files = [f for f in files if f not in big]
    if not files:
        return
    for f in files:
        f.pop("size", None)
    first_photo = next((f["file_id"] for f in files if f["type"] == "photo"), files[0]["file_id"])
    add_media({"kind": "photo", "file_id": first_photo, "files": files, "url": "", "memo": topic,
               "media_group_id": messages[0].get("media_group_id"),
               "edit": wants_edit(messages) if edit is None else edit})


def add_late_album_part(messages):
    """묶음 사진이 확인 시간을 걸쳐 나뉘어 도착했을 때, 이미 만든 초안에 붙인다. 붙였으면 True."""
    gid = messages[0].get("media_group_id")
    d = next((x for x in draft.open_drafts() if gid and x.get("media_group_id") == gid), None)
    if not d:
        return False
    draft.add_to_album(d, [{k: v for k, v in media_file(m).items() if k != "size"} for m in messages])
    try:
        draft.refresh(d)
        telegram.send_text(f"📷 같이 보낸 사진·영상을 초안에 더했어요: {d['image_note']}")
    except Exception as e:
        print(f"[poll] 묶음 더한 뒤 알림 실패: {e}")
    return True


def handle_video(message):
    """봇에 직접 보낸 영상 파일 → 줄 세우기."""
    video = message.get("video") or message["document"]
    if video.get("file_size", 0) > media.TELEGRAM_MB << 20:
        telegram.send_text(f"🎬 텔레그램으로는 {media.TELEGRAM_MB}MB까지만 받을 수 있어요. "
                           "구글 드라이브에 올리고 공유 링크를 메모와 함께 보내 주세요.")
        return
    memo, edit = edit_memo(message.get("caption", ""))
    add_media({"kind": "video", "file_id": video["file_id"], "url": "", "memo": memo, "edit": edit})


def process_buttons():
    offset = read_offset()
    updates = telegram.get_updates(offset)
    allowed = str(telegram._chat_id())
    # 텔레그램은 여러 장을 한 번에 보내면 한 장씩 따로 오고, 설명란은 한 장에만 붙는다 → 묶음별로 모음
    groups = {}
    for u in updates:
        m = u.get("message") or {}
        if m.get("media_group_id") and str(m.get("from", {}).get("id")) == allowed and (is_photo(m) or is_video(m)):
            groups.setdefault(m["media_group_id"], []).append(m)
    done_groups = set()
    for u in updates:
        offset = max(offset, u["update_id"] + 1)
        msg = u.get("message")
        if msg:
            gid = msg.get("media_group_id")
            members = groups.get(gid, [msg]) if gid else [msg]
            topic = next((post_topic(m) for m in members if post_topic(m) is not None), None)
            if gid in done_groups:
                pass  # 묶음은 첫 장에서 한꺼번에 처리함
            elif gid and gid in groups and (topic is not None or add_late_album_part(members)):
                done_groups.add(gid)
                if topic is not None:
                    try:
                        handle_photo_post(members, topic)
                    except Exception as e:
                        print(f"[poll] 사진 글 만들기 실패: {e}")
                        telegram.send_text(f"📷 사진 글 만들기 실패: {str(e)[:150]}")
            elif str(msg.get("from", {}).get("id")) == allowed and is_photo(msg) and post_topic(msg) is not None:
                try:
                    handle_photo_post([msg], post_topic(msg))
                except Exception as e:
                    print(f"[poll] 사진 글 만들기 실패: {e}")
                    telegram.send_text(f"📷 사진 글 만들기 실패: {str(e)[:150]}")
            elif str(msg.get("from", {}).get("id")) == allowed and (msg.get("photo") or
                    (msg.get("document") or {}).get("mime_type", "").startswith("image/")):
                try:
                    handle_snapshot(msg)
                except Exception as e:
                    print(f"[poll] 스냅샷 읽기 실패: {e}")
                    telegram.send_text(f"📊 스냅샷 읽기 실패: {str(e)[:150]}")
            elif str(msg.get("from", {}).get("id")) == allowed and (msg.get("video") or
                    (msg.get("document") or {}).get("mime_type", "").startswith("video/")):
                try:
                    handle_video(msg)
                except Exception as e:
                    print(f"[poll] 영상 받기 실패: {e}")
                    telegram.send_text(f"🎬 영상 받기 실패: {str(e)[:150]}")
            elif str(msg.get("from", {}).get("id")) == allowed and msg.get("text"):
                try:
                    handle_text(msg)
                except Exception as e:
                    print(f"[poll] 글 고치기·링크 받기 실패: {e}")
                    telegram.send_text(f"✏️ 처리 실패: {str(e)[:150]}")
            write_offset(offset)
            continue
        cb = u.get("callback_query")
        if not cb:
            continue
        if str(cb.get("from", {}).get("id")) != allowed:  # 다른 사람이 누른 버튼은 무시
            continue
        try:
            note = replies.handle_button(cb["data"]) if cb.get("data", "").startswith("c|") else handle(cb)
        except Exception as e:
            print(f"[poll] 버튼 처리 실패: {e}")
            note = f"처리 실패: {str(e)[:150]}"
        telegram.answer(cb["id"], note)
        write_offset(offset)  # 한 건 처리할 때마다 저장해서 중간에 멈춰도 중복 처리 안 되게
    write_offset(offset)


# ---------- 시간 확인 ----------

STALE_AFTER = timedelta(hours=6)  # 예정 시간보다 이만큼 넘게 늦으면 올리지 않음


def process_schedule():
    now = datetime.now(draft.KST)
    for d in draft.open_drafts():
        if draft.publish_time(d) > now:
            continue
        if now - draft.publish_time(d) > STALE_AFTER:  # 너무 늦은 초안은 뒤늦게 올리지 않음
            d["status"] = "skipped"
            draft.save(d)
            draft.refresh(d)
            print(f"[poll] {d['id']} 예정 시간이 너무 지나서 건너뜀")
            continue
        if d["status"] == "pending" and draft.needs_ok(d):  # 승인해야 올라가는 초안은 기다림
            continue
        # 승인했든, 승인 신호를 놓쳤든 시간이 되면 게시한다 (⏭ 건너뛰기를 누른 것만 안 올림)
        if d["status"] == "pending":
            print(f"[poll] {d['id']} 승인 신호 없이 시간이 돼서 자동 게시")
        try_publish(d)


def process_pc_images(before):
    """PC 제미나이 그림: 게시 전에 도착한 그림 넣기, 게시 후 남은 '그림 필요' 목록 쓰기. 실패해도 게시는 계속."""
    if not pc_images.ON:
        return
    try:
        if before:
            pc_images.apply_ready()
        else:
            pc_images.write_queue()
    except Exception as e:
        print(f"[poll] PC 그림 처리 실패: {e}")


REPLIES_ON = True  # 댓글 답글 기능 전체 (끄려면 False). 자동/승인 모드는 replies.AUTO_MODE


def process_replies():
    """새 댓글 답글 초안 보내기·승인된 답글 올리기. 실패해도 글 게시는 계속되게 따로 잡음."""
    if not REPLIES_ON:
        return
    try:
        replies.run()
    except Exception as e:
        print(f"[poll] 댓글 답글 처리 실패: {e}")


if __name__ == "__main__":
    try:
        if bot_changed():
            resend_open_drafts()
            write_offset(0)
        process_buttons()
        process_pc_images(before=True)
        process_schedule()
        process_pc_images(before=False)
        process_replies()
    except Exception as e:
        print(f"[poll] 실패: {e}")
        try:
            telegram.send_text(f"⚠️ 버튼 처리 중 오류: {e}")
        except Exception:
            pass
        sys.exit(1)
