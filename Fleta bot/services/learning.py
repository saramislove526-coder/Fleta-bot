"""상호작용 트레이싱, 암묵적/명시적 피드백 처리, 경험 기반 선호 학습(Procedural Memory) 서비스."""
from __future__ import annotations

import json
import logging
import re

from database.database import db

log = logging.getLogger(__name__)

# 대화 속 암묵적 교정 / 불만 / 만족 패턴 감지
_IMPLICIT_PREFERENCE_RULES: tuple[tuple[str, str, str, float], ...] = (
    (r"(?:너무\s*길|길게\s*말하지\s*마|짧게\s*말해|짧게\s*답해|간단히|간결하게|요약해서)", "answer_length", "간결하고 짧은 답변 선호", 0.85),
    (r"(?:자세히\s*설명|길게\s*설명|꼼꼼하게|더\s*구체적으로|깊이\s*있게)", "answer_length", "구체적이고 상세한 설명 선호", 0.80),
    (r"(?:이모지\s*(?:쓰지\s*마|줄여|빼)|이모티콘\s*(?:빼|줄여))", "emoji_usage", "이모지 사용 최소화 선호", 0.90),
    (r"(?:반말(?:로|해)|말\s*놔|편하게\s*말해)", "speech_tone", "반말 대화 선호", 0.88),
    (r"(?:존댓말(?:로|해)|높임말|정중하게)", "speech_tone", "존댓말 대화 선호", 0.88),
    (r"(?:코드(?:로|만)|예시\s*코드|예제\s*같이)", "explanation_style", "코드/구체적 예시 포함 선호", 0.78),
)

_NEGATIVE_FEEDBACK_RE = re.compile(
    r"(?:틀렸어|그게\s*아니라|잘못\s*알았|헛소리|말이\s*안\s*돼|이상하게\s*답|다시\s*말해|제대로\s*답해)",
    re.IGNORECASE,
)
_POSITIVE_FEEDBACK_RE = re.compile(
    r"(?:완벽해|진짜\s*고마워|정확해|도움\s*많이\s*됐|센스\s*있|똑똑하네|굿|최고야)",
    re.IGNORECASE,
)


def log_interaction_trace(
    user_id: int,
    character_id: int,
    *,
    guild_id: int | None = None,
    channel_id: int | None = None,
    provider: str = "",
    model: str = "",
    path_mode: str = "fast",
    tools_used: list[str] | None = None,
    memory_ids: list[int] | None = None,
    latency_ms: int = 0,
    prompt_chars: int = 0,
    response_chars: int = 0,
    grounded: bool = False,
    error: str = "",
    user_message: str = "",
    assistant_response: str = "",
) -> int | None:
    try:
        return db.add_interaction_trace(
            user_id,
            character_id,
            guild_id=guild_id,
            channel_id=channel_id,
            provider=provider,
            model=model,
            path_mode=path_mode,
            tools_used=json.dumps(tools_used or [], ensure_ascii=False),
            memory_ids=json.dumps(memory_ids or [], ensure_ascii=False),
            latency_ms=latency_ms,
            prompt_chars=prompt_chars,
            response_chars=response_chars,
            grounded=1 if grounded else 0,
            error=error,
            user_message=user_message,
            assistant_response=assistant_response,
        )
    except Exception:
        log.debug("Failed to log interaction trace", exc_info=True)
        return None


def detect_and_learn_from_message(user_id: int, character_id: int, user_message: str) -> list[tuple[str, str]]:
    """사용자 메시지에서 스타일 선호 및 직전 응답에 대한 암묵적 피드백을 추출해 학습한다."""
    text = " ".join((user_message or "").split()).strip()
    if not text:
        return []

    learned: list[tuple[str, str]] = []
    for pattern, key, val, conf in _IMPLICIT_PREFERENCE_RULES:
        if re.search(pattern, text, flags=re.IGNORECASE):
            try:
                db.upsert_user_preference(user_id, character_id, key, val, confidence=conf)
                learned.append((key, val))
            except Exception:
                pass

    # 직전 트레이스와 연결해 암묵적 피드백 기록
    rating = None
    reason = ""
    if _NEGATIVE_FEEDBACK_RE.search(text):
        rating = -1
        reason = "대화 내 암묵적 정정/불만"
    elif _POSITIVE_FEEDBACK_RE.search(text):
        rating = 1
        reason = "대화 내 긍정 반응"

    if rating is not None:
        try:
            recent = db.get_recent_traces(user_id, character_id, limit=1)
            trace_id = recent[0]["id"] if recent else None
            db.add_feedback_event(
                trace_id,
                user_id,
                character_id,
                rating=rating,
                reason=reason,
                correction_text=text if rating < 0 else "",
            )
        except Exception:
            pass

    return learned


def record_explicit_feedback(
    trace_id: int | None,
    user_id: int,
    character_id: int,
    rating: int,
    reason: str = "",
    correction_text: str = "",
) -> int | None:
    try:
        return db.add_feedback_event(
            trace_id,
            user_id,
            character_id,
            rating=rating,
            reason=reason,
            correction_text=correction_text,
        )
    except Exception:
        log.debug("Failed to record explicit feedback", exc_info=True)
        return None


def scrub_pii_for_export(text: str) -> str:
    """파인튜닝(SFT/DPO) 내보내기 전 이메일·전화번호·Discord 멘션 ID 등을 마스킹한다."""
    cleaned = re.sub(r"<@!?\d+>", "<USER>", text or "")
    cleaned = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<EMAIL>", cleaned)
    cleaned = re.sub(r"\b01[016789]-?\d{3,4}-?\d{4}\b", "<PHONE>", cleaned)
    return cleaned
