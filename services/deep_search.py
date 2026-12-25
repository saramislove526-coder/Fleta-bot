from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import re
from typing import Callable
from urllib.parse import urlparse

from services.web_search import (
    fetch_webpage_contexts,
    prepare_search_query,
    search_web_details,
)

# ──────────────────────────────────────────────
# 복잡한 질문(비교, 다중 조건, 원인·분석, 교차 검증)을 위한
# [계획 → 다중 검색 → 결과 검토 → 심층 열람/보완 검색] 엔진입니다.
# AI 키가 있을 때는 LLM 검토까지 함께 쓰고, AI 키가 없어도 규칙 기반으로 동일 흐름을 수행합니다.
# ──────────────────────────────────────────────

LLMCallback = Callable[[list[dict], int, float], str]

_COMPLEX_TERMS = (
    "비교", "차이", "대결", "어느 쪽", "어느게", "뭐가 더", "장단점", "장점과 단점",
    "검토", "교차 검증", "교차검증", "교차 확인", "교차확인", "팩트체크", "심층",
    "자세히", "상세히", "꼼꼼히", "총정리", "분석", "전망", "원인", "배경", "이유",
)
_VS_PATTERN = re.compile(r"(?:^|\s)vs\.?(?:\s|$)", re.IGNORECASE)
_MULTI_ENTITY_SEP = re.compile(
    r"([가-힣a-z0-9][가-힣a-z0-9\s.\-]{1,28}?)"
    r"(?:\s+(?:vs\.?|대)\s+|(?<!결)(?<!효)(?<!성)(?<!학)(?<!통)(?<!초)(?:이랑|랑|하고|과|와)\s+)"
    r"(.+)",
    re.IGNORECASE,
)
_SHARED_ATTR_HINTS = (
    "가격", "스펙", "성능", "사양", "가성비", "날씨", "기온", "온도", "비", "환율", "시세", "주가",
    "성적", "기록", "실적", "순위", "출시일", "개봉일", "발매일", "장단점", "업적", "정책", "전망",
    "특징", "최근", "소식", "뉴스", "평가", "후기", "점유율", "역사", "인구", "내일", "오늘",
)
_NON_SPLIT_LEFT_WORDS = {"사랑", "파랑", "노랑", "초록", "결과", "효과", "성과", "학과", "통과", "초과", "최대", "최소"}
_FILLER_STOPWORDS = {
    "누구", "무엇", "뭐야", "어디", "언제", "어떻게", "왜", "얼마", "알려줘", "설명해줘",
    "찾아봐", "찾아줘", "검색해줘", "조사해줘", "비교해줘", "정리해줘", "검토해줘", "분석해줘",
    "자세히", "상세히", "꼼꼼히", "최근", "오늘", "내일", "대한", "대해", "관련",
}
_NO_DEEP_READ_HOSTS = (
    "news.google.com",
    "open-meteo.com",
    "open.er-api.com",
    "youtube.com",
    "youtu.be",
)


@dataclass(frozen=True)
class SearchPlan:
    sub_queries: list[str]
    aspects: list[str]
    needs_comparison: bool
    used_ai: bool


@dataclass(frozen=True)
class SearchReview:
    sufficient: bool
    coverage_score: float
    covered_aspects: list[str]
    missing_aspects: list[str]
    follow_up_queries: list[str]
    urls_to_read: list[str]
    contradictions: list[str]
    notes: str


@dataclass(frozen=True)
class DeepSearchResult:
    context: str
    sources: list[tuple[str, str]]
    engines: list[str]
    items: list[dict[str, str]]
    queries_run: list[str]
    review_summary: str
    pages_read: list[tuple[str, str]]
    passes: int


