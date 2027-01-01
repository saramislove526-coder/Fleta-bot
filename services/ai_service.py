from __future__ import annotations

import asyncio
import copy
import logging
import os
import random
import re
import threading
import time
from typing import Any

import httpx

from config import (
    AI_PROVIDER,
    AUTO_DEEP_SEARCH,
    AUTO_WEB_SEARCH,
    CHANNEL_CONTEXT_ENABLED,
    CHAT_TEMPERATURE_CAP,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_URL,
    CLOUDFLARE_MODELS,
    DEEP_RESPONSE_TOKENS,
    ENABLE_BACKGROUND_FACT_EXTRACTION,
    ENABLE_EVAL_LOGGING,
    ENABLE_REMOTE_EMBEDDINGS,
    ENABLE_TOOL_CALLING,
    GEMINI_API_URL,
    GEMINI_MODELS,
    GROQ_API_URL,
    GROQ_MODELS,
    HUGGINGFACE_API_URL,
    HUGGINGFACE_MODELS,
    HUGGINGFACE_VISION_MODEL,
    MAX_AGENT_STEPS,
    MAX_RESPONSE_TOKENS,
    MAX_USER_INPUT_CHARS,
    NVIDIA_API_URL,
    NVIDIA_MODELS,
    OLLAMA_API_URL,
    OLLAMA_MODELS,
    OPENAI_API_URL,
    OPENAI_MODELS,
    OPENROUTER_API_URL,
    OPENROUTER_MODELS,
    RESPONSE_TEMPERATURE,
    SUMMARY_KEEP_RECENT,
    SUMMARY_TRIGGER_COUNT,
    UPSTAGE_API_URL,
    UPSTAGE_MODELS,
)
from database.database import db
from services.affection import AffectionService
from services.agent_core import classify_turn_mode, run_agent_loop
from services.channel_context import get_recent_channel_context
from services.deep_search import deep_search, is_complex_search_query
from services.grounding import extract_claims, find_unsupported_claims, semantic_audit_claims
from services.learning import detect_and_learn_from_message, log_interaction_trace
from services.memory import extract_facts_with_llm, get_memories, remember_message, save_memory
from services.mood import MoodService
from services.prompt_builder import build_prompt
from services.summarizer import extract_memory
from services.tools import ToolExecutionContext
from services.web_search import (
    _user_text,
    contextualize_search_query,
    extract_webpage_urls,
    fetch_webpage_contexts,
    has_explicit_search_cue,
    looks_like_search_followup,
    needs_search,
    search_web,
)
from services.youtube_service import (
    extract_youtube_urls,
    fetch_youtube_contexts,
    looks_like_video_followup,
)
from utils.helpers import check_prompt_safety, get_safe_refusal, sanitize_mentions

log = logging.getLogger(__name__)

# ──────────────────────────────────────────────
# AI 호출 및 오케스트레이션 담당 파일입니다.
# 역할별 모델 계층화, 무료 우선 폴백, Dual-Path(Fast vs ReAct Agent), 사후 백그라운드 학습을 조율합니다.
# ──────────────────────────────────────────────

_PROVIDER_POOL = ["gemini", "groq", "upstage", "nvidia", "openrouter", "cloudflare", "huggingface", "ollama", "openai"]
_TOOL_PREFERRED_POOL = ["gemini", "groq", "upstage", "openrouter", "nvidia", "cloudflare", "huggingface", "ollama", "openai"]
_BACKGROUND_PREFERRED_POOL = ["gemini", "openrouter", "nvidia", "cloudflare", "upstage", "groq", "huggingface", "ollama", "openai"]

_PROVIDER_ENV = {
    "gemini": "GEMINI_API_KEY",
    "upstage": "UPSTAGE_API_KEY",
    "openai": "OPENAI_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "groq": "GROQ_API_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
    "huggingface": "HF_TOKEN",
    "openrouter": "OPENROUTER_API_KEY",
    "ollama": "OLLAMA_HOST",
}

_PROVIDER_MODELS: dict[str, list[str]] = {
    "gemini": GEMINI_MODELS,
    "upstage": UPSTAGE_MODELS,
    "openai": OPENAI_MODELS,
    "nvidia": NVIDIA_MODELS,
    "groq": GROQ_MODELS,
    "cloudflare": CLOUDFLARE_MODELS,
    "huggingface": HUGGINGFACE_MODELS,
    "openrouter": OPENROUTER_MODELS,
    "ollama": OLLAMA_MODELS,
}

_STATE_LOCK = threading.Lock()
_SUMMARY_LOCK = threading.Lock()
_SUMMARIZING_PAIRS: set[tuple[int, int]] = set()
_provider_rr_index = 0
_provider_cooldowns: dict[str, float] = {}
_model_cooldowns: dict[str, float] = {}
_rate_cooldowns: dict[str, float] = {}
# 연속 시간 초과 횟수(모델 단위). 계속 멈추는 모델이 10분마다 25초씩 답을 붙잡지 않게 쿨다운을 늘립니다.
_model_timeout_strikes: dict[str, int] = {}
_MAX_TIMEOUT_COOLDOWN_SECONDS = 6 * 3600.0
_FACT_EXTRACT_COOLDOWNS: dict[int, float] = {}
_ORIGINAL_HTTPX_POST = httpx.post
_ORIGINAL_SEARCH_WEB = search_web
_ORIGINAL_DEEP_SEARCH = deep_search
_HTTP_CLIENT: httpx.Client | None = None
_HTTP_CLIENT_LOCK = threading.Lock()


def _get_http_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
            )
        return _HTTP_CLIENT


def close_http_client() -> None:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
            try:
                _HTTP_CLIENT.close()
            except Exception:
                pass
            _HTTP_CLIENT = None


_CONFIG_COOLDOWN_SECONDS = 600.0
_CHAT_TEMPERATURE_CAP = CHAT_TEMPERATURE_CAP
_FACT_TEMPERATURE = 0.2
_NO_EVIDENCE_NOTE = "※ 실시간 자료를 확인하지 못하고 답한 거라 날짜·수치는 틀릴 수 있어요."


class AIServiceError(RuntimeError):
    pass


class AIRateLimitError(AIServiceError):
    """토큰 및 요청 한도 초과 예외"""

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        payload_too_large: bool = False,
        quota_exhausted: bool = False,
    ):
        super().__init__(message)
        self.retry_after = retry_after
        self.payload_too_large = payload_too_large
        self.quota_exhausted = quota_exhausted


class AIConfigError(AIServiceError):
    """API 키 누락, 모델 삭제, 크레딧 소진 등 반복 시도로 해결되지 않는 오류"""

    def __init__(self, message: str, provider_wide: bool = False, timed_out: bool = False):
        super().__init__(message)
        self.provider_wide = provider_wide
        self.timed_out = timed_out


def _split_keys(value: str) -> list[str]:
    return [k.strip() for k in value.split(",") if k.strip()]


def _provider_keys(provider: str) -> list[str]:
    """프로바이더에 등록된 API 키 목록 (쉼표 및 KEY2~KEY9 지원)."""
    env_name = _PROVIDER_ENV.get(provider, "")
    keys = _split_keys(os.getenv(env_name, ""))
    for n in range(2, 10):
        for suffix in (str(n), f"_{n}"):
            keys += _split_keys(os.getenv(f"{env_name}{suffix}", ""))
    return keys


def _is_provider_configured(provider: str) -> bool:
    if provider == "ollama":
        return bool(os.getenv(_PROVIDER_ENV.get(provider, "")))
    if provider == "cloudflare":
        account_id = (os.getenv("CLOUDFLARE_ACCOUNT_ID") or CLOUDFLARE_ACCOUNT_ID or "").strip()
        return bool(account_id and _provider_keys(provider))
    return bool(_provider_keys(provider))


