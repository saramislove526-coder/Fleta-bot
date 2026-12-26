"""Dual-Path 인텐트 라우터 및 ReAct Tool-Calling 에이전트 실행 루프."""
from __future__ import annotations

import copy
import json
import logging
import re
from typing import Any, Callable

from config import DEEP_RESPONSE_TOKENS, MAX_AGENT_STEPS, MAX_RESPONSE_TOKENS
from services.tools import TOOL_DEFINITIONS, ToolExecutionContext, execute_tool, parse_text_tool_call

log = logging.getLogger(__name__)

_SMALL_TALK_FAST_RE = re.compile(
    r"^(?:안녕|ㅎㅇ|하이|고마워|감사|ㅋㅋ+|ㅎㅎ+|뭐해|뭐하냐|심심해|배고파|사랑해|좋아해|잘자|졸려|피곤해)[!?.~\s]*$",
    re.IGNORECASE,
)

_AGENT_TRIGGER_PATTERNS = (
    # 정확한 계산/코딩/추론/계획
    re.compile(r"\d+\s*[+\-*/×÷%^]\s*\d+"),
    re.compile(r"(?:계산|루트|제곱|퍼센트|비율|환산|몇\s*시|며칠|무슨\s*요일|계획|로드맵|단계별|코드|디버깅|알고리즘|분석|비교)"),
    # 기억 회상 질문
    re.compile(r"(?:내가\s*(?:뭐라고|언제|어디|누구|무슨)|내\s*(?:생일|이름|직업|취미|목표|기억)|기억나|잊었|기억해\s*\?)"),
    # 복합/다중 요청
    re.compile(r"(?:하고\s*(?:알려|정리|검색|계산)|찾아서\s*(?:요약|비교|정리))"),
)


def classify_turn_mode(
    message: str,
    *,
    has_youtube: bool = False,
    has_webpage: bool = False,
    needs_web_search: bool = False,
    is_complex_search: bool = False,
) -> str:
    """대화의 복잡도에 따라 'fast'(초고속 단일 호출) 또는 'agent'(ReAct 도구 루프)를 결정한다."""
    text = " ".join((message or "").split()).strip()
    if not text:
        return "fast"
    if _SMALL_TALK_FAST_RE.match(text) and not (has_youtube or has_webpage or needs_web_search):
        return "fast"
    if is_complex_search or needs_web_search:
        return "agent"
    if (has_youtube or has_webpage) and len(text) >= 24:
        return "agent"
    if any(pat.search(text) for pat in _AGENT_TRIGGER_PATTERNS):
        return "agent"
    if len(text) >= 160 and ("?" in text or "어떻게" in text or "왜" in text):
        return "agent"
    return "fast"


def _assistant_tool_call_message(content: str, tool_calls: list[dict[str, Any]]) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


def run_agent_loop(
    messages: list[dict[str, Any]],
    ctx: ToolExecutionContext,
    completion_fn: Callable[..., dict[str, Any]],
    *,
    image_urls: list[str] | None = None,
    temperature: float = 0.35,
    max_tokens: int | None = None,
    max_steps: int = MAX_AGENT_STEPS,
    allow_tools: bool = True,
) -> dict[str, Any]:
    """ReAct Tool-Calling 루프를 실행하고 최종 텍스트 및 메타데이터를 반환한다."""
    eff_max_tokens = max_tokens or DEEP_RESPONSE_TOKENS
    working_messages = copy.deepcopy(messages)

    if allow_tools and working_messages and working_messages[0].get("role") == "system":
        working_messages[0]["content"] += (
            "\n\n[Available Tools Guidance]\n"
            "You have access to tools (web_search, read_webpage, watch_youtube, calculate, "
            "search_memory, save_memory_fact, manage_alarm, get_current_time, search_gif). "
            "Use tools ONLY when needed for accuracy, calculation, memory lookup, or actions. "
            "Never invent tool outputs. After receiving tool results, synthesize a natural in-character answer."
        )

    last_provider = ""
    last_model = ""
    steps = max(1, min(6, int(max_steps)))

    for step in range(steps):
        use_tools_now = allow_tools and (step < steps - 1)
        result = completion_fn(
            working_messages,
            image_urls=image_urls if step == 0 else None,
            max_tokens=eff_max_tokens,
            temperature=temperature,
            task_type="tool" if use_tools_now else "reasoning",
            tools=TOOL_DEFINITIONS if use_tools_now else None,
            tool_choice="auto" if use_tools_now else None,
            reasoning_effort="low" if not use_tools_now else None,
        )
        last_provider = result.get("provider", last_provider)
        last_model = result.get("model", last_model)
        content = (result.get("content") or "").strip()
        tool_calls = result.get("tool_calls") or []

        # 텍스트 폴백 <tool_call> 지원
        if not tool_calls and use_tools_now and "<tool_call>" in content:
            parsed = parse_text_tool_call(content)
            if parsed:
                t_name, t_args = parsed
                tool_calls = [{
                    "id": f"call_text_{step}",
                    "type": "function",
                    "function": {"name": t_name, "arguments": json.dumps(t_args, ensure_ascii=False)},
                }]

        if not tool_calls:
            return {
                "content": content,
                "provider": last_provider,
                "model": last_model,
                "tools_used": list(ctx.tools_used),
            }

        working_messages.append(_assistant_tool_call_message(content, tool_calls))
        for idx, tc in enumerate(tool_calls[:4]):
            fn = tc.get("function") or {}
            t_name = str(fn.get("name") or "")
            t_args = fn.get("arguments") or {}
            tc_id = str(tc.get("id") or f"call_{step}_{idx}")
            observation = execute_tool(t_name, t_args, ctx)
            working_messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": t_name,
                "content": observation[:4200],
            })

    # 마지막 스텝까지 tool call이 이어진 경우 도구 없이 최종 종합 생성
    final_res = completion_fn(
        working_messages,
        max_tokens=eff_max_tokens,
        temperature=temperature,
        task_type="chat",
        tools=None,
        reasoning_effort="none",
    )
    return {
        "content": (final_res.get("content") or "").strip(),
        "provider": final_res.get("provider", last_provider),
        "model": final_res.get("model", last_model),
        "tools_used": list(ctx.tools_used),
    }
