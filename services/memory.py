"""하이브리드 장기 기억 관리 서비스 (SQLite FTS5 + 구조화 Fact + 충돌 갱신 + 선택적 원격 임베딩)."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import struct
from typing import Callable

import httpx

from config import (
    ENABLE_REMOTE_EMBEDDINGS,
    GEMINI_EMBED_MODEL,
    MAX_MEMORY_ITEMS,
    MEMORY_PROMPT_TOP_K,
)
from database.database import db

log = logging.getLogger(__name__)
_ORIGINAL_HTTPX_POST = httpx.post

# 기억 규칙: (우선순위, 키워드 목록)
# 우선순위: 1 = 사용자 명시 지시, 2 = 신상/핵심 사실, 3 = 취향/상태/일상
MEMORY_RULES = (
    (1, ("기억해", "기억할게", "기억해줄게", "기억해줘", "기억해둬", "기억할수", "이거 기억")),
    (2, (
        "내 이름", "제 이름", "내 직업", "제 직업", "내 나이", "제 나이", "내 생일", "제 생일",
        "내 취미", "제 취미", "내 성격", "내 꿈", "내 목표", "내 학교", "내 전공", "내 학과",
        "내가 사는", "내가 다니는", "내가 좋아하는", "내가 싫어하는", "내가 자주", "내가 가진",
        "내 친구", "내 가족", "내 동생", "내 형", "내 누나", "내 오빠", "내 남친", "내 여친",
        "우리 집", "혈액형", "mbti", "MBTI", "이사했", "이사갔", "이사 갔", "이사왔", "나는 ", "저는 ", "난 ",
    )),
    (3, (
        "좋아해", "좋아함", "싫어해", "싫어함", "못 먹어", "안 먹어", "키우고", "키워", "키움",
        "다니고", "다녀", "살고", "살아", "취미는", "특기는", "생일은", "나이는", "이름은",
        "내 생각엔", "내가 생각하기엔", "나 사실", "나 요즘", "나 오늘",
    )),
)

_PRIORITY_CATEGORY = {
    1: "explicit",
    2: "profile",
    3: "preference",
}

_PRIORITY_IMPORTANCE = {
    1: 4,
    2: 3,
    3: 2,
}

# 문장/절 시작 위치의 1인칭 주어 '전 ' ("10분 전 ", "그 전 " 오탐 방지)
_FIRST_PERSON_JEON = re.compile(r"(?:^|[,.!?]\s*)전\s+(?!(?:에|에는|부터|까지)\b)")

# 순수 부정/반박 (사실 저장이 아닌 반박 대화)
DENIAL_PATTERNS = (
    "아니야", "아니거든", "아닌데", "아닙니다", "거짓말이야", "그런 적 없어", "착각이야", "틀렸어",
)

# 일회성 상태/잡담이 generic '나는/난/전' 규칙으로 장기 기억을 오염시키지 않도록 필터
_EPHEMERAL_CHATTER_CUES = (
    "졸려", "피곤", "배고파", "배불러", "졸림", "잠온", "잘래", "자러", "먹었", "먹고", "씻고",
    "심심", "출근중", "퇴근중", "집가는", "일어났",
)
_DURABLE_FACT_HINTS = (
    "이름", "직업", "나이", "생일", "취미", "성격", "꿈", "목표", "학교", "전공", "학과",
    "사는", "살아", "살고", "이사", "다니", "혈액형", "mbti", "MBTI", "가족", "친구", "키우",
    "좋아", "싫어", "못 먹", "안 먹", "알레르기", "전공", "대학생", "직장인", "개발자",
)

# 단일 값으로 최신 사실이 과거 사실을 대체해야 하는 속성 키 (exclusive fact_key)
_EXCLUSIVE_FACT_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("name", ("내 이름은", "제 이름은", "내 이름 ", "제 이름 ", "이름은 ")),
    ("residence", ("사는 곳", "이사했", "이사 갔", "이사왔", "살고 있", "살아", "거주")),
    ("occupation", ("내 직업", "제 직업", "직업은", "직장은", "회사에", "대학생", "학생이야", "개발자야", "전공은")),
    ("age", ("내 나이", "제 나이", "나이는", "몇 살")),
    ("birthday", ("내 생일", "제 생일", "생일은")),
    ("mbti", ("mbti", "MBTI")),
    ("blood_type", ("혈액형",)),
)

_ADDITIVE_FACT_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("like", ("좋아해", "좋아함", "내가 좋아하는")),
    ("dislike", ("싫어해", "싫어함", "못 먹어", "안 먹어", "알레르기")),
    ("pet", ("키우고", "키워", "반려동물", "고양이", "강아지")),
    ("hobby", ("취미", "특기")),
    ("goal", ("내 꿈", "내 목표", "목표는")),
)

EXCLUSIVE_FACT_KEYS = {k for k, _ in _EXCLUSIVE_FACT_PATTERNS}


def _cleaned(text: str) -> str:
    return " ".join((text or "").split()).strip()


def _normalized(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _is_denial(text: str) -> bool:
    return any(kw in text for kw in DENIAL_PATTERNS)


def _is_question(text: str) -> bool:
    t = text.strip()
    return t.endswith("?") or t.endswith("까?") or t.endswith("니?") or t.endswith("냐?")


def infer_fact_key(text: str) -> tuple[str, bool]:
    """기억 문장에서 정규화된 속성 키(fact_key)와 기존 사실 대체(exclusive) 여부를 추론한다."""
    t = _cleaned(text)
    for key, cues in _EXCLUSIVE_FACT_PATTERNS:
        if any(cue in t for cue in cues):
            return key, True
    for key, cues in _ADDITIVE_FACT_PATTERNS:
        if any(cue in t for cue in cues):
            return key, False
    return "", False


def _is_ephemeral_only(text: str, priority: int) -> bool:
    if priority == 1:
        return False
    if any(hint in text for hint in _DURABLE_FACT_HINTS):
        return False
    return any(cue in text for cue in _EPHEMERAL_CHATTER_CUES)


def _pack_embedding(vec: list[float]) -> bytes | None:
    if not vec:
        return None
    try:
        return struct.pack(f"{len(vec)}e", *[max(-65000.0, min(65000.0, float(v))) for v in vec])
    except Exception:
        return None


def _unpack_embedding(blob: bytes | None) -> list[float] | None:
    if not blob or len(blob) % 2 != 0:
        return None
    count = len(blob) // 2
    try:
        return list(struct.unpack(f"{count}e", blob))
    except Exception:
        return None


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    return (dot / denom) if denom > 1e-12 else 0.0


def fetch_remote_embedding(text: str) -> list[float] | None:
    """512MB RAM 보호를 위해 로컬 ML 모델 대신 무료 Gemini Embedding API만 선택적으로 호출한다."""
    if not ENABLE_REMOTE_EMBEDDINGS:
        return None
    raw_keys = os.getenv("GEMINI_API_KEY", "")
    keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
    if not keys:
        return None
    cleaned = _cleaned(text)[:1000]
    if not cleaned:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_EMBED_MODEL}:embedContent?key={keys[0]}"
    payload = {"content": {"parts": [{"text": cleaned}]}}
    try:
        resp = httpx.post(url, json=payload, timeout=4.0)
        if not resp.is_success:
            return None
        data = resp.json()
        values = (data.get("embedding") or {}).get("values")
        if isinstance(values, list) and len(values) >= 16:
            return [float(v) for v in values]
    except Exception:
        return None
    return None


def get_memories(user_id: int, character_id: int) -> list[str]:
    return [row["memory"] for row in db.get_memories(user_id, character_id, MAX_MEMORY_ITEMS)]


def get_memories_detailed(
    user_id: int, character_id: int, limit: int | None = None, include_superseded: bool = False
) -> list[dict]:
    return [dict(row) for row in db.get_memories_detailed(user_id, character_id, limit, include_superseded=include_superseded)]


def delete_memory(user_id: int, character_id: int, memory_id: int) -> bool:
    return db.delete_memory(user_id, character_id, memory_id)


def clear_memories(user_id: int, character_id: int) -> int:
    return db.clear_memories(user_id, character_id)


def save_memory(
    user_id: int,
    character_id: int,
    text: str,
    category: str = "explicit",
    *,
    importance: int | None = None,
    fact_key: str = "",
    supersede: bool | None = None,
    compute_embedding: bool = False,
) -> bool:
    cleaned = _cleaned(text)[:500]
    if not cleaned:
        return False
    cleaned_key = _normalized(cleaned)
    for row in db.get_memories(user_id, character_id, MAX_MEMORY_ITEMS):
        if _normalized(row["memory"]) == cleaned_key:
            return False

    inferred_key, inferred_excl = infer_fact_key(cleaned)
    eff_key = fact_key or inferred_key
    eff_supersede = inferred_excl if supersede is None else supersede
    emb_blob = _pack_embedding(fetch_remote_embedding(cleaned)) if compute_embedding else None

    db.add_memory(
        user_id,
        character_id,
        cleaned,
        category=category,
        importance=importance,
        fact_key=eff_key,
        embedding=emb_blob,
        supersede_same_fact_key=eff_supersede,
    )
    return True


def remember_message(user_id: int, character_id: int, text: str) -> bool:
    """사용자 사실/취향/신상을 장기 기억에 저장한다.
    - 질문·단순 반박·일회성 잡담은 저장 보류
    - 정규화 후 동일 내용은 중복 저장 방지, 배타적 속성(거주지/직업 등)은 최신 사실로 대체
    """
    cleaned = _cleaned(text)
    if not cleaned or len(cleaned) > 300:
        return False
    if _is_question(cleaned):
        return False

    matched_priority = 0
    for priority, keywords in MEMORY_RULES:
        for kw in keywords:
            if kw in cleaned:
                matched_priority = priority
                break
        if matched_priority >= 1:
            break

    if matched_priority == 0 and _FIRST_PERSON_JEON.search(cleaned):
        matched_priority = 2

    if matched_priority == 0:
        return False

    if matched_priority > 1 and _is_denial(cleaned):
        return False

    if _is_ephemeral_only(cleaned, matched_priority):
        return False

    cleaned_key = _normalized(cleaned)
    for row in db.get_memories(user_id, character_id, MAX_MEMORY_ITEMS):
        if _normalized(row["memory"]) == cleaned_key:
            return False

    fact_key, is_exclusive = infer_fact_key(cleaned)
    db.add_memory(
        user_id,
        character_id,
        cleaned,
        category=_PRIORITY_CATEGORY.get(matched_priority, "general"),
        importance=_PRIORITY_IMPORTANCE.get(matched_priority, 2),
        fact_key=fact_key,
        supersede_same_fact_key=is_exclusive,
    )
    return True


def _korean_bigrams(text: str) -> set[str]:
    compact = re.sub(r"[^가-힣a-z0-9]", "", (text or "").lower())
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def _build_fts_query(query: str) -> str:
    tokens = [
        tok for tok in re.findall(r"[가-힣a-zA-Z0-9]{2,}", query or "")
        if tok.lower() not in {"내가", "나는", "우리", "무엇", "어디", "언제", "누구", "뭐야", "뭐였지", "알려줘"}
    ]
    if not tokens:
        return ""
    safe_terms = [f'"{t}"*' for t in dict.fromkeys(tokens[:8])]
    return " OR ".join(safe_terms)


def retrieve_relevant_memories(
    user_id: int,
    character_id: int,
    query: str,
    limit: int = MEMORY_PROMPT_TOP_K,
    *,
    use_remote_embedding: bool = False,
) -> list[dict]:
    """FTS5 + 한국어 바이그램 + 중요도 + 최신성 + 선택적 임베딩 하이브리드 기억 검색."""
    all_rows = get_memories_detailed(user_id, character_id, limit=MAX_MEMORY_ITEMS, include_superseded=False)
    if not all_rows:
        return []
    if len(all_rows) <= limit:
        return all_rows

    fts_scores: dict[int, float] = {}
    fts_query = _build_fts_query(query)
    if fts_query:
        for row in db.search_memories_fts(user_id, character_id, fts_query, limit=30):
            # bm25는 음수(절댓값이 클수록 잘 맞음)
            bm25 = float(row["bm25_score"]) if row["bm25_score"] is not None else 0.0
            fts_scores[int(row["id"])] = min(1.0, max(0.05, abs(bm25) / 10.0))

    q_bigrams = _korean_bigrams(query)
    q_tokens = {t.lower() for t in re.findall(r"[가-힣a-zA-Z0-9]{2,}", query or "")}

    query_vec: list[float] | None = None
    if use_remote_embedding and any(r.get("embedding") for r in all_rows):
        query_vec = fetch_remote_embedding(query)

    total_n = len(all_rows)
    scored: list[tuple[float, dict]] = []
    for idx, row in enumerate(all_rows):
        mid = int(row["id"])
        mem_text = row.get("memory") or ""
        imp = int(row.get("importance") or 2)
        recency = 1.0 - (idx / max(1, total_n))  # all_rows is newest first

        # 토큰 + 바이그램 유사도
        m_bigrams = _korean_bigrams(mem_text)
        bigram_sim = (len(q_bigrams & m_bigrams) / max(1, len(q_bigrams))) if q_bigrams else 0.0
        mem_lower = mem_text.lower()
        tok_hits = sum(1 for t in q_tokens if t in mem_lower)
        tok_sim = (tok_hits / max(1, len(q_tokens))) if q_tokens else 0.0

        fts_bonus = fts_scores.get(mid, 0.0)
        emb_sim = 0.0
        if query_vec and row.get("embedding"):
            mem_vec = _unpack_embedding(row.get("embedding"))
            if mem_vec:
                emb_sim = max(0.0, _cosine_similarity(query_vec, mem_vec))

        score = (
            (imp * 0.28)
            + (recency * 0.35)
            + (bigram_sim * 1.15)
            + (tok_sim * 1.10)
            + (fts_bonus * 0.90)
            + (emb_sim * 1.40)
        )
        scored.append((score, row))

    scored.sort(key=lambda pair: pair[0], reverse=True)

    # 상위 명시/핵심 기억 최대 4개 보장 + 나머지 관련도 상위
    selected: list[dict] = []
    seen_ids: set[int] = set()
    pinned_cap = min(4, max(1, limit // 3))
    for row in all_rows:
        if int(row.get("importance") or 2) >= 4 or row.get("category") == "explicit":
            mid = int(row["id"])
            if mid not in seen_ids:
                selected.append(row)
                seen_ids.add(mid)
            if len(selected) >= pinned_cap:
                break

    for _score, row in scored:
        if len(selected) >= limit:
            break
        mid = int(row["id"])
        if mid not in seen_ids:
            selected.append(row)
            seen_ids.add(mid)

    try:
        db.record_memory_access([int(r["id"]) for r in selected])
    except Exception:
        pass
    return selected[:limit]


def extract_facts_with_llm(
    user_id: int,
    character_id: int,
    user_message: str,
    existing_memories: list[str],
    llm_fn: Callable[[list[dict], int, float], str],
    *,
    compute_embedding: bool = False,
) -> int:
    """대화에서 구조화된 원자적 사실을 백그라운드 추출하고 모순되는 기존 사실을 대체한다."""
    cleaned = _cleaned(user_message)
    if not cleaned or len(cleaned) < 6 or _is_question(cleaned):
        return 0

    existing_preview = "\n".join(f"- {m[:120]}" for m in existing_memories[:15]) or "없음"
    messages = [
        {
            "role": "system",
            "content": (
                "Extract ONLY durable, non-trivial user facts or stable preferences from the message in Korean. "
                "Skip greetings, jokes, questions, temporary moods/sleepiness, or unconfirmed claims. "
                "Return STRICT JSON array only (or [] if none): "
                '[{"fact":"짧은 한국어 사실","fact_key":"residence|occupation|age|birthday|name|mbti|like|dislike|pet|hobby|goal|other","category":"profile|preference|general","importance":3}]'
            ),
        },
        {
            "role": "user",
            "content": f"[기존 기억]\n{existing_preview}\n\n[유저 발화]\n{cleaned[:600]}",
        },
    ]
    try:
        raw = llm_fn(messages, 220, 0.0)
    except Exception:
        return 0

    text = (raw or "").strip()
    m = re.search(r"\[.*\]", text, flags=re.DOTALL)
    if not m:
        return 0
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return 0
    if not isinstance(items, list):
        return 0

    saved_count = 0
    for item in items[:3]:
        if not isinstance(item, dict):
            continue
        fact = _cleaned(str(item.get("fact") or ""))[:300]
        if not fact or len(fact) < 3:
            continue
        fkey = str(item.get("fact_key") or "").strip().lower()
        if fkey == "other":
            fkey = ""
        inferred_k, inferred_excl = infer_fact_key(fact)
        if not fkey:
            fkey = inferred_k
        is_excl = (fkey in EXCLUSIVE_FACT_KEYS) or inferred_excl
        cat = str(item.get("category") or "general").strip().lower()
        if cat not in ("explicit", "profile", "preference", "general"):
            cat = "general"
        try:
            imp = int(item.get("importance") or 3)
        except (TypeError, ValueError):
            imp = 3
        if save_memory(
            user_id,
            character_id,
            fact,
            category=cat,
            importance=max(2, min(5, imp)),
            fact_key=fkey,
            supersede=is_excl,
            compute_embedding=compute_embedding,
        ):
            saved_count += 1
    return saved_count