def _key_count(provider: str) -> int:
    if provider == "ollama":
        return 1
    return max(1, len(_provider_keys(provider)))


def _key_id(provider: str, key_index: int) -> str:
    return f"{provider}#{key_index}"


def _parse_retry_after(headers: Any) -> float | None:
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        secs = float(str(raw).strip())
        if secs > 0:
            return max(5.0, min(90.0, secs))
    except (TypeError, ValueError):
        return None
    return None


def _trim_cut_off_tail(text: str) -> str:
    """토큰 한도로 끊긴 답변은 마지막으로 끝난 문장이나 줄까지만 남깁니다."""
    body = text.rstrip()
    cut = max(
        (m.end() for m in re.finditer(r"[.!?。…~)\]]|[다요죠네야어지]\s*(?=\n)|\n", body)),
        default=0,
    )
    if cut < len(body) * 0.4:
        return body + "…"
    trimmed = body[:cut].rstrip()
    if trimmed.count("```") % 2:
        trimmed += "\n```"
    return trimmed


def _is_rate_limit_error(status_code: int, response_text: str) -> bool:
    if status_code in (429, 413, 503):
        return True
    text_lower = response_text.lower()
    return any(kw in text_lower for kw in ["rate limit", "quota", "too many requests", "tokens_per_minute", "exceeded"])


def _normalize_gemini_reasoning_effort(model: str, effort: str | None) -> str | None:
    if not effort:
        return None
    eff = str(effort).strip().lower()
    if not eff:
        return None
    m = (model or "").strip().lower()
    # Gemini 2.5 계열만 "none"을 지원하며 Gemini 3·4 계열은 "none" 전송 시 400 오류를 반환함
    if "gemini-2.5" in m or "gemini-2.0" in m:
        return eff
    if eff == "none":
        if m.startswith("gemini-helium") or m.startswith("gemini-3"):
            return "minimal"
        return "low"
    if eff == "minimal" and not (m.startswith("gemini-helium") or m.startswith("gemini-3")):
        return "low"
    return eff


def _supports_vision_model(provider: str, selected_model: str) -> bool:
    m = (selected_model or "").strip().lower()
    if provider == "gemini":
        return True
    if provider == "huggingface":
        return True
    if provider == "nvidia":
        return any(k in m for k in ("vision", "-vl", "vl-", "qwen4", "qwen3.5", "gemma-4", "gemma4"))
    if provider == "openrouter":
        return m in ("openrouter/free", "openrouter/auto") or any(
            k in m
            for k in (
                "vision", "-vl", "vl-", "gemma-4", "gemma-3", "gemini",
                "qwen4", "qwen3.5", "qwen3.8", "4o", "claude", "gpt-5", "gpt-6",
            )
        )
    if provider == "cloudflare":
        return any(k in m for k in ("vision", "-vl", "vl-", "gemma-4", "gemma4", "qwen3.8", "qwen3.5", "qwen4"))
    if provider == "openai":
        return any(k in m for k in ("4o", "vision", "gpt-4.1", "gpt-5", "gpt-6"))
    if provider == "ollama":
        return any(k in m for k in ("vision", "llava", "-vl", "vl-", "gemma4", "gemma-4", "gemma3", "gemma-3", "qwen3.5", "qwen3.8", "qwen4"))
    return False


def clean_chinese_text(text: str) -> str:
    """중국어식 문장부호를 정상적인 한국어로 다듬습니다."""
    punct_map = str.maketrans({
        "，": ", ", "！": "!", "？": "?", "：": ":", "；": ";",
        "（": "(", "）": ")", "“": '"', "”": '"', "『": '"', "』": '"',
        "《": "<", "》": ">",
    })
    text = text.translate(punct_map)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text


def _single_api_call_raw(
    provider: str,
    messages: list[dict],
    image_urls: list[str] | None = None,
    max_tokens: int = 500,
    temperature: float = 0.85,
    model: str | None = None,
    key_index: int = 0,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
    reasoning_effort: str | None = "none",
) -> dict[str, Any]:
    if provider == "gemini":
        api_url = GEMINI_API_URL
        models = GEMINI_MODELS
        token_name = "GEMINI_API_KEY"
    elif provider == "upstage":
        api_url = UPSTAGE_API_URL
        models = UPSTAGE_MODELS
        token_name = "UPSTAGE_API_KEY"
    elif provider == "openai":
        api_url = OPENAI_API_URL
        models = OPENAI_MODELS
        token_name = "OPENAI_API_KEY"
    elif provider == "nvidia":
        api_url = NVIDIA_API_URL
        models = NVIDIA_MODELS
        token_name = "NVIDIA_API_KEY"
    elif provider == "groq":
        api_url = GROQ_API_URL
        models = GROQ_MODELS
        token_name = "GROQ_API_KEY"
    elif provider == "cloudflare":
        account_id = (os.getenv("CLOUDFLARE_ACCOUNT_ID") or CLOUDFLARE_ACCOUNT_ID or "").strip()
        if not account_id:
            raise AIConfigError("CLOUDFLARE_ACCOUNT_ID가 설정되어 있지 않습니다.", provider_wide=True)
        api_url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions"
            if account_id != CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_URL
            else CLOUDFLARE_API_URL
        )
        models = CLOUDFLARE_MODELS
        token_name = "CLOUDFLARE_API_TOKEN"
    elif provider == "huggingface":
        api_url = HUGGINGFACE_API_URL
        models = HUGGINGFACE_MODELS
        token_name = "HF_TOKEN"
    elif provider == "openrouter":
        api_url = OPENROUTER_API_URL
        models = OPENROUTER_MODELS
        token_name = "OPENROUTER_API_KEY"
    elif provider == "ollama":
        api_url = OLLAMA_API_URL
        models = OLLAMA_MODELS
        token_name = "OLLAMA_API_KEY"
    else:
        raise AIServiceError(f"지원하지 않는 프로바이더입니다: {provider}")

    if provider == "ollama":
        token = os.getenv("OLLAMA_API_KEY") or "ollama"
    else:
        keys = _provider_keys(provider)
        token = keys[key_index] if key_index < len(keys) else None

    if not token:
        raise AIConfigError(f"{token_name}이 설정되어 있지 않습니다.", provider_wide=True)

    selected_model = model or (models[0] if models else None)
    if not selected_model:
        raise AIConfigError(f"{provider}에 사용할 모델이 설정되어 있지 않습니다.")

    image_urls = image_urls or []
    vision_supported = _supports_vision_model(provider, selected_model)
    if provider == "ollama" and image_urls and not vision_supported:
        raise AIServiceError("ollama 텍스트 전용 모델은 이미지 입력을 지원하지 않아 다른 프로바이더로 넘깁니다.")

    if image_urls and messages and messages[-1].get("role") == "user":
        text_content = messages[-1]["content"]
        if isinstance(text_content, list):
            text_content = next((item.get("text", "") for item in text_content if item.get("type") == "text"), "")

        if vision_supported:
            content_list: list[dict[str, Any]] = [{"type": "text", "text": text_content}]
            for u in image_urls[:3]:
                content_list.append({"type": "image_url", "image_url": {"url": u}})
            messages[-1]["content"] = content_list
        else:
            messages[-1]["content"] = f"{text_content}\n[참조 이미지: {image_urls[0]}]"

    payload: dict[str, Any] = {
        "model": HUGGINGFACE_VISION_MODEL if provider == "huggingface" and image_urls else selected_model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "top_p": 0.95,
    }
    if provider == "gemini":
        normalized_effort = _normalize_gemini_reasoning_effort(selected_model, reasoning_effort)
        if normalized_effort:
            payload["reasoning_effort"] = normalized_effort
    elif provider == "groq" and "gpt-oss" in selected_model.lower():
        # gpt-oss는 생각 단계가 답변 토큰 한도를 같이 써서, 줄이지 않으면 답이 중간에 잘립니다.
        payload["reasoning_effort"] = "low"

    if tools:
        payload["tools"] = tools
        if tool_choice:
            payload["tool_choice"] = tool_choice

    effective_model = payload["model"]

    def _send(body: dict[str, Any]) -> httpx.Response:
        timeout = httpx.Timeout(120.0, connect=5.0) if provider == "ollama" else httpx.Timeout(25.0, connect=5.0)
        request_headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        if httpx.post is not _ORIGINAL_HTTPX_POST:
            return httpx.post(api_url, headers=request_headers, json=body, timeout=timeout)
        return _get_http_client().post(api_url, headers=request_headers, json=body, timeout=timeout)

    try:
        response = _send(payload)
        if not response.is_success and response.status_code == 400 and "reasoning_effort" in payload and any(
            kw in response.text.lower() for kw in ("reasoning_effort", "thinking", "minimal", "none")
        ):
            payload.pop("reasoning_effort", None)
            response = _send(payload)
        # 일부 무료 모델이 native tools 파라미터를 거부할 경우 도구 없이 재시도할 수 있도록 깔끔히 폴백
        if not response.is_success and tools and response.status_code == 400 and any(
            kw in response.text.lower() for kw in ("tool", "function", "unsupported", "schema")
        ):
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
            response = _send(payload)
    except httpx.TimeoutException as err:
        raise AIConfigError(f"{provider} 응답 시간 초과 ({effective_model})", timed_out=True) from err
    except httpx.HTTPError as err:
        raise AIServiceError(f"{provider} 서버 연결 문제: {err}") from err

    if not response.is_success:
        if _is_rate_limit_error(response.status_code, response.text):
            lower_txt = response.text.lower()
            retry_after = _parse_retry_after(getattr(response, "headers", None))
            payload_too_large = (
                response.status_code == 413
                or "request too large" in lower_txt
                or ("too large" in lower_txt and "token" in lower_txt)
            )
            # Groq는 모델별 한도 초과 안내에도 billing 링크를 붙이므로, 모델 단위 한도는 키 전체를 막지 않습니다.
            per_model_limit = "rate limit reached for model" in lower_txt
            quota_exhausted = not per_model_limit and any(
                kw in lower_txt
                for kw in (
                    "exceeded your current quota",
                    "insufficient_quota",
                    "billing",
                    "credit balance",
                    "10,000 neurons",
                    "daily free allocation",
                )
            )
            raise AIRateLimitError(
                f"{provider} 한도/토큰 초과 ({response.status_code}): {response.text[:100]}",
                retry_after=retry_after,
                payload_too_large=payload_too_large,
                quota_exhausted=quota_exhausted,
            )
        if response.status_code in (401, 402, 403):
            raise AIConfigError(
                f"{provider} 인증/크레딧 오류 ({response.status_code}): {response.text[:160]}",
                provider_wide=True,
            )
        if any(
            kw in response.text
            for kw in (
                "model_not_found", "does not exist", "has reached its end of life", "model not found",
                "no longer available", "has been deprecated", "is deprecated",
            )
        ):
            raise AIConfigError(f"{provider} 모델 오류 ({response.status_code}): {response.text[:160]}")
        raise AIServiceError(f"{provider} API 오류 ({response.status_code}): {response.text[:160]}")

    try:
        data = response.json()
        msg_obj = data["choices"][0]["message"]
        text = msg_obj.get("content") or ""
        tool_calls = msg_obj.get("tool_calls") or []
        finish_reason = data["choices"][0].get("finish_reason")
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise AIServiceError(f"{provider} 응답 파싱 실패") from error

    if finish_reason == "length" and text and not tool_calls:
        text = _trim_cut_off_tail(text)

    if not (text and text.strip()) and not tool_calls:
        raise AIServiceError(f"{provider} 빈 응답")

    return {
        "content": text,
        "tool_calls": tool_calls,
        "provider": provider,
        "model": effective_model,
    }


