"""자연어 지시 인식: 대화 중 알람/타이머 및 음성 채널(통방) 잠수 요청을 알아듣는다."""
import logging
import re
from datetime import datetime, timedelta, timezone

from services.ai_service import _request_generation

log = logging.getLogger(__name__)
_KST = timezone(timedelta(hours=9))

# 이 키워드가 있을 때만 분류기를 호출한다 (API 절약)
ALARM_CUES = (
    "알람", "알림", "타이머", "깨워", "리마인더", "리마인드", "상기",
    "알려줘", "알려 주", "뒤에 알려", "후에 알려", "시간 되면",
)
CANCEL_CUES = ("취소", "없애", "지워", "해제", "지워줘", "그만", "삭제")
LIST_CUES = ("목록", "몇 개", "뭐 있", "뭐가 있", "보여줘", "확인")

_VOICE_ROOM_RE = re.compile(r"(?:통방|통화방|음성\s*채널|보이스\s*방|보이스|음성방)")
_VOICE_STATUS_RE = re.compile(
    r"(?:어디\s*(?:있|야|계|니)|상태|몇\s*번|잠수\s*중\s*(?:이야|이니|인가|인지)|들어가\s*있(?:어|니|나))"
)
_VOICE_LEAVE_RE = re.compile(r"(?:나가|나와|퇴장|꺼져|나오|방\s*빼|접속\s*끊|연결\s*끊|끊어)")
_VOICE_STOP_AFK_RE = re.compile(r"잠수\s*(?:그만|끝|해제|취소|멈춰|중단)")
_VOICE_JOIN_RE = re.compile(
    r"(?:잠수\s*(?:타|해|하자|좀|있어|부탁)?|들어와|들어가|들어오|입장|"
    r"(?:^|\s)(?:와|가)(?:요|봐|줘|자)?(?=$|[\s!?.~])|와\s*줘|와줘|와\s*봐|오세요|자리\s*지켜|자리\s*좀|같이\s*있|대기\s*해|켜\s*놔)"
)
_VOICE_SELF_AFK_RE = re.compile(
    r"(?:잠수\s*(?:좀\s*)?(?:탈게|탈래|할게|할래|타고\s*올게|다녀올게)|"
    r"(?:^|\s)(?:나|내가|난|저는|제가)\s+(?:먼저\s+)?(?:통방|통화방|음성\s*채널|보이스\s*방|보이스|음성방)?.*?(?:나갈게|나갈래|갈게|갈래|잠수\s*(?:탈|할)))"
)
_VOICE_INFO_QUERY_RE = re.compile(
    r"(?:어떻게|방법|왜\b|뭐야|무슨\s*뜻|마이크|소리\s*안|안\s*들려|끊겨|렉\b|권한\s*설정|설정\s*법)"
)


def detect_voice_afk_intent(user_message: str) -> dict | None:
    """음성 채널(통방) 잠수/입장/퇴장/상태 확인 자연어 지시를 감지한다."""
    text = " ".join((user_message or "").split()).strip()
    if not text:
        return None
    if _VOICE_SELF_AFK_RE.search(text) or _VOICE_INFO_QUERY_RE.search(text):
        return None

    has_room = bool(_VOICE_ROOM_RE.search(text))
    if has_room and _VOICE_STATUS_RE.search(text):
        return {"action": "status"}
    if (has_room and (_VOICE_LEAVE_RE.search(text) or _VOICE_STOP_AFK_RE.search(text))) or (
        "잠수" in text and _VOICE_STOP_AFK_RE.search(text)
    ):
        return {"action": "leave"}
    if has_room and _VOICE_JOIN_RE.search(text):
        return {"action": "join"}
    return None


def has_alarm_cue(text: str) -> bool:
    return any(cue in text for cue in ALARM_CUES)


def has_cancel_cue(text: str) -> bool:
    return has_alarm_cue(text) and any(cue in text for cue in CANCEL_CUES)


def has_list_cue(text: str) -> bool:
    return has_alarm_cue(text) and any(cue in text for cue in LIST_CUES)


def format_delay(minutes: int) -> str:
    """분 단위를 '90분 → 1시간 30분' 형태로 변환."""
    if minutes < 60:
        return f"{minutes}분"
    hours, mins = divmod(minutes, 60)
    if mins == 0:
        return f"{hours}시간"
    return f"{hours}시간 {mins}분"


def detect_alarm_intent(user_message: str) -> dict | None:
    """
    알람/타이머/리마인더 지시를 인식한다 (동기 함수, to_thread로 실행).
    성공 시 {"type": "alarm", "delay_minutes": int, "note": str,
             "repeat": "none"|"daily"|"weekly"}, 아니면 None.
    """
    now_str = datetime.now(_KST).strftime("%Y-%m-%d %H:%M (KST)")
    system = (
        "You are an intent parser for a Korean Discord companion bot. "
        f"Current local time: {now_str}. "
        "If the user asks for an alarm, timer, or reminder (e.g. '10분 뒤에 알려줘', '5분 타이머', "
        "'오후 3시에 깨워줘', '저녁 먹고 나서 알림'), reply with EXACTLY one line:\n"
        "ALARM|<whole minutes from now>|<short reminder note in Korean>|<repeat>\n"
        "Convert absolute clock times into minutes-from-now using the current time. "
        "Round to whole minutes (minimum 1). The note is WHAT to remind about. "
        "<repeat> is one of: none, daily (매일/매일 아침 같은 반복), weekly (매주). "
        "If the message is NOT an alarm/timer/reminder request (searching, chatting, questions), reply EXACTLY: NONE"
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_message[:300]},
    ]
    try:
        raw = _request_generation(messages, max_tokens=60, temperature=0.0)
    except Exception:
        log.exception("Alarm intent detection failed")
        return None

    raw = (raw or "").strip()
    if not raw.upper().startswith("ALARM"):
        return None
    parts = raw.split("|")
    if len(parts) < 2:
        return None
    try:
        minutes = int(float(parts[1].strip()))
    except ValueError:
        return None
    minutes = max(1, min(minutes, 60 * 24 * 7))  # 1분 ~ 최대 1주일
    note = (parts[2].strip() if len(parts) > 2 else "") or "알람"
    repeat_raw = (parts[3].strip().lower() if len(parts) > 3 else "none")
    repeat = repeat_raw if repeat_raw in ("none", "daily", "weekly") else "none"
    return {
        "type": "alarm",
        "delay_minutes": minutes,
        "note": note[:100],
        "repeat": repeat,
    }