def _strip_complex_wrappers(query: str) -> str:
    cleaned = prepare_search_query(query) or (query or "").strip()
    cleaned = re.sub(
        r"(?:\s*(?:에\s*대해(?:서)?|관련\s*(?:해서)?|중(?:에|에서)?\s*(?:뭐가|어느\s*(?:게|쪽이))\s*(?:더\s*)?(?:좋|나|괜찮|유리)(?:아|을까|나요|은지)?))?"
        r"\s*(?:자세히|상세히|꼼꼼히|깊게|교차\s*검증|교차\s*확인|검토(?:하고|해서)?|정리(?:하고|해서)?|비교(?:하고|해서)?|분석(?:하고|해서)?)*"
        r"\s*(?:웹에서|인터넷에서)?\s*(?:검색(?:해서|해\s*)?|찾아(?:서|봐)?|조사(?:해서|해)?|총정리)?"
        r"\s*(?:알려줘|보여줘|정리해줘|비교해줘|분석해줘|검토해줘|설명해줘|찾아봐|찾아줘|줘)[?？!.\s]*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = re.sub(r"\s+(?:비교|차이|분석|검토|총정리|정리)$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"[?？!]+$", "", cleaned).strip()
    return cleaned or (prepare_search_query(query) or "")


def is_complex_search_query(query: str) -> bool:
    """단순 1회 검색이 아니라 분해·검토·보완이 필요한 복잡한 검색 질문인지 판정합니다."""
    cleaned = prepare_search_query(query)
    if not cleaned:
        return False
    lowered = cleaned.casefold()
    if any(term in lowered for term in _COMPLEX_TERMS) or _VS_PATTERN.search(cleaned):
        return True

    # 비교 조사("A랑 B", "A vs B", "A, B") + 주제어가 함께 있는 다중 대상 질문
    conj = re.search(r"([가-힣a-z0-9]{2,})(?:랑|이랑|하고)\s+[가-힣a-z0-9]{2,}", cleaned)
    if conj and conj.group(1) not in _NON_SPLIT_LEFT_WORDS:
        return True
    if "," in cleaned and len(cleaned) >= 16:
        return True

    # 복수의 의문점/절이 섞인 긴 분석 질문
    q_markers = len(re.findall(r"(?:누구|언제|어디|얼마|왜|어떻게|몇\s*[가-힣]+|원인|결과|차이|변화|이유)", cleaned))
    if len(cleaned) >= 32 and (q_markers >= 2 or re.search(r"[가-힣]{2,}고\s+", cleaned)):
        return True
    return False