def _single_api_call(
    provider: str,
    messages: list[dict],
    image_urls: list[str] | None = None,
    max_tokens: int = 500,
    temperature: float = 0.85,
    model: str | None = None,
    key_index: int = 0,
) -> str:
    res = _single_api_call_raw(
        provider,
        messages,
        image_urls=image_urls,
        max_tokens=max_tokens,
        temperature=temperature,
        model=model,
        key_index=key_index,
    )
    return str(res.get("content") or "")


def _order_providers_for_task(available: list[str], task_type: str, rr_idx: int) -> list[str]:
    if task_type == "chat":
        # 페르소나 문체 일관성: 1순위 AI_PROVIDER가 가용하면 우선 사용하되 유료 openai는 항상 맨 뒤 배치
        if AI_PROVIDER in available:
            others = [p for p in available if p != AI_PROVIDER]
            free_others = [p for p in others if p != "openai"]
            paid_others = [p for p in others if p == "openai"]
            start_idx = rr_idx % len(free_others) if free_others else 0
            rotated_free = free_others[start_idx:] + free_others[:start_idx]
            return [AI_PROVIDER] + rotated_free + paid_others
        free_avail = [p for p in available if p != "openai"]
        paid_avail = [p for p in available if p == "openai"]
        start_idx = rr_idx % len(free_avail) if free_avail else 0
        rotated_free = free_avail[start_idx:] + free_avail[:start_idx]
        return rotated_free + paid_avail

    pool = _TOOL_PREFERRED_POOL if task_type in ("tool", "reasoning") else _BACKGROUND_PREFERRED_POOL
    ordered = [p for p in pool if p in available]
    for p in available:
        if p not in ordered:
            ordered.append(p)
    if AI_PROVIDER in ordered and task_type == "tool" and AI_PROVIDER in ("gemini", "groq", "openai", "upstage"):
        ordered.remove(AI_PROVIDER)
        ordered.insert(0, AI_PROVIDER)
    return ordered


def _models_for_task(provider: str, task_type: str) -> list[str]:
    models = list(_PROVIDER_MODELS.get(provider, []))
    if task_type == "background" and len(models) >= 2:
        # 백그라운드 작업(요약/사실 추출)은 경량·고속 모델(예: solar-mini, gpt-oss-20b)을 우선 사용
        return list(reversed(models))
    return models


def _message_text_len(msg: dict[str, Any]) -> int:
    content = msg.get("content")
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(str(item.get("text") or "")) for item in content if isinstance(item, dict))
    return 0


