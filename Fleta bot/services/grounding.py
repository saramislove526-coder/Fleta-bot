from __future__ import annotations

import json
import re
from typing import Callable

# ──────────────────────────────────────────────
# 답변 검증 담당 파일입니다.
# 1) 정규식으로 연도·날짜·수치를 뽑아 검색 자료 숫자와 빠르게 대조합니다.
# 2) 복합/심층 검색 시 선택적 의미 검증(Semantic Critic)으로 주체-수치 혼동·비수치 환각을 탐지합니다.
# ──────────────────────────────────────────────

_CLAIM_PATTERN = re.compile(
    r"\d{4}[-./]\d{1,2}[-./]\d{1,2}"
    r"|\d{1,2}월\s?\d{1,2}일"
    r"|\d{3,4}년"
    r"|\d[\d,]*(?:\.\d+)?\s?(?:%|퍼센트|억|만|천|조|명|개|원|달러|엔|유로|위안|파운드|위|살|세|배"
    r"|°C|℃|mAh|GB|TB|MB|Hz|km/h|m/s|km|kg|cm|mm|m|W)(?![A-Za-z])"
)
_TRIVIAL = re.compile(r"^[1-3]\s?(?:개|명|위|배|번)$")


def _numbers(text: str) -> list[str]:
    """글 속 숫자를 정규화해서 뽑습니다."""
    return [token.replace(",", "").lstrip("0") or "0" for token in re.findall(r"\d[\d,]*", text or "")]


def extract_claims(answer: str) -> list[str]:
    """답변에서 연도·날짜·수치 표현만 뽑아 중복 없이 돌려줍니다."""
    claims = []
    for match in _CLAIM_PATTERN.finditer(answer or ""):
        claim = match.group(0).strip()
        if _TRIVIAL.match(claim) or claim in claims:
            continue
        claims.append(claim)
    return claims


def find_unsupported_claims(answer: str, evidence: str) -> list[str]:
    """검색 자료(evidence)에 숫자가 등장하지 않는 주장만 골라 돌려줍니다."""
    evidence_numbers = set(_numbers(evidence))
    return [
        claim
        for claim in extract_claims(answer)
        if not all(number in evidence_numbers for number in _numbers(claim))
    ]


def semantic_audit_claims(
    answer: str,
    evidence: str,
    question: str,
    llm_fn: Callable[[list[dict], int, float], str] | None = None,
) -> list[str]:
    """숫자 집합 대조로 못 잡는 주체-수치 혼동·비수치 환각을 LLM 비평가로 점검한다."""
    if llm_fn is None or not answer or not evidence:
        return []
    messages = [
        {
            "role": "system",
            "content": (
                "You are a strict fact-check critic. Compare the draft answer against the supplied evidence. "
                "Flag ONLY concrete factual errors: mismatched numbers between entity A and B, wrong dates, "
                "invented names/specs/events not present in evidence. Ignore stylistic tone/opinions. "
                'Return STRICT JSON only: {"supported": true, "issues": []}'
            ),
        },
        {
            "role": "user",
            "content": (
                f"[질문]\n{question[:400]}\n\n"
                f"[근거 자료]\n{evidence[:4200]}\n\n"
                f"[답변 초안]\n{answer[:1400]}"
            ),
        },
    ]
    try:
        raw = llm_fn(messages, 180, 0.0)
    except Exception:
        return []
    text = (raw or "").strip()
    m = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return []
    if not isinstance(data, dict) or data.get("supported", True):
        return []
    issues = data.get("issues") or []
    return [str(x).strip()[:120] for x in issues if str(x).strip()][:5]