def _extract_json_dict(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            return None
        text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _split_tail_attributes(right_side: str) -> tuple[str, str]:
    tokens = right_side.split()
    if len(tokens) <= 1:
        return right_side.strip(), ""
    attr_start = None
    for idx, tok in enumerate(tokens):
        if idx == 0:
            continue
        if any(hint in tok for hint in _SHARED_ATTR_HINTS):
            attr_start = idx
            break
    if attr_start is None:
        return right_side.strip(), ""
    entity_b = " ".join(tokens[:attr_start]).strip()
    entity_b = re.sub(r"(?:의|에|은|는)$", "", entity_b).strip()
    shared_tokens = [tok for tok in tokens[attr_start:] if tok not in ("차이", "비교")]
    shared = " ".join(shared_tokens).strip()
    return entity_b or right_side.strip(), shared


def _rule_based_plan(query: str) -> SearchPlan:
    core = _strip_complex_wrappers(query)
    if not core:
        core = prepare_search_query(query) or query.strip()

    sub_queries: list[str] = []
    aspects: list[str] = []
    needs_comparison = bool(_VS_PATTERN.search(core) or any(w in core for w in ("비교", "차이", "대결", "장단점")) or any(w in query for w in ("비교", "차이", "뭐가 더", "어느 쪽")))

    # 환율 질의는 _search_exchange_rate가 한 번에 다중 통화·금액을 모두 계산하므로 불필요하게 쪼개지 않음
    if "환율" in core:
        fx_tokens = re.findall(r"(?:달러|엔|유로|위안|파운드|USD|JPY|EUR|CNY|GBP)", core, re.IGNORECASE)
        return SearchPlan(
            sub_queries=[core],
            aspects=list(dict.fromkeys([t.strip() for t in fx_tokens if t.strip()] or [core])),
            needs_comparison=needs_comparison,
            used_ai=False,
        )

    # 1) A vs B / A랑 B 비교 분해 (단, "아이폰 17 출시일이랑 가격" 같은 다중 속성 나열은 2번 단계로 넘김)
    comp_match = _MULTI_ENTITY_SEP.match(core)
    if comp_match:
        left_raw = comp_match.group(1).strip()
        right_raw = comp_match.group(2).strip()
        left_tokens = left_raw.split()
        left_last = left_tokens[-1] if left_tokens else ""
        left_ends_with_attr = len(left_tokens) >= 2 and any(h in left_last for h in _SHARED_ATTR_HINTS)
        if left_last not in _NON_SPLIT_LEFT_WORDS and not left_ends_with_attr:
            entity_b, shared_tail = _split_tail_attributes(right_raw)
            if shared_tail and len(left_raw) >= 2 and len(entity_b) >= 2:
                sub_queries = [f"{left_raw} {shared_tail}", f"{entity_b} {shared_tail}"]
                aspects = [left_raw, entity_b, shared_tail]
                needs_comparison = True
            elif len(left_raw) >= 2 and len(right_raw) >= 2 and len(right_raw.split()) <= 4:
                clean_right = re.sub(r"\s+(?:차이|비교)$", "", right_raw).strip()
                sub_queries = [left_raw, clean_right]
                aspects = [left_raw, clean_right]
                needs_comparison = True

    # 2) 다중 항목 분해 (예: "아이폰 17 출시일, 예상 가격, 스펙", "아이폰 17 출시일이랑 가격")
    if not sub_queries and ("," in core or " 및 " in core or "이랑 " in core or "랑 " in core or "하고 " in core):
        parts = [
            p.strip()
            for p in re.split(r"\s*(?:,|및)\s*(?![^()]*\))|(?<!결)(?<!효)(?<!성)(?<!학)(?:이랑|랑|하고)\s+", core)
            if p.strip()
        ]
        if len(parts) >= 2:
            first_tokens = parts[0].split()
            if len(first_tokens) >= 2 and any(h in first_tokens[-1] for h in _SHARED_ATTR_HINTS):
                anchor = " ".join(first_tokens[:-1])
            else:
                anchor = first_tokens[0] if len(first_tokens) >= 2 else ""
            built: list[str] = []
            for p in parts[:3]:
                if anchor and anchor not in p and len(p.split()) <= 3:
                    built.append(f"{anchor} {p}")
                else:
                    built.append(p)
                aspects.append(p)
            sub_queries = built

    # 3) 단일 복합 질의 키워드 추출
    if not sub_queries:
        sub_queries = [core]
        tokens = [
            tok for tok in re.findall(r"[가-힣a-z0-9]{2,}", core)
            if tok.casefold() not in _FILLER_STOPWORDS
        ]
        aspects = list(dict.fromkeys(tokens[:4]))

    dedup_queries: list[str] = []
    seen_q: set[str] = set()
    for q in sub_queries:
        norm = " ".join(q.split()).strip()[:200]
        if norm and norm.casefold() not in seen_q:
            seen_q.add(norm.casefold())
            dedup_queries.append(norm)

    return SearchPlan(
        sub_queries=dedup_queries[:3],
        aspects=list(dict.fromkeys(aspects))[:5],
        needs_comparison=needs_comparison,
        used_ai=False,
    )


def plan_complex_search(query: str, llm_fn: LLMCallback | None = None) -> SearchPlan:
    """복잡한 질문을 하위 검색어와 확인 항목으로 분해합니다."""
    baseline = _rule_based_plan(query)
    cleaned = prepare_search_query(query) or query.strip()

    # 이미 규칙 분해로 깔끔히 나뉘었거나 LLM 콜백이 없으면 추가 AI 호출 없이 즉시 반환
    if llm_fn is None or (len(baseline.sub_queries) >= 2 and len(cleaned) < 40):
        return baseline

    messages = [
        {
            "role": "system",
            "content": (
                "You are a search query planner for Korean research. "
                "Decompose complex user questions into 2-3 crisp web search queries and list key aspects to verify. "
                'Return STRICT JSON only: {"sub_queries": ["..."], "aspects": ["..."], "needs_comparison": false}'
            ),
        },
        {"role": "user", "content": f"질문: {cleaned}"},
    ]
    try:
        raw = llm_fn(messages, 220, 0.0)
        parsed = _extract_json_dict(raw)
        if not parsed:
            return baseline
        raw_queries = [str(q).strip()[:160] for q in (parsed.get("sub_queries") or []) if str(q).strip()]
        raw_aspects = [str(a).strip()[:60] for a in (parsed.get("aspects") or []) if str(a).strip()]
        if not raw_queries:
            return baseline
        merged_queries = list(dict.fromkeys(raw_queries[:3]))
        merged_aspects = list(dict.fromkeys(raw_aspects or baseline.aspects))[:5]
        return SearchPlan(
            sub_queries=merged_queries,
            aspects=merged_aspects,
            needs_comparison=bool(parsed.get("needs_comparison", baseline.needs_comparison)),
            used_ai=True,
        )
    except Exception:
        return baseline


def _pick_readable_urls(
    items: list[dict[str, str]],
    limit: int = 2,
    aspects: list[str] | None = None,
) -> list[str]:
    eligible: list[dict[str, str]] = []
    for item in items:
        url = str(item.get("url") or "")
        if not url:
            continue
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        if any(skip in host for skip in _NO_DEEP_READ_HOSTS):
            continue
        if item.get("engine") in ("Open-Meteo", "ExchangeRate"):
            continue
        eligible.append(item)

    if not eligible:
        return []

    candidates: list[str] = []
    if aspects and len(aspects) >= 2:
        for aspect in aspects[:4]:
            toks = _aspect_tokens(aspect)
            if not toks:
                continue
            for item in eligible:
                u = str(item.get("url") or "")
                hay = f"{item.get('title', '')} {item.get('snippet', '')}".casefold()
                if u not in candidates and any(t in hay for t in toks):
                    candidates.append(u)
                    break
            if len(candidates) >= limit:
                return candidates[:limit]

    for item in eligible:
        u = str(item.get("url") or "")
        if u not in candidates:
            candidates.append(u)
        if len(candidates) >= limit:
            break
    return candidates[:limit]


def _aspect_tokens(aspect: str) -> list[str]:
    tokens = [
        tok.casefold()
        for tok in re.findall(r"[가-힣a-z0-9]{2,}", aspect or "")
        if tok.casefold() not in _FILLER_STOPWORDS
    ]
    return tokens or ([aspect.casefold().strip()] if (aspect or "").strip() else [])


def _extract_numeric_tokens(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:,\d+)*(?:\.\d+)?\s*(?:원|달러|엔|유로|%|년|GB|TB|W|mm|°C)", text or "", re.IGNORECASE))


def _rule_based_review(
    query: str,
    plan: SearchPlan,
    items: list[dict[str, str]],
) -> SearchReview:
    aspects = plan.aspects or _rule_based_plan(query).aspects
    covered: list[str] = []
    missing: list[str] = []

    for aspect in aspects:
        tokens = _aspect_tokens(aspect)
        matched = False
        for item in items:
            snippet = item.get("snippet") or ""
            haystack = f"{item.get('title', '')} {snippet}".casefold()
            if tokens and any(tok in haystack for tok in tokens) and len(snippet) >= 20:
                matched = True
                break
        if matched:
            covered.append(aspect)
        else:
            missing.append(aspect)

    total = max(1, len(aspects))
    coverage = len(covered) / total

    # 스니펫 부실 여부 점검 (헤드라인 한 줄짜리뿐인지)
    substantial_count = sum(1 for it in items if len(it.get("snippet") or "") >= 70)
    thin_evidence = len(items) < 2 or substantial_count == 0

    # 간단 수치 상충 감지 (비교 질문이 아닌 동일 대상에서 서로 다른 연도/금액 다수 등장)
    contradictions: list[str] = []
    if not plan.needs_comparison and len(items) >= 2:
        years = []
        for it in items:
            found_years = sorted(set(re.findall(r"\b(?:19|20)\d{2}년?\b", f"{it.get('title', '')} {it.get('snippet', '')}")))
            if found_years:
                years.append((it.get("title", "")[:25], found_years[0]))
        distinct_years = {y for _t, y in years}
        if len(distinct_years) >= 3:
            contradictions.append(f"출처마다 연도 표기가 다름 ({', '.join(sorted(distinct_years)[:3])})")

    follow_ups: list[str] = []
    if missing:
        anchor = covered[0] if covered and not plan.needs_comparison else ""
        for miss in missing[:2]:
            miss_tokens = miss.split()
            is_bare_attr = bool(miss_tokens) and all(any(h in tok for h in _SHARED_ATTR_HINTS) for tok in miss_tokens)
            if is_bare_attr and not anchor:
                continue
            candidate = f"{anchor} {miss}".strip() if anchor and anchor not in miss else miss
            if candidate not in plan.sub_queries and candidate not in follow_ups:
                follow_ups.append(candidate)

    urls_to_read = _pick_readable_urls(items, limit=2, aspects=aspects) if (thin_evidence or is_complex_search_query(query)) else []
    sufficient = (coverage >= 0.8) and (not missing) and (not thin_evidence)

    notes_parts = [f"확인 항목 {len(covered)}/{total}"]
    if missing:
        notes_parts.append(f"부족: {', '.join(missing[:3])}")
    if contradictions:
        notes_parts.append("; ".join(contradictions))

    return SearchReview(
        sufficient=sufficient,
        coverage_score=coverage,
        covered_aspects=covered,
        missing_aspects=missing,
        follow_up_queries=follow_ups,
        urls_to_read=urls_to_read,
        contradictions=contradictions,
        notes=" · ".join(notes_parts),
    )


def review_search_results(
    query: str,
    plan: SearchPlan,
    items: list[dict[str, str]],
    llm_fn: LLMCallback | None = None,
) -> SearchReview:
    """수집된 1차 검색 결과를 검토하여 누락 정보·모순·추가 검색어·심층 열람 대상을 판단합니다."""
    baseline = _rule_based_review(query, plan, items)
    if llm_fn is None or not items:
        return baseline

    evidence_preview = "\n".join(
        f"[{idx}] ({it.get('engine', 'Web')}) {it.get('title', '')} | URL: {it.get('url', '')}\n"
        f"내용: {it.get('snippet', '')[:260]}"
        for idx, it in enumerate(items[:6], 1)
    )
    messages = [
        {
            "role": "system",
            "content": (
                "You are a search verification reviewer. Audit whether the collected snippets are sufficient and consistent "
                "to answer ALL parts of the user's question. Identify missing points, potential contradictions across sources, "
                "up to 2 refined follow-up search queries if anything is missing, and 1-2 result numbers (1-based) worth reading full text. "
                'Return STRICT JSON only: {"sufficient": true, "missing": [], "contradictions": [], '
                '"followup_queries": [], "read_indices": [], "notes": "한국어 한 줄 검토 요약"}'
            ),
        },
        {
            "role": "user",
            "content": (
                f"[원래 질문] {prepare_search_query(query)}\n"
                f"[확인 필요 항목] {', '.join(plan.aspects)}\n\n"
                f"[1차 검색 결과]\n{evidence_preview[:3000]}"
            ),
        },
    ]
    try:
        raw = llm_fn(messages, 260, 0.0)
        parsed = _extract_json_dict(raw)
        if not parsed:
            return baseline
        ai_missing = [str(m).strip()[:60] for m in (parsed.get("missing") or []) if str(m).strip()]
        ai_followups = [str(q).strip()[:160] for q in (parsed.get("followup_queries") or []) if str(q).strip()]
        ai_contradictions = [str(c).strip()[:120] for c in (parsed.get("contradictions") or []) if str(c).strip()]
        read_indices = [
            int(i) for i in (parsed.get("read_indices") or [])
            if isinstance(i, (int, str)) and str(i).isdigit()
        ]
        selected_urls: list[str] = []
        for idx in read_indices[:2]:
            if 1 <= idx <= len(items):
                u = str(items[idx - 1].get("url") or "")
                host = (urlparse(u).hostname or "").lower().rstrip(".")
                if u and not any(skip in host for skip in _NO_DEEP_READ_HOSTS) and u not in selected_urls:
                    selected_urls.append(u)
        for u in baseline.urls_to_read:
            if len(selected_urls) >= 2:
                break
            if u not in selected_urls:
                selected_urls.append(u)

        combined_missing = list(dict.fromkeys(baseline.missing_aspects + ai_missing))[:5]
        combined_followups = list(dict.fromkeys(
            [q for q in (ai_followups + baseline.follow_up_queries) if q not in plan.sub_queries]
        ))[:2]
        combined_contradictions = list(dict.fromkeys(baseline.contradictions + ai_contradictions))[:3]
        ai_sufficient = bool(parsed.get("sufficient", True))
        final_sufficient = baseline.sufficient and ai_sufficient and not combined_missing
        ai_notes = str(parsed.get("notes") or "").strip()[:180]
        return SearchReview(
            sufficient=final_sufficient,
            coverage_score=baseline.coverage_score,
            covered_aspects=baseline.covered_aspects,
            missing_aspects=combined_missing,
            follow_up_queries=combined_followups,
            urls_to_read=selected_urls,
            contradictions=combined_contradictions,
            notes=ai_notes or baseline.notes,
        )
    except Exception:
        return baseline


def _select_balanced_items(
    items: list[dict[str, str]],
    aspects: list[str],
    limit: int = 6,
) -> list[dict[str, str]]:
    """비교/다중 항목 검색 시 한쪽 주제만 쏠리지 않도록 항목별로 균형 있게 상위 출처를 고릅니다."""
    if len(items) <= limit or len(aspects) < 2:
        return items[:limit]

    selected: list[dict[str, str]] = []
    used_urls: set[str] = set()

    # 각 항목별로 최고 매칭 출처 1~2개씩 라운드로빈 확보
    aspect_buckets: list[list[dict[str, str]]] = []
    for aspect in aspects[:4]:
        tokens = _aspect_tokens(aspect)
        bucket = [
            it for it in items
            if tokens and any(tok in f"{it.get('title', '')} {it.get('snippet', '')}".casefold() for tok in tokens)
        ]
        aspect_buckets.append(bucket)

    for round_idx in range(2):
        for bucket in aspect_buckets:
            for it in bucket:
                u = it.get("url", "")
                if u and u not in used_urls:
                    selected.append(it)
                    used_urls.add(u)
                    break
            if len(selected) >= limit:
                return selected

    for it in items:
        if len(selected) >= limit:
            break
        u = it.get("url", "")
        if u and u not in used_urls:
            selected.append(it)
            used_urls.add(u)
    return selected[:limit]


def _run_batch_searches(queries: list[str]) -> list[tuple[str, object]]:
    clean_queries = [q for q in queries if q and q.strip()]
    if not clean_queries:
        return []
    if len(clean_queries) == 1:
        return [(clean_queries[0], search_web_details(clean_queries[0]))]
    results: list[tuple[str, object]] = []
    with ThreadPoolExecutor(max_workers=min(3, len(clean_queries))) as pool:
        futures = [(q, pool.submit(search_web_details, q)) for q in clean_queries]
        for q, fut in futures:
            try:
                results.append((q, fut.result()))
            except Exception:
                results.append((q, None))
    return results


def deep_search(
    query: str,
    llm_fn: LLMCallback | None = None,
    max_sources: int = 6,
) -> DeepSearchResult | None:
    """계획 → 1차 검색 → 결과 검토 → 2차 보완/본문 심층 열람 → 균형 출처 조합을 수행합니다."""
    cleaned = prepare_search_query(query)
    if not cleaned:
        return None

    plan = plan_complex_search(cleaned, llm_fn=llm_fn)
    queries_run: list[str] = list(plan.sub_queries)

    all_items: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    engines: list[str] = []

    def _collect(bundle, src_query: str) -> None:
        if not bundle:
            return
        for eng in bundle.engines:
            if eng not in engines:
                engines.append(eng)
        for item in bundle.items:
            u = item.get("url", "")
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            enriched = dict(item)
            enriched["source_query"] = src_query
            all_items.append(enriched)

    # ── Pass 1: 계획된 하위 검색어 병렬 실행 ──
    for sq, bundle in _run_batch_searches(plan.sub_queries):
        _collect(bundle, sq)

    # 하위 검색어로 결과가 아예 없으면 원래 전체 질문으로 1회 복구 시도
    if not all_items and cleaned not in queries_run:
        queries_run.append(cleaned)
        _collect(search_web_details(cleaned), cleaned)

    if not all_items:
        return None

    # ── Review Pass 1: 결과 검토 ──
    review = review_search_results(cleaned, plan, all_items, llm_fn=llm_fn)
    passes = 1

    # ── Pass 2: 부족/모호한 부분 보완 검색 + 주요 링크 본문 심층 열람 ──
    pages_read_context = ""
    pages_read_sources: list[tuple[str, str]] = []

    followup_qs = [
        fq for fq in review.follow_up_queries
        if fq and fq.casefold() not in {q.casefold() for q in queries_run}
    ][:2]

    need_deep_read = bool(review.urls_to_read) and (not review.sufficient or is_complex_search_query(cleaned))
    if followup_qs or need_deep_read:
        passes = 2
        if followup_qs and need_deep_read:
            with ThreadPoolExecutor(max_workers=3) as pool:
                batch_fut = pool.submit(_run_batch_searches, followup_qs)
                read_fut = pool.submit(fetch_webpage_contexts, review.urls_to_read, 2)
                for fq, bundle in batch_fut.result():
                    queries_run.append(fq)
                    _collect(bundle, fq)
                try:
                    ctx_res, src_res = read_fut.result()
                    pages_read_context = ctx_res or ""
                    pages_read_sources = src_res or []
                except Exception:
                    pass
        elif followup_qs:
            for fq, bundle in _run_batch_searches(followup_qs):
                queries_run.append(fq)
                _collect(bundle, fq)
        elif need_deep_read:
            try:
                ctx_res, src_res = fetch_webpage_contexts(review.urls_to_read, 2)
                pages_read_context = ctx_res or ""
                pages_read_sources = src_res or []
            except Exception:
                pass

    # 최종 균형 선별 및 2차 검토 요약 업데이트
    selected = _select_balanced_items(all_items, plan.aspects, limit=max_sources)
    final_review = _rule_based_review(cleaned, plan, selected) if passes == 2 else review

    # 본문 열람으로 확보된 사실도 커버리지에 반영
    if pages_read_context:
        covered_after = list(final_review.covered_aspects)
        still_missing: list[str] = []
        lower_page = pages_read_context.casefold()
        for miss in final_review.missing_aspects:
            toks = _aspect_tokens(miss)
            if toks and any(t in lower_page for t in toks):
                if miss not in covered_after:
                    covered_after.append(miss)
            else:
                still_missing.append(miss)
        final_missing = still_missing
    else:
        final_missing = final_review.missing_aspects

    contradictions = review.contradictions or final_review.contradictions
    summary_parts = [f"{passes}단계 검색 검토", f"질의 {len(queries_run)}건", f"출처 {len(selected)}건"]
    if pages_read_sources:
        summary_parts.append(f"본문 심층 열람 {len(pages_read_sources)}건")
    if final_missing:
        summary_parts.append(f"부분 미확인: {', '.join(final_missing[:2])}")
    else:
        summary_parts.append("핵심 항목 확인됨")
    if contradictions:
        summary_parts.append(f"주의: {contradictions[0]}")
    review_summary = " · ".join(summary_parts)

    context_sections: list[str] = [
        f"[검색 검토 요약] {review_summary}\n"
        f"- 실행한 검색어: {', '.join(queries_run)}\n"
        + (f"- 검토 노트: {review.notes}\n" if review.notes else "")
        + (f"- 출처 간 주의점: {'; '.join(contradictions)}\n" if contradictions else "")
        + (f"- 부족/미확인 항목: {', '.join(final_missing)}" if final_missing else "")
    ]

    numbered_blocks = []
    for index, row in enumerate(selected, 1):
        date_tag = f" ({row['published_at']})" if row.get("published_at") else ""
        engine_tag = f" [{row['engine']}]" if row.get("engine") else ""
        numbered_blocks.append(
            f"[{index}] {row['title']}{date_tag}{engine_tag}\n출처: {row['url']}\n내용: {row['snippet']}"
        )
    context_sections.append("\n\n".join(numbered_blocks))

    if pages_read_context:
        context_sections.append(f"[심층 본문 열람 결과]\n{pages_read_context[:3200]}")

    full_context = "\n\n".join(part.strip() for part in context_sections if part.strip())
    sources = [(row["title"], row["url"]) for row in selected]
    seen_s_urls = {u for _t, u in sources}
    for title, url in pages_read_sources:
        if url not in seen_s_urls:
            sources.append((title, url))
            seen_s_urls.add(url)

    return DeepSearchResult(
        context=full_context,
        sources=sources,
        engines=engines,
        items=selected,
        queries_run=queries_run,
        review_summary=review_summary,
        pages_read=pages_read_sources,
        passes=passes,
    )