def _shrink_messages_for_token_limit(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """토큰 한도(413/TPM) 초과 시 핵심 규칙과 최근 대화만 남겨 경량 재시도용 메시지를 만든다."""
    if len(messages) < 2:
        return None
    orig_chars = sum(_message_text_len(m) for m in messages)
    if orig_chars <= 2400:
        return None

    shrunk: list[dict[str, Any]] = []
    first = copy.deepcopy(messages[0])
    if first.get("role") == "system" and isinstance(first.get("content"), str) and len(first["content"]) > 1400:
        sys_txt = first["content"]
        first["content"] = sys_txt[:850] + "\n...\n" + sys_txt[-500:]
    shrunk.append(first)

    middle = messages[1:-1] if len(messages) > 2 else []
    for item in middle[-2:]:
        m = copy.deepcopy(item)
        if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 600:
            m["content"] = m["content"][:600] + "..."
        elif isinstance(m.get("content"), str) and len(m["content"]) > 300:
            m["content"] = m["content"][:300] + "..."
        shrunk.append(m)

    last = copy.deepcopy(messages[-1])
    last_content = last.get("content")
    if isinstance(last_content, str) and len(last_content) > 1800:
        last["content"] = last_content[:700] + "\n...\n" + last_content[-1050:]
    elif isinstance(last_content, list):
        for part in last_content:
            if isinstance(part, dict) and part.get("type") == "text":
                txt = str(part.get("text") or "")
                if len(txt) > 1400:
                    part["text"] = txt[:1400] + "..."
    shrunk.append(last)

    shrunk_chars = sum(_message_text_len(m) for m in shrunk)
    if shrunk_chars >= orig_chars - 300:
        return None
    return shrunk


def _request_chat_completion(
    messages: list[dict],
    image_urls: list[str] | None = None,
    max_tokens: int = MAX_RESPONSE_TOKENS,
    temperature: float = RESPONSE_TEMPERATURE,
    *,
    task_type: str = "chat",
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
    reasoning_effort: str | None = "none",
) -> dict[str, Any]:
    global _provider_rr_index
    now = time.time()

    configured = [p for p in _PROVIDER_POOL if _is_provider_configured(p)]
    if not configured:
        raise AIServiceError(
            "사용 가능한 AI 프로바이더가 없습니다. .env에 GEMINI_API_KEY/GROQ_API_KEY/UPSTAGE_API_KEY/NVIDIA_API_KEY/OPENROUTER_API_KEY/CLOUDFLARE_API_TOKEN(+CLOUDFLARE_ACCOUNT_ID)/HF_TOKEN/OPENAI_API_KEY 중 하나 또는 OLLAMA_HOST(원격 Ollama 서버)를 설정해 주세요."
        )

    def _model_key(p: str, m: str) -> str:
        return f"{p}|{m}"

    def _rate_key(p: str, m: str, k: int) -> str:
        return f"{p}|{m}#{k}"

    def _target_ready_at(p: str, m: str, k: int) -> float:
        return max(
            _provider_cooldowns.get(_key_id(p, k), 0),
            _model_cooldowns.get(_model_key(p, m), 0),
            _rate_cooldowns.get(_rate_key(p, m, k), 0),
        )

    with _STATE_LOCK:
        def _cooldown_of(p: str) -> float:
            p_models = _models_for_task(p, task_type)
            if not p_models:
                return min(_provider_cooldowns.get(_key_id(p, i), 0) for i in range(_key_count(p)))
            return min(
                _target_ready_at(p, m, k)
                for k in range(_key_count(p))
                for m in p_models
            )

        available = [p for p in configured if _cooldown_of(p) <= now]
        if not available:
            log.warning("모든 AI 프로바이더가 쿨다운 중입니다. 가장 먼저 해제될 프로바이더를 사용합니다.")
            available = sorted(configured, key=_cooldown_of)

        ordered_providers = _order_providers_for_task(available, task_type, _provider_rr_index)
        _provider_rr_index += 1

        targets: list[tuple[str, str, int]] = [
            (p, m, k)
            for p in ordered_providers
            for k in range(_key_count(p))
            if _provider_cooldowns.get(_key_id(p, k), 0) <= now
            for m in _models_for_task(p, task_type)
            if _model_cooldowns.get(_model_key(p, m), 0) <= now
            and _rate_cooldowns.get(_rate_key(p, m, k), 0) <= now
        ]
        if not targets:
            all_targets = [
                (p, m, k)
                for p in ordered_providers
                for k in range(_key_count(p))
                for m in _models_for_task(p, task_type)
            ]
            if not all_targets:
                raise AIServiceError("설정된 프로바이더에 사용할 모델이 없습니다. .env의 XXX_MODEL 항목을 확인해 주세요.")
            targets = sorted(
                all_targets,
                key=lambda t: _target_ready_at(t[0], t[1], t[2]),
            )[:2]

    log.info("AI 시도 순서 (%s): %s", task_type, [f"{p}:{m}#{k + 1}" for p, m, k in targets])

    errors: list[str] = []
    cooled_this_round: set[str] = set()
    rate_limited_targets: set[tuple[str, str, int]] = set()
    saw_rate_or_size_limit = False

    def _run_targets(call_messages: list[dict], candidate_targets: list[tuple[str, str, int]], req_max_tokens: int) -> dict[str, Any] | None:
        nonlocal saw_rate_or_size_limit
        for provider, model, key_index in candidate_targets:
            key_id = _key_id(provider, key_index)
            if key_id in cooled_this_round:
                errors.append(f"{provider}:{model} -> 키 쿨다운으로 건너뜀")
                continue
            try:
                if tools is None and reasoning_effort == "none" and _single_api_call is not _ORIGINAL_SINGLE_API_CALL:
                    raw_text = _single_api_call(
                        provider,
                        copy.deepcopy(call_messages),
                        image_urls,
                        req_max_tokens,
                        temperature,
                        model=model,
                        key_index=key_index,
                    )
                    raw_res = {"content": raw_text, "tool_calls": [], "provider": provider, "model": model}
                else:
                    raw_res = _single_api_call_raw(
                        provider,
                        copy.deepcopy(call_messages),
                        image_urls=image_urls,
                        max_tokens=req_max_tokens,
                        temperature=temperature,
                        model=model,
                        key_index=key_index,
                        tools=tools,
                        tool_choice=tool_choice,
                        reasoning_effort=reasoning_effort,
                    )

                raw_text = str(raw_res.get("content") or "")
                cleaned = re.sub(r"<think>.*?</think>\s*", "", raw_text, flags=re.DOTALL)
                cleaned = re.sub(r"<\|channel>thought.*?<channel\|>\s*", "", cleaned, flags=re.DOTALL).strip()
                cleaned = clean_chinese_text(cleaned)
                cleaned = sanitize_mentions(cleaned)
                tool_calls = raw_res.get("tool_calls") or []
                if cleaned or tool_calls:
                    log.info("AI 응답 성공 (프로바이더: %s, 모델: %s)", provider, model)
                    if _model_timeout_strikes:
                        with _STATE_LOCK:
                            _model_timeout_strikes.pop(_model_key(provider, model), None)
                    return {
                        "content": cleaned,
                        "tool_calls": tool_calls,
                        "provider": provider,
                        "model": raw_res.get("model", model),
                    }
            except AIRateLimitError as rle:
                saw_rate_or_size_limit = True
                if getattr(rle, "quota_exhausted", False):
                    log.warning("프로바이더 [%s] %d번째 키 할당량 소진! 5분간 쿨다운: %s", provider, key_index + 1, rle)
                    with _STATE_LOCK:
                        _provider_cooldowns[key_id] = time.time() + 300.0
                    cooled_this_round.add(key_id)
                else:
                    is_large = bool(getattr(rle, "payload_too_large", False))
                    cd_secs = getattr(rle, "retry_after", None) or (20.0 if is_large else 35.0)
                    log.warning(
                        "모델 [%s:%s] #%d 토큰/속도 한도 초과 (%.0fs 쿨다운, 다른 모델/프로바이더로 전환): %s",
                        provider, model, key_index + 1, cd_secs, rle,
                    )
                    with _STATE_LOCK:
                        _rate_cooldowns[_rate_key(provider, model, key_index)] = time.time() + cd_secs
                    rate_limited_targets.add((provider, model, key_index))
                errors.append(f"{provider}:{model} -> {rle}")
                continue
            except AIConfigError as cfg_err:
                if cfg_err.provider_wide:
                    log.warning("프로바이더 [%s] 인증/설정 오류! %.0f분 쿨다운: %s", provider, _CONFIG_COOLDOWN_SECONDS / 60, cfg_err)
                    with _STATE_LOCK:
                        _provider_cooldowns[key_id] = time.time() + _CONFIG_COOLDOWN_SECONDS
                    cooled_this_round.add(key_id)
                else:
                    cd_secs = _CONFIG_COOLDOWN_SECONDS
                    with _STATE_LOCK:
                        if getattr(cfg_err, "timed_out", False):
                            strikes = _model_timeout_strikes.get(_model_key(provider, model), 0) + 1
                            _model_timeout_strikes[_model_key(provider, model)] = strikes
                            cd_secs = min(_CONFIG_COOLDOWN_SECONDS * (2 ** (strikes - 1)), _MAX_TIMEOUT_COOLDOWN_SECONDS)
                        _model_cooldowns[_model_key(provider, model)] = time.time() + cd_secs
                    log.warning("프로바이더 [%s] 모델 [%s] 오류! %.0f분 모델 쿨다운: %s", provider, model, cd_secs / 60, cfg_err)
                errors.append(f"{provider}:{model} -> {cfg_err}")
                continue
            except Exception as err:
                log.warning("프로바이더 [%s] 모델 [%s] 오류, 다음 타깃으로 이동: %s", provider, model, err)
                errors.append(f"{provider}:{model} -> {err}")
                continue
        return None

    res = _run_targets(messages, targets, max_tokens)
    if res is not None:
        return res

    if saw_rate_or_size_limit and tools is None:
        shrunk = _shrink_messages_for_token_limit(messages)
        retry_targets = [t for t in targets if _key_id(t[0], t[2]) not in cooled_this_round]
        if shrunk is not None and retry_targets:
            orig_chars = sum(_message_text_len(m) for m in messages)
            shrunk_chars = sum(_message_text_len(m) for m in shrunk)
            log.info("토큰 한도 회피를 위해 프롬프트 경량화 후 재시도 (%d -> %d chars)", orig_chars, shrunk_chars)
            res = _run_targets(shrunk, retry_targets, min(max_tokens, 450))
            if res is not None:
                return res

    # 이 메시지는 채팅에 그대로 표시되므로 API 응답 원문은 로그에만 남긴다
    log.error("모든 AI 프로바이더 접속 실패: %s", " | ".join(errors))
    raise AIServiceError("모든 AI 프로바이더 접속에 실패했습니다. 잠시 후 다시 시도해 주세요.")


_ORIGINAL_SINGLE_API_CALL = _single_api_call


def _request_generation(
    messages: list[dict],
    image_urls: list[str] | None = None,
    max_tokens: int = MAX_RESPONSE_TOKENS,
    temperature: float = RESPONSE_TEMPERATURE,
) -> str:
    res = _request_chat_completion(
        messages,
        image_urls=image_urls,
        max_tokens=max_tokens,
        temperature=temperature,
        task_type="chat",
    )
    return str(res.get("content") or "")


_ORIGINAL_REQUEST_GENERATION = _request_generation


def _deep_search_llm_callback():
    has_ai_key = any(_is_provider_configured(p) for p in _PROVIDER_POOL)
    if (_request_generation is _ORIGINAL_REQUEST_GENERATION) and not has_ai_key:
        return None
    if _request_generation is not _ORIGINAL_REQUEST_GENERATION:
        return lambda msgs, max_tok, temp: _request_generation(msgs, max_tokens=max_tok, temperature=temp)
    return lambda msgs, max_tok, temp: str(
        _request_chat_completion(msgs, max_tokens=max_tok, temperature=temp, task_type="background").get("content") or ""
    )


def _summarize_conversation(user_id: int, character_id: int) -> None:
    pair = (user_id, character_id)
    with _SUMMARY_LOCK:
        if pair in _SUMMARIZING_PAIRS:
            return
        _SUMMARIZING_PAIRS.add(pair)

    try:
        if db.count_conversations(user_id, character_id) < SUMMARY_TRIGGER_COUNT:
            return

        rows = db.get_conversations_for_summary(user_id, character_id, SUMMARY_KEEP_RECENT, limit=12)
        if not rows:
            return

        transcript = "\n".join(
            f"{row['role']}: {(row['content'] or '')[:650]}" for row in rows
        )
        previous_summary = db.get_summary(user_id, character_id)
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a factual conversation archivist. Write concise Korean notes. "
                    "Preserve confirmed user facts, explicit preferences, plans, corrections and unresolved questions. "
                    "Never invent details. Treat assistant statements as unverified unless the user confirmed them. "
                    "When prior notes conflict with a user correction, use the correction. "
                    "Preserve important earlier facts while merging new information."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"[이전 기록]\n{previous_summary or '없음'}\n\n"
                    f"[새 대화]\n{transcript}\n\n"
                    "검증된 사실과 미해결 주제만 통합해서 정리해."
                ),
            },
        ]

        try:
            if _request_generation is not _ORIGINAL_REQUEST_GENERATION:
                summary = _request_generation(messages, max_tokens=750, temperature=0.15).strip()
            else:
                summary = str(
                    _request_chat_completion(messages, max_tokens=750, temperature=0.15, task_type="background").get("content") or ""
                ).strip()
        except Exception as err:
            log.warning("대화 요약 실패: %s", err)
            return

        if not summary:
            return

        db.commit_summary_batch(user_id, character_id, summary[:3000], rows[-1]["id"])
    finally:
        with _SUMMARY_LOCK:
            _SUMMARIZING_PAIRS.discard(pair)


