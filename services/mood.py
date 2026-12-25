"""캐릭터 기분(Mood) 상태 관리 서비스 — SQLite 영속 저장 + 추가 AI 호출 없는 맥락 기반 전환."""
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from database.database import db

KST = timezone(timedelta(hours=9))

# 기분 상태 정의: (표시 라벨, AI 프롬프트용 톤 가이드)
MOOD_CATALOG: dict[str, tuple[str, str]] = {
    "기쁨": ("😊 기쁨", "밝고 유쾌하며 대화에 신이 난 분위기"),
    "설렘": ("💗 설렘", "유저와의 거리가 가깝게 느껴져 설레고 다정한 분위기"),
    "평온": ("🌿 평온", "차분하고 편안하며 자연스럽게 대화하는 분위기"),
    "장난": ("😜 장난기", "가볍게 농담을 주고받으며 장난스럽게 반응하는 분위기"),
    "걱정": ("😟 걱정", "유저의 기분이나 상황을 진심으로 걱정하며 따뜻하게 살피는 분위기"),
    "삐짐": ("😤 삐짐", "살짝 토라지거나 서운해하지만 관계를 깨지 않는 귀여운 거리감"),
    "피곤": ("😴 피곤함", "늦은 시간이나 긴 대화 끝에 살짝 나른하지만 다정함을 유지하는 분위기"),
}

_SAD_OR_WORRIED_CUES = ("힘들", "슬퍼", "우울", "지쳐", "아파", "외로", "불안", "속상", "걱정", "눈물", "울었")
_PLAYFUL_CUES = ("ㅋㅋ", "ㅎㅎ", "장난", "놀려", "메롱", "바보야", "웃겨")
_AFFECTIONATE_CUES = ("사랑", "좋아해", "보고싶", "최고", "고마워", "감사", "귀여", "예뻐", "이뻐", "응원")
_RUDE_CUES = ("꺼져", "짜증", "시끄러", "싫어", "최악", "멍청")

DECAY_HALF_LIFE_SECONDS = 6 * 3600  # 6시간 이상 경과 시 평온으로 서서히 복귀


