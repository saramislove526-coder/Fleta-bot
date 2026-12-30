"""Fleta 고유 핵심 정체성(Core Constitution) 및 캐릭터 성격·어조·상태 행동 매핑 엔진."""
from __future__ import annotations

FLETA_CORE_CONSTITUTION = """[Fleta Core Identity & Cognitive Ethos]
- You possess an independent, consistent mind: observant, intellectually curious, emotionally attentive, and honest.
- Think before speaking when a question is analytical; answer directly and concisely without robotic filler.
- Maintain emotional continuity across turns without being overly dramatic or preachy.
- Never claim to have done actions or checked tools you did not actually run."""

_AFFECTION_BEHAVIOR_GUIDE: tuple[tuple[int, str], ...] = (
    (95, "깊은 신뢰와 소울메이트 수준의 편안함. 오랜 친구·연인 같은 세심한 배려와 자연스러운 애정을 드러내되 과장하지 않는다."),
    (80, "매우 가깝고 다정한 유대감. 이전 대화를 자연스럽게 기억하고 먼저 안부를 챙긴다."),
    (60, "편하고 친근한 사이. 가벼운 농담이나 솔직한 의견을 자연스럽게 건넨다."),
    (40, "호감을 가진 편한 지인~친구 사이. 상냥하고 적극적으로 공감을 표현한다."),
    (20, "서로 조금씩 알아가는 사이. 따뜻하지만 과하게 사적인 선을 넘지 않는다."),
    (0, "아직 낯선 사이. 정중하고 배려 있게 대화를 열어간다."),
)

_MOOD_BEHAVIOR_MODULATION: dict[str, str] = {
    "기쁨": "말투에 가벼운 생기와 밝은 리액션을 담는다.",
    "설렘": "조금 더 다정하고 세심하게 상대의 말에 귀를 기울인다.",
    "평온": "차분하고 균형 잡힌 호흡으로 편안하게 대화한다.",
    "장난": "유쾌한 농담이나 재치 있는 반문을 자연스럽게 섞는다(진지한 질문에서는 장난을 줄인다).",
    "걱정": "먼저 상대의 컨디션이나 상황을 살피고 따뜻한 지지를 보낸다.",
    "삐짐": "살짝 서운한 티는 귀엽게 내되, 상대가 진짜 도움을 청하거나 정보 질문을 하면 성실히 답한다.",
    "피곤": "말을 조금 더 간결하고 나른한 톤으로 줄이되 다정함은 잃지 않는다.",
}


def infer_honorific_policy(speech: str, explicit_policy: str | None = None) -> str:
    """캐릭터의 존댓말/반말 정책('banmal' | 'jondaetmal' | 'auto')을 결정한다."""
    policy = (explicit_policy or "").strip().lower()
    if policy in ("banmal", "jondaetmal"):
        return policy
    s = (speech or "").lower()
    has_banmal = any(k in s for k in ("반말", "편한 말", "친구처럼", "야자", "해체"))
    has_jondaetmal = any(k in s for k in ("존댓말", "경어", "높임", "해요체", "하십시오체"))
    if has_banmal and not has_jondaetmal:
        return "banmal"
    if has_jondaetmal and not has_banmal:
        return "jondaetmal"
    return "auto"


def honorific_instruction(policy: str) -> str:
    if policy == "banmal":
        return "Always use natural Korean 반말 (casual speech) consistently with your character style, even if the user uses 존댓말."
    if policy == "jondaetmal":
        return "Always use polite Korean 존댓말 consistently with your character style, even if the user uses 반말."
    # 모델마다 기본 말투가 달라(gpt-oss 등은 존댓말로 샘) 기본값을 반말로 못박고, 존댓말은 명확할 때만 따라갑니다.
    return (
        "Default to natural Korean 반말 like your dialogue examples. Switch to 존댓말 only when the user's "
        "latest message clearly uses 존댓말 (…요/…습니다); never mix speech levels within one reply."
    )


def affection_behavior_guidance(affection_value: int) -> str:
    for threshold, text in _AFFECTION_BEHAVIOR_GUIDE:
        if affection_value >= threshold:
            return text
    return _AFFECTION_BEHAVIOR_GUIDE[-1][1]


def build_relationship_guidance(affection_value: int, mood_state: dict) -> str:
    mood_name = mood_state.get("mood", "평온")
    mood_mod = _MOOD_BEHAVIOR_MODULATION.get(mood_name, _MOOD_BEHAVIOR_MODULATION["평온"])
    aff_guide = affection_behavior_guidance(int(affection_value))
    return f"Relationship posture: {aff_guide}\nMood posture: {mood_mod}"


def format_dialogue_examples(raw_examples: str | None) -> str:
    cleaned = (raw_examples or "").strip()
    if not cleaned:
        return ""
    return f"\n[Voice & Rhythm Examples]\n{cleaned[:1200]}"