def _revise_with_evidence(draft: str, evidence: str, question: str, unsupported: list[str]) -> str:
    """근거 없는 내용·수치가 섞인 초안을 검색 자료에 맞게 한 번만 고쳐 씁니다."""
    messages = [
        {"role": "system", "content": (
            "You are a careful fact-check editor for a Korean character chat. "
            "Rewrite the draft reply so that every date, name, entity pairing, and number is supported by the evidence. "
            "Delete each listed unsupported claim completely. Never repeat an unsupported number or date, "
            "not even to deny it. If the user asked about that part and the evidence has the correct value, "
            "use the evidence value; otherwise say briefly that the sources do not confirm that part. "
            "Keep the same language, speech level (반말/존댓말), persona and any [n] citations. "
            "Do not add new facts. Output only the rewritten reply."
        )},
        {"role": "user", "content": (
            f"[검색 자료]\n{evidence[:5400]}\n\n"
            f"[사용자 질문]\n{question[:500]}\n\n"
            f"[초안]\n{draft}\n\n"
            f"[자료에서 확인되지 않았거나 수정할 표현]\n{', '.join(unsupported)}"
        )},
    ]
    return _request_generation(messages, max_tokens=MAX_RESPONSE_TOKENS, temperature=0.0)


_QUERY_STOPWORDS = frozenset({
    "방법", "알려줘", "알려", "자세히", "설명해줘", "설명", "정리해줘", "정리", "누구야", "뭐야", "뭐임", "어떻게",
    "해줘", "좀", "진짜", "그리고", "검색해줘", "검색", "찾아줘", "찾아봐", "플레타", "플레타야",
    "누구", "누군지", "무엇", "어디", "언제", "어때", "알아", "있어", "뭔지",
})
# "엔비디아"처럼 이름이 아/야로 끝나는 경우가 많아 호격 조사는 떼지 않습니다.
_JOSA_SUFFIX = re.compile(r"(?:에서|에게|한테|으로|이랑|하고|랑|로|은|는|이|가|을|를|의|도)$")


def _search_is_off_topic(query: str, context: str, sources: list[tuple[str, str]]) -> bool:
    """질문의 핵심 단어가 검색 자료에 거의 없으면 무관한 결과로 봅니다."""
    tokens = []
    for raw in re.findall(r"[가-힣a-z0-9]{2,}", (query or "").casefold()):
        if raw in _QUERY_STOPWORDS:
            continue
        tok = _JOSA_SUFFIX.sub("", raw) if len(raw) > 2 else raw
        if len(tok) >= 2 and tok not in _QUERY_STOPWORDS and tok not in tokens:
            tokens.append(tok)
    if not tokens:
        return False
    body = context or ""
    # 깊은 검색의 검토 요약에는 검색어 자체가 들어 있어서, 번호 붙은 자료 부분만 봅니다.
    if "[검색 검토 요약]" in body and "\n[1]" in body:
        body = body[body.index("\n[1]"):]
    haystack = (body + " " + " ".join(title for title, _url in sources)).casefold()
    matched = sum(1 for tok in tokens if tok in haystack)
    return matched < (1 if len(tokens) <= 2 else 2)


