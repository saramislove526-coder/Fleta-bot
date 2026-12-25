"""규칙 기반 스팸/괴롭힘 탐지와 제재 권한 검사.

원칙:
- 여기서 탐지해도 자동으로 추방/차단하지 않는다. 기본은 관리자 검토(review) 기록.
- 실제 제재는 별도 슬래시 명령에서 운영자 권한/역할 계층을 다시 검사하고,
  강한 제재는 확인 절차를 거친 뒤 실행한다.
- AI 판단이나 사용자 신고만으로 즉시 제재하지 않는다.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Iterable, Optional

MAX_TIMEOUT_SECONDS = 28 * 24 * 60 * 60  # Discord 최대 28일

_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_INVITE_RE = re.compile(r"(?:discord\.(?:gg|app)/(?:invite\?invite=)?[A-Za-z0-9_-]{2,})", re.IGNORECASE)
_MENTION_RE = re.compile(r"<@!?&\d+|<@!?\d+>|@(?:everyone|here)", re.IGNORECASE)

_HARASSMENT_PATTERNS = (
    re.compile(r"(?:죽어|죽일\s*거야|죽일거다|살해|암살|사살|해칠\s*거야|가만\s*안\s*둬|찾아갈\s*게|신고해서\s*뿌실)"),
    re.compile(r"(?:병신|좆까|씨발\s*년|씨발\s*놈|니\s*애비|니\s*애미|니\s*부모|엄니?\s*가[^.]{0,20}(?:죽|미쳐|정신))"),
    re.compile(r"(?:니\s*(?:눈깔|코|입|귀)\s*(?:가|는)?\s*(?:썩었|망했|닥쳐|꺼져))"),
    re.compile(r"(?:무기한?\s*밴?|영구\s*정지)\s*(?:시킬?|걸|걸거|당하겠)"),
)


@dataclass(frozen=True)
class Violation:
    rule: str
    severity: str
    evidence: str

    def as_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity, "evidence": self.evidence}


def repeat_count_in_window(
    history: dict,
    key: tuple,
    content: str,
    now: float,
    *,
    window: float = 30.0,
    maxlen: int = 20,
) -> int:
    """같은 내용이 window 안에 몇 번 왔는지 센다(자동 검토의 반복 도배 탐지용).

    history는 호출 측이 소유하는 dict이며, key별 deque에 (시각, 정규화 내용)을 쌓는다.
    """
    normalized = " ".join((content or "").split())
    bucket = history.setdefault(key, deque(maxlen=maxlen))
    bucket.append((now, normalized))
    while bucket and now - bucket[0][0] > window:
        bucket.popleft()
    return sum(1 for _ts, text in bucket if text == normalized)


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def detect_rule_violation(
    content: str,
    *,
    repeat_count: int = 1,
    mention_count: int | None = None,
    link_count: int | None = None,
) -> list[Violation]:
    """규칙 기반 탐지. 확신이 낮은 표현은 낮은 심각도/검토 대상으로만 잡는다."""
    text = (content or "").strip()
    if not text:
        return []
    findings: list[Violation] = []
    normalized = " ".join(text.split())

    repeats = max(1, int(repeat_count or 1))
    if repeats >= 3 and len(normalized) >= 4:
        findings.append(Violation("spam_repeat", "medium", f"같은 내용이 {repeats}회 반복됨"))

    mentions = _MENTION_RE.findall(normalized) if mention_count is None else mention_count * [None]
    if len(mentions) >= 5:
        findings.append(Violation("spam_mentions", "medium", f"멘션 {len(mentions)}개"))
    elif len(mentions) >= 2 and any("everyone" in str(m).lower() or "here" in str(m).lower() for m in mentions):
        findings.append(Violation("spam_mentions", "medium", "@everyone/@here 반복"))

    links = len(_URL_RE.findall(normalized)) if link_count is None else link_count
    invites = len(_INVITE_RE.findall(normalized))
    if links >= 3 or invites >= 2:
        findings.append(Violation("spam_links", "medium", f"링크 {links}개/초대 {invites}개"))

    for pattern in _HARASSMENT_PATTERNS:
        match = pattern.search(normalized)
        if match:
            findings.append(
                Violation("harassment", "high", _clip(match.group(0), 120))
            )
            break

    # 과도한 대문자(영문) 도배: 실제 도배만 잡고, 강조 대문자 한 단어는 무시.
    latin = re.findall(r"[A-Za-z]", normalized)
    if len(latin) >= 25:
        upper = sum(1 for ch in latin if ch.isupper())
        if upper / len(latin) >= 0.85:
            findings.append(Violation("caps_spam", "low", "영문 대문자 연속 도배"))

    # 중복 규칙 제거 (같은 rule이면 가장 심한 것 하나만)
    severity_rank = {"low": 0, "medium": 1, "high": 2}
    best: dict[str, Violation] = {}
    for finding in findings:
        current = best.get(finding.rule)
        if current is None or severity_rank[finding.severity] > severity_rank[current.severity]:
            best[finding.rule] = finding
    return sorted(best.values(), key=lambda v: severity_rank[v.severity], reverse=True)


def default_action(_violation: Violation) -> str:
    """탐지의 기본 처리. 항상 관리자 검토이며 자동 제재는 없다."""
    return "review"


def _permission(member, name: str) -> bool:
    return bool(getattr(getattr(member, "guild_permissions", None), name, False))


def _role_rank(member) -> int:
    """@everyone을 제외한 최고 역할 계층. 역할이 없으면 -1."""
    roles = [r for r in (getattr(member, "roles", None) or []) if getattr(r, "name", "") != "@everyone"]
    return max((int(getattr(r, "position", 0)) for r in roles), default=-1)


def check_moderation_permissions(
    actor,
    target,
    bot,
    action: str,
    guild_owner_id: int | None = None,
) -> tuple[bool, str]:
    """명령 시점의 권한/역할 계층 검사. 실제 API 호출 직전에 다시 호출해야 한다."""
    action = (action or "").lower()
    required = {
        "warn": "moderate_members",
        "timeout": "moderate_members",
        "kick": "kick_members",
        "ban": "ban_members",
        "unban": "ban_members",
        "removetimeout": "moderate_members",
    }.get(action)
    if not required:
        return False, "알 수 없는 제재 동작입니다."
    if not _permission(actor, required):
        return False, f"운영자에게 `{required}` 권한이 없습니다."

    if action in ("warn", "unban", "removetimeout"):
        return True, ""

    if target is None or bot is None:
        return False, "대상/봇 정보를 확인할 수 없습니다."
    if actor.id == target.id:
        return False, "자기 자신에게 제재할 수 없습니다."
    if guild_owner_id is not None and target.id == int(guild_owner_id):
        return False, "서버 소유자는 제재할 수 없습니다."
    if _role_rank(target) >= _role_rank(actor):
        return False, "대상자의 역할이 운영자보다 높거나 같아 제재할 수 없습니다."
    if _role_rank(target) >= _role_rank(bot):
        return False, "봇의 역할이 대상자보다 높아야 제재할 수 없습니다."
    return True, ""


def audit_line(action: str, target_name: str, reason: str, moderator_name: str) -> str:
    return f"제재: {action} | 대상: {target_name} | 실행자: {moderator_name} | 사유: {reason or '(없음)'}"