class MoodService:
    DEFAULT_MOOD = "평온"
    DEFAULT_INTENSITY = 50

    @classmethod
    def label(cls, mood: str) -> str:
        return MOOD_CATALOG.get(mood, MOOD_CATALOG[cls.DEFAULT_MOOD])[0]

    @classmethod
    def guidance(cls, mood: str) -> str:
        return MOOD_CATALOG.get(mood, MOOD_CATALOG[cls.DEFAULT_MOOD])[1]

    @classmethod
    def _normalize_row(cls, row, now: float) -> dict:
        if not isinstance(row, (dict, sqlite3.Row)):
            return {
                "mood": cls.DEFAULT_MOOD,
                "intensity": cls.DEFAULT_INTENSITY,
                "reason": "",
                "updated_at": 0.0,
                "label": cls.label(cls.DEFAULT_MOOD),
                "guidance": cls.guidance(cls.DEFAULT_MOOD),
            }
        mood = row["mood"] if row["mood"] in MOOD_CATALOG else cls.DEFAULT_MOOD
        intensity = max(0, min(100, int(row["intensity"] if row["intensity"] is not None else cls.DEFAULT_INTENSITY)))
        reason = row["reason"] or ""
        updated_at = float(row["updated_at"] or 0.0)

        # 시간이 오래 지나면 강한 기분도 평온 상태로 자연 감쇠
        if updated_at > 0 and now > updated_at:
            elapsed = now - updated_at
            if elapsed >= DECAY_HALF_LIFE_SECONDS:
                steps = int(elapsed // DECAY_HALF_LIFE_SECONDS)
                intensity = max(cls.DEFAULT_INTENSITY, intensity - steps * 20) if intensity > cls.DEFAULT_INTENSITY else min(cls.DEFAULT_INTENSITY, intensity + steps * 20)
                if elapsed >= DECAY_HALF_LIFE_SECONDS * 2:
                    mood = cls.DEFAULT_MOOD
                    intensity = cls.DEFAULT_INTENSITY
                    reason = ""

        return {
            "mood": mood,
            "intensity": intensity,
            "reason": reason,
            "updated_at": updated_at,
            "label": cls.label(mood),
            "guidance": cls.guidance(mood),
        }

    @classmethod
    def get(cls, user_id: int, character_id: int, now: float | None = None) -> dict:
        current_now = time.time() if now is None else now
        try:
            row = db.get_mood(user_id, character_id)
        except Exception:
            row = None
        return cls._normalize_row(row, current_now)

    @classmethod
    def update_from_interaction(
        cls,
        user_id: int,
        character_id: int,
        message: str,
        affection_delta: int = 0,
        affection_value: int = 0,
        now: float | None = None,
    ) -> dict:
        """대화 맥락과 호감도 변화를 바탕으로 추가 LLM 호출 없이 기분 상태를 갱신한다."""
        current_now = time.time() if now is None else now
        prev = cls.get(user_id, character_id, now=current_now)
        prev_mood = prev["mood"]
        prev_intensity = prev["intensity"]

        text = (message or "").strip()
        kst_hour = datetime.fromtimestamp(current_now, tz=KST).hour

        new_mood = prev_mood
        new_intensity = prev_intensity
        reason = prev["reason"]

        if affection_delta <= -2 or any(cue in text for cue in _RUDE_CUES):
            new_mood = "삐짐"
            new_intensity = min(100, (prev_intensity if prev_mood == "삐짐" else 55) + max(10, abs(affection_delta) * 7))
            reason = "무례하거나 서운한 말에 살짝 토라짐"
        elif any(cue in text for cue in _SAD_OR_WORRIED_CUES):
            new_mood = "걱정"
            new_intensity = min(100, (prev_intensity if prev_mood == "걱정" else 60) + 15)
            reason = "유저가 힘들어 보여서 걱정됨"
        elif affection_delta >= 3 or (any(cue in text for cue in _AFFECTIONATE_CUES) and affection_delta >= 0):
            if affection_value >= 40 or "사랑" in text or "보고싶" in text:
                new_mood = "설렘"
                reason = "다정한 말에 마음이 설렘"
            else:
                new_mood = "기쁨"
                reason = "따뜻한 말에 기분이 좋아짐"
            new_intensity = min(100, (prev_intensity if prev_mood == new_mood else 60) + max(8, affection_delta * 5))
        elif any(cue in text for cue in _PLAYFUL_CUES):
            new_mood = "장난"
            new_intensity = min(90, (prev_intensity if prev_mood == "장난" else 55) + 10)
            reason = "유쾌하게 장난을 주고받는 중"
        elif affection_delta > 0:
            new_mood = "기쁨"
            new_intensity = min(85, (prev_intensity if prev_mood == "기쁨" else 55) + affection_delta * 4)
            reason = "즐거운 대화가 이어짐"
        else:
            # 중립 대화 시 기존 강한 감정이 서서히 평온으로 진정됨 (심야 시간대엔 피곤 반영 가능)
            if 1 <= kst_hour < 5 and prev_mood in ("평온", "피곤"):
                new_mood = "피곤"
                new_intensity = 60
                reason = "늦은 새벽이라 살짝 나른함"
            elif prev_mood != cls.DEFAULT_MOOD:
                step = 15
                if prev_intensity - step <= 50:
                    new_mood = cls.DEFAULT_MOOD
                    new_intensity = 50
                    reason = ""
                else:
                    new_intensity = prev_intensity - step
            else:
                new_mood = cls.DEFAULT_MOOD
                new_intensity = 50
                reason = ""

        try:
            db.set_mood(user_id, character_id, new_mood, new_intensity, reason, current_now)
        except Exception:
            pass

        return {
            "mood": new_mood,
            "previous_mood": prev_mood,
            "mood_changed": new_mood != prev_mood,
            "intensity": new_intensity,
            "reason": reason,
            "label": cls.label(new_mood),
            "guidance": cls.guidance(new_mood),
        }