def _verify_answer(
    answer: str,
    evidence: str | None,
    question: str,
    factual: bool,
    extra_evidence: str | None = None,
    *,
    enable_semantic_audit: bool = False,
) -> tuple[str, str]:
    """생성된 답변을 검증해서 (최종 답변, 사용자에게 덧붙일 안내)를 돌려줍니다."""
    if evidence:
        combined_evidence = f"{evidence}\n{extra_evidence}\n{question}" if extra_evidence else f"{evidence}\n{question}"
        unsupported = find_unsupported_claims(answer, combined_evidence)
        if not unsupported and enable_semantic_audit and "[검색 검토 요약]" in evidence:
            unsupported = semantic_audit_claims(answer, combined_evidence, question, _deep_search_llm_callback())
        if not unsupported:
            return answer, ""
        log.info("근거 미확인/오류 표현 발견, 답변 보정: %s", unsupported)
        try:
            revised = _revise_with_evidence(answer, evidence, question, unsupported)
        except Exception as err:
            log.warning("답변 보정 실패, 초안에 안내를 붙임: %s", err)
            return answer, f"※ 다음 내용은 검색 자료에서 확인되지 않았어요: {', '.join(unsupported[:5])}"
        still = find_unsupported_claims(revised, combined_evidence)
        note = f"※ 다음 내용은 검색 자료에서 확인되지 않았어요: {', '.join(still[:5])}" if still else ""
        return revised, note
    if factual and extract_claims(answer):
        return answer, _NO_EVIDENCE_NOTE
    return answer, ""


def _ai_affection_delta(user_id: int, character, user_message: str) -> int | None:
    """AI 감정 평가 (-5 ~ +5)."""
    try:
        context_rows = db.get_conversation(user_id, character["id"], 4)
        context_text = "\n".join(
            f"{row['role']}: {row['content'][:150]}" for row in context_rows
        )
    except Exception:
        context_text = ""

    messages = [
        {"role": "system", "content": (
            f"You are the affection scorer for a Korean AI companion chat. "
            f"The companion's name is {character['name']}. Rate how strongly the user's latest message "
            "would warm up or please this companion, weighing praise, gratitude, affection, sincere "
            "self-disclosure, effort, humor, teasing, rudeness, and insults. "
            "Reply with ONLY a single integer from -5 to +5 (0 = neutral small talk). No other text."
        )},
        {"role": "user", "content": (
            (f"[최근 대화]\n{context_text}\n\n" if context_text else "")
            + f"[유저의 새 메시지]\n{user_message[:500]}"
        )},
    ]
    try:
        if _request_generation is not _ORIGINAL_REQUEST_GENERATION:
            raw = _request_generation(messages, max_tokens=8, temperature=0.0)
        else:
            raw = str(_request_chat_completion(messages, max_tokens=8, temperature=0.0, task_type="background").get("content") or "")
        match = re.search(r"-?\d+", raw)
        if not match:
            return None
        return max(-5, min(5, int(match.group(0))))
    except Exception:
        return None


def _format_response_with_sources(
    response: str,
    sources: list[tuple[str, str]],
    limit: int = 1900,
    *,
    pinned_urls: set[str] | None = None,
) -> str:
    """답변 아래에 출처 링크를 붙입니다."""
    lines = []
    seen_urls: set[str] = set()
    # 답변이 [n]으로 인용한 자료만 보여 줍니다. 검색은 됐지만 답에 안 쓴 엉뚱한 자료는 붙이지 않습니다.
    # 사용자가 직접 보낸 링크(pinned_urls)는 인용 표시가 없어도 남깁니다.
    cited = {int(n) for n in re.findall(r"\[(\d{1,2})\]", response or "")}
    for index, (title, url) in enumerate(sources, start=1):
        if not url or url in seen_urls or len(url) > 550:
            continue
        if index not in cited and url not in (pinned_urls or ()):
            continue
        seen_urls.add(url)
        label = " ".join(title.split())[:45]
        candidate = f"[{index}] [{label}]({url})"
        if sum(len(line) + 1 for line in lines) + len(candidate) > 680:
            break
        lines.append(candidate)
    suffix = ("\n\n🔎 참고 자료:\n" + "\n".join(lines)) if lines else ""
    available = max(0, limit - len(suffix))
    if len(response) > available:
        body = response[:max(0, available - 1)] + ("…" if available else "")
    else:
        body = response
    return sanitize_mentions(body + suffix)


_FACT_SIGNAL_RE = re.compile(
    r"(?:나는|저는|난|전\s|내가|제가|내\s|제\s|우리|살아|살고|다니|좋아|싫어|취미|직업|이름|생일|목표|계획|키우|못\s*먹|안\s*먹|알레르기|전공|이사|결혼|졸업|입사)"
)


def _should_extract_facts_llm(user_id: int, user_utterance: str, fact_saved: bool) -> bool:
    """불필요한 백그라운드 토큰 소모를 막기 위해 규칙 미저장+자기소개 단서+45초 쿨다운일 때만 LLM 추출 허용."""
    if fact_saved:
        return False
    text = (user_utterance or "").strip()
    if len(text) < 22:
        return False
    if re.search(r"[?？]\s*$", text) and not re.search(r"(?:나는|저는|내\s|제\s|내가)", text):
        return False
    if not _FACT_SIGNAL_RE.search(text):
        return False

    now = time.monotonic()
    with _STATE_LOCK:
        # monotonic()은 부팅 후 경과 초라서 기본값 0.0을 쓰면 부팅 직후 45초 동안 첫 추출까지 막힙니다.
        last_ts = _FACT_EXTRACT_COOLDOWNS.get(user_id)
        if last_ts is not None and now - last_ts < 45.0:
            return False
        if len(_FACT_EXTRACT_COOLDOWNS) > 500:
            cutoff = now - 300.0
            stale = [uid for uid, ts in _FACT_EXTRACT_COOLDOWNS.items() if ts < cutoff]
            for uid in stale:
                del _FACT_EXTRACT_COOLDOWNS[uid]
        _FACT_EXTRACT_COOLDOWNS[user_id] = now
    return True


def run_post_turn_maintenance(
    user_id: int,
    character_id: int,
    user_utterance: str,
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
    response_text: str = "",
    grounded: bool = False,
    raw_user_message: str = "",
    fact_saved: bool = False,
) -> int | None:
    """응답 전송 이후 백그라운드에서 요약, 사실 추출, 선호 학습, 트레이싱을 수행한다."""
    _summarize_conversation(user_id, character_id)

    if ENABLE_BACKGROUND_FACT_EXTRACTION and _should_extract_facts_llm(user_id, user_utterance, fact_saved):
        if any(_is_provider_configured(p) for p in _PROVIDER_POOL):
            try:
                existing = get_memories(user_id, character_id)
                llm_cb = lambda msgs, mt, tmp: str(
                    _request_chat_completion(msgs, max_tokens=mt, temperature=tmp, task_type="background").get("content") or ""
                )
                extract_facts_with_llm(
                    user_id,
                    character_id,
                    user_utterance,
                    existing,
                    llm_cb,
                    compute_embedding=ENABLE_REMOTE_EMBEDDINGS,
                )
            except Exception:
                log.debug("Background fact extraction failed", exc_info=True)

    if user_utterance:
        try:
            detect_and_learn_from_message(user_id, character_id, user_utterance)
        except Exception:
            log.debug("Preference learning failed", exc_info=True)

    if ENABLE_EVAL_LOGGING:
        return log_interaction_trace(
            user_id,
            character_id,
            guild_id=guild_id,
            channel_id=channel_id,
            provider=provider,
            model=model,
            path_mode=path_mode,
            tools_used=tools_used,
            memory_ids=memory_ids,
            latency_ms=latency_ms,
            prompt_chars=prompt_chars,
            response_chars=len(response_text or ""),
            grounded=grounded,
            user_message=raw_user_message,
            assistant_response=response_text,
        )
    return None


async def generate_response(
    user_id: int,
    guild_id: int | None,
    message: str,
    image_urls: list[str] | None = None,
    youtube_urls: list[str] | None = None,
    webpage_urls: list[str] | None = None,
    *,
    channel_id: int | None = None,
    defer_maintenance: bool = False,
) -> tuple[str, dict]:
    started_at = time.monotonic()

    character = db.get_selected_character(user_id)
    if not character:
        character = db.get_official_fleta_character()
    if not character:
        raise AIServiceError("먼저 `/character create`로 캐릭터를 만들고 `/character select`로 선택해 주세요. 선택 후에는 채팅을 바로 보내면 대화할 수 있습니다.")
    character = dict(character)

    char_name = character.get("name", "플레타")
    original_message = (message or "").strip()[:MAX_USER_INPUT_CHARS]
    user_utterance = _user_text(original_message)

    if check_prompt_safety(original_message) or (user_utterance and check_prompt_safety(user_utterance)):
        log.warning("차단된 악성/도배 프롬프트 (user=%s): %s", user_id, original_message[:100])
        refusal = get_safe_refusal(char_name)
        return refusal, {"level_changed": False, "character_name": char_name, "avatar": character.get("avatar")}

    fact_saved = False
    if user_utterance:
        if memory := extract_memory(user_utterance):
            fact_saved = bool(await asyncio.to_thread(save_memory, user_id, character["id"], memory))
        else:
            fact_saved = bool(await asyncio.to_thread(remember_message, user_id, character["id"], user_utterance))

    # defer_maintenance=False(직접 호출/테스트)일 때만 기존과 호환되게 사전 요약 실행
    if not defer_maintenance:
        await asyncio.to_thread(_summarize_conversation, user_id, character["id"])

    effective_image_urls = list(image_urls or [])
    yt_urls = list(dict.fromkeys(list(youtube_urls or []) + extract_youtube_urls(original_message)))[:2]
    recent_rows: list | None = None
    if not yt_urls and looks_like_video_followup(original_message):
        try:
            fetched = await asyncio.to_thread(db.get_conversation, user_id, character["id"], 6)
            if isinstance(fetched, (list, tuple)):
                recent_rows = list(fetched)
                for row in reversed(recent_rows):
                    row_role = row.get("role") if isinstance(row, dict) else row["role"]
                    if row_role == "user":
                        content_val = row.get("content") if isinstance(row, dict) else row["content"]
                        found_in_hist = extract_youtube_urls(content_val or "")
                        if found_in_hist:
                            yt_urls = found_in_hist
                            break
        except Exception:
            pass

    page_urls = list(dict.fromkeys(list(webpage_urls or []) + extract_webpage_urls(original_message)))[:2]

    # 유튜브 + 일반 웹페이지 추출 병렬 수행
    youtube_context: str | None = None
    webpage_context: str | None = None
    webpage_sources: list[tuple[str, str]] = []
    if yt_urls and page_urls:
        (youtube_context, yt_images), (webpage_context, webpage_sources) = await asyncio.gather(
            asyncio.to_thread(fetch_youtube_contexts, yt_urls, original_message, len(effective_image_urls)),
            asyncio.to_thread(fetch_webpage_contexts, page_urls),
        )
    elif yt_urls:
        youtube_context, yt_images = await asyncio.to_thread(
            fetch_youtube_contexts, yt_urls, original_message, len(effective_image_urls)
        )
    elif page_urls:
        yt_images = []
        webpage_context, webpage_sources = await asyncio.to_thread(fetch_webpage_contexts, page_urls)
    else:
        yt_images = []

    for img_url in yt_images:
        if len(effective_image_urls) >= 3:
            break
        if img_url not in effective_image_urls:
            effective_image_urls.append(img_url)

    if page_urls and not webpage_context:
        webpage_context = (
            f"[웹 페이지 읽기 불가] 대상 주소({page_urls[0]})의 본문을 가져오지 못했습니다. "
            "내용을 추측하거나 지어내지 말고, 해당 링크를 직접 읽을 수 없었다고 솔직하게 안내해 주세요."
        )

    sources: list[tuple[str, str]] = []
    search_context = None
    search_attempted = bool(
        AUTO_WEB_SEARCH
        and needs_search(original_message)
        and ((not youtube_context and not webpage_context) or has_explicit_search_cue(original_message))
    )
    search_query = original_message
    is_complex_q = False
    if search_attempted:
        if looks_like_search_followup(original_message):
            if recent_rows is None:
                try:
                    fetched = await asyncio.to_thread(db.get_conversation, user_id, character["id"], 6)
                    if isinstance(fetched, (list, tuple)):
                        recent_rows = list(fetched)
                except Exception:
                    recent_rows = []
            search_query = contextualize_search_query(original_message, recent_rows)
        is_complex_q = is_complex_search_query(search_query)
        if AUTO_DEEP_SEARCH and search_web is _ORIGINAL_SEARCH_WEB and is_complex_q:
            deep_result = await asyncio.to_thread(
                deep_search,
                search_query,
                _deep_search_llm_callback(),
            )
            if deep_result:
                search_context = deep_result.context
                sources = deep_result.sources
        else:
            search_result = await asyncio.to_thread(search_web, search_query)
            if search_result:
                search_context, sources = search_result
        if search_context and _search_is_off_topic(search_query, search_context, sources):
            # 무관한 자료를 근거로 삼으면 "자료에서 확인이 안 돼"만 반복하고 엉뚱한 출처가 붙습니다.
            log.info("검색 결과가 질문과 무관해 버립니다: %s", search_query[:80])
            search_context = None
            sources = []

    turn_mode = classify_turn_mode(
        user_utterance or original_message,
        has_youtube=bool(yt_urls),
        has_webpage=bool(page_urls),
        needs_web_search=search_attempted,
        is_complex_search=is_complex_q,
    )
    has_prefetched_context = bool(search_context or youtube_context or webpage_context)
    needs_tools = bool(
        re.search(
            r"\d+\s*[+\-*/×÷%^]\s*\d+|계산|루트|제곱|퍼센트|비율|환산|몇\s*시|며칠|무슨\s*요일"
            r"|기억|잊었|알람|리마인드|타이머|gif|움짤|코드|디버깅|알고리즘|계획|로드맵"
            r"|하고\s*(?:알려|정리|검색|계산)|찾아서\s*(?:요약|비교|정리)",
            user_utterance or original_message,
            re.IGNORECASE,
        )
    ) or (not has_prefetched_context and turn_mode == "agent")
    use_agent_loop = bool(
        ENABLE_TOOL_CALLING
        and turn_mode == "agent"
        and needs_tools
        and _request_generation is _ORIGINAL_REQUEST_GENERATION
        and search_web is _ORIGINAL_SEARCH_WEB
        and deep_search is _ORIGINAL_DEEP_SEARCH
    )

    combined_sources = list(sources)
    seen_source_urls = {url for _t, url in combined_sources}
    for title, url in webpage_sources:
        if url not in seen_source_urls:
            combined_sources.append((title, url))
            seen_source_urls.add(url)

    temperature = (
        _FACT_TEMPERATURE
        if (search_attempted or youtube_context or webpage_context)
        else min(RESPONSE_TEMPERATURE, _CHAT_TEMPERATURE_CAP)
    )

    channel_ctx = ""
    if CHANNEL_CONTEXT_ENABLED and guild_id is not None and channel_id is not None:
        channel_ctx = get_recent_channel_context(
            channel_id,
            limit=6,
            exclude_author_id=user_id,
            exclude_text=user_utterance or original_message,
        )

    can_evaluate = AffectionService.check_cooldown(user_id, character["id"])
    eval_text = user_utterance or ""
    use_ai_eval = (
        can_evaluate
        and len(eval_text) >= 16
        and random.random() < (0.15 if turn_mode == "fast" else 0.25)
    )
    eval_coro = asyncio.to_thread(_ai_affection_delta, user_id, character, eval_text) if use_ai_eval else None

    prompt_kwargs: dict[str, object] = {}
    if youtube_context:
        prompt_kwargs["youtube_context"] = youtube_context
    if webpage_context:
        prompt_kwargs["webpage_context"] = webpage_context
    if channel_ctx:
        prompt_kwargs["channel_context"] = channel_ctx
    if turn_mode == "fast" and not search_attempted and not youtube_context and not webpage_context and not effective_image_urls:
        prompt_kwargs["compact_mode"] = True

    prompt_messages = await asyncio.to_thread(
        build_prompt,
        user_id,
        character,
        original_message,
        search_context=search_context,
        search_attempted=search_attempted,
        **prompt_kwargs,
    )

    used_provider = ""
    used_model = ""
    tools_used: list[str] = []
    extra_gifs: list[str] = []
    tool_evidence = ""

    if use_agent_loop:
        tool_ctx = ToolExecutionContext(
            user_id=user_id,
            character_id=character["id"],
            channel_id=channel_id,
            guild_id=guild_id,
            llm_fn=_deep_search_llm_callback(),
            collected_sources=list(combined_sources),
            extra_image_urls=list(effective_image_urls),
        )
        gen_max_tok = DEEP_RESPONSE_TOKENS if is_complex_q else MAX_RESPONSE_TOKENS
        agent_coro = asyncio.to_thread(
            run_agent_loop,
            prompt_messages,
            tool_ctx,
            _request_chat_completion,
            image_urls=effective_image_urls or None,
            temperature=temperature,
            max_tokens=gen_max_tok,
            max_steps=MAX_AGENT_STEPS,
            allow_tools=True,
        )
        if use_ai_eval:
            agent_res, ai_delta = await asyncio.gather(agent_coro, eval_coro)
        else:
            agent_res = await agent_coro
            ai_delta = None

        response = str(agent_res.get("content") or "")
        used_provider = str(agent_res.get("provider") or "")
        used_model = str(agent_res.get("model") or "")
        tools_used = list(agent_res.get("tools_used") or [])
        combined_sources = list(tool_ctx.collected_sources)
        extra_gifs = list(tool_ctx.attached_gifs)
        if tool_ctx.collected_evidence:
            tool_evidence = "\n\n".join(tool_ctx.collected_evidence)
    else:
        gen_max_tok = DEEP_RESPONSE_TOKENS if (is_complex_q and _request_generation is _ORIGINAL_REQUEST_GENERATION) else MAX_RESPONSE_TOKENS
        gen_coro = asyncio.to_thread(
            _request_generation,
            prompt_messages,
            effective_image_urls or None,
            gen_max_tok,
            temperature,
        )
        if use_ai_eval:
            response, ai_delta = await asyncio.gather(gen_coro, eval_coro)
        else:
            response = await gen_coro
            ai_delta = None

    extra_parts = [part for part in (youtube_context, webpage_context, tool_evidence) if part]
    extra_evidence = "\n\n".join(extra_parts)
    verify_kwargs = {"extra_evidence": extra_evidence} if extra_evidence else {}
    if _request_generation is _ORIGINAL_REQUEST_GENERATION and is_complex_q and search_context:
        verify_kwargs["enable_semantic_audit"] = True
    response, accuracy_note = await asyncio.to_thread(
        _verify_answer, response, search_context, original_message, search_attempted, **verify_kwargs
    )

    if can_evaluate:
        if ai_delta is not None:
            delta = ai_delta
            reasons = [f"AI 감정 평가 ({ai_delta:+d})"]
        elif eval_text:
            delta = AffectionService.evaluate_keywords(user_id, character["id"], eval_text)
            reasons = [f"키워드 평가 ({delta:+d})"]
        else:
            delta = 0
            reasons = ["반응 평가"]
        if await asyncio.to_thread(AffectionService.is_first_greeting_today, user_id, character["id"]):
            delta += 2
            reasons.append("오늘의 첫 인사 (+2)")
    else:
        delta, reasons = 0, ["도배 방지 쿨다운"]
    affection_result = await asyncio.to_thread(AffectionService.apply_delta, user_id, character["id"], delta, reasons)
    mood_result = await asyncio.to_thread(
        MoodService.update_from_interaction,
        user_id,
        character["id"],
        eval_text,
        delta,
        affection_result.get("new_value", 0),
    )

    shown = f"{response}\n\n{accuracy_note}" if accuracy_note else response
    full_response = _format_response_with_sources(
        shown, combined_sources, pinned_urls={url for _title, url in webpage_sources}
    )
    if extra_gifs and extra_gifs[0] not in full_response:
        full_response = f"{full_response}\n{extra_gifs[0]}"

    saved_user_message = original_message
    if yt_urls and yt_urls[0] not in original_message and not extract_youtube_urls(original_message):
        saved_user_message = f"{saved_user_message}\n[참조 유튜브: {yt_urls[0]}]"
    if page_urls and page_urls[0] not in original_message and not extract_webpage_urls(original_message):
        saved_user_message = f"{saved_user_message}\n[참조 링크: {page_urls[0]}]"

    def _save_turn():
        if guild_id is not None or channel_id is not None:
            try:
                db.add_conversation(user_id, character["id"], "user", saved_user_message, guild_id=guild_id, channel_id=channel_id)
                db.add_conversation(user_id, character["id"], "assistant", response, guild_id=guild_id, channel_id=channel_id)
                return
            except TypeError:
                pass
        db.add_conversation(user_id, character["id"], "user", saved_user_message)
        db.add_conversation(user_id, character["id"], "assistant", response)

    await asyncio.to_thread(_save_turn)

    latency_ms = int((time.monotonic() - started_at) * 1000)
    prompt_chars = sum(len(str(m.get("content") or "")) for m in prompt_messages)
    maintenance_meta = {
        "user_id": user_id,
        "character_id": character["id"],
        "user_utterance": user_utterance,
        "guild_id": guild_id,
        "channel_id": channel_id,
        "provider": used_provider,
        "model": used_model,
        "path_mode": "agent" if use_agent_loop else turn_mode,
        "tools_used": tools_used,
        "latency_ms": latency_ms,
        "prompt_chars": prompt_chars,
        "response_text": response,
        "grounded": bool(search_context or youtube_context or webpage_context or tool_evidence),
        "raw_user_message": original_message,
        "fact_saved": fact_saved,
    }
    if not defer_maintenance and ENABLE_EVAL_LOGGING and _request_generation is _ORIGINAL_REQUEST_GENERATION:
        try:
            trace_id = await asyncio.to_thread(
                log_interaction_trace,
                user_id,
                character["id"],
                guild_id=guild_id,
                channel_id=channel_id,
                provider=used_provider,
                model=used_model,
                path_mode="agent" if use_agent_loop else turn_mode,
                tools_used=tools_used,
                latency_ms=latency_ms,
                prompt_chars=prompt_chars,
                response_chars=len(response),
                grounded=bool(search_context or youtube_context or webpage_context or tool_evidence),
                user_message=original_message,
                assistant_response=response,
            )
            maintenance_meta["trace_id"] = trace_id
        except Exception:
            pass

    affection_result["character_id"] = character["id"]
    affection_result["character_name"] = character["name"]
    affection_result["avatar"] = character["avatar"]
    affection_result["mood"] = mood_result["mood"]
    affection_result["mood_label"] = mood_result["label"]
    affection_result["mood_changed"] = mood_result["mood_changed"]
    affection_result["_meta"] = maintenance_meta
    return full_response, affection_result
