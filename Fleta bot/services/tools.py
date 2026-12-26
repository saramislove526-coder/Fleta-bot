"""Fleta 통합 도구 레지스트리 (ToolRegistry) — 기존 검색·유튜브·계산·기억·알람·GIF를 LLM 도구로 노출."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import re
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

from database.database import db
from services.deep_search import deep_search, is_complex_search_query
from services.gif_service import search_gif
from services.memory import retrieve_relevant_memories, save_memory
from services.web_search import fetch_webpage_contexts, search_web_details
from services.youtube_service import fetch_youtube_contexts
from utils.math_eval import safe_eval_math


def _format_delay(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes}분"
    hours, mins = divmod(minutes, 60)
    return f"{hours}시간" if mins == 0 else f"{hours}시간 {mins}분"


@dataclass
class ToolExecutionContext:
    user_id: int
    character_id: int
    channel_id: int | None = None
    guild_id: int | None = None
    llm_fn: Callable[[list[dict], int, float], str] | None = None
    collected_sources: list[tuple[str, str]] = field(default_factory=list)
    collected_evidence: list[str] = field(default_factory=list)
    extra_image_urls: list[str] = field(default_factory=list)
    attached_gifs: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)

    def add_sources(self, sources: list[tuple[str, str]]) -> None:
        seen = {u for _t, u in self.collected_sources}
        for title, url in sources:
            if url and url not in seen:
                self.collected_sources.append((title, url))
                seen.add(url)

    def add_evidence(self, text: str) -> None:
        if text and text.strip():
            self.collected_evidence.append(text.strip()[:5400])


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "실시간 웹 검색, 뉴스, 날씨, 환율, 백과사전 정보를 검색한다. 비교·분석 질문은 deep=true로 심층 검색한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "검색할 한국어 또는 영어 질의어"},
                    "deep": {"type": "boolean", "description": "복잡한 비교·원인 분석이면 true"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_webpage",
            "description": "공개 웹페이지 URL의 제목과 본문 내용을 안전하게 읽어온다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "읽을 http/https 웹페이지 URL"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "watch_youtube",
            "description": "유튜브 영상 링크의 제목, 채널, 설명, 자막을 추출한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "유튜브 영상 URL"},
                    "question": {"type": "string", "description": "영상에 대해 확인할 질문"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": "정확한 산술·수학 수식 계산(사칙연산, 거듭제곱, sqrt, sin/cos/log 등)을 수행한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "계산할 파이썬 수식 (예: (1250*3.4)+sqrt(144))"},
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "유저와 나눈 장기 기억(신상, 취향, 약속) 및 이전 대화 요약을 검색한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "찾고 싶은 기억 키워드 또는 질문"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory_fact",
            "description": "유저에 대해 새로 알게 된 중요한 장기 사실·목표·취향을 기억 DB에 저장한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "저장할 간결한 한국어 사실 문장"},
                    "category": {"type": "string", "enum": ["explicit", "profile", "preference", "general"]},
                },
                "required": ["fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_alarm",
            "description": "알람 목록 조회(list), 새 알람 예약(add), 현재 채널 알람 취소(cancel)를 수행한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "cancel"]},
                    "delay_minutes": {"type": "integer", "description": "add일 때 몇 분 후인지 (1~10080)"},
                    "note": {"type": "string", "description": "알람 메모"},
                    "repeat": {"type": "string", "enum": ["none", "daily", "weekly"]},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "현재 KST 또는 지정 타임존의 날짜·시각·요일을 정확히 확인한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "timezone_name": {"type": "string", "description": "IANA 타임존 (기본 Asia/Seoul)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_gif",
            "description": "상황에 어울리는 리액션 GIF(움짤) URL을 검색해 응답에 첨부한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "GIF 검색 키워드"},
                },
                "required": ["query"],
            },
        },
    },
]


def execute_tool(name: str, arguments: dict[str, Any] | str, ctx: ToolExecutionContext) -> str:
    if isinstance(arguments, str):
        try:
            args = json.loads(arguments) if arguments.strip() else {}
        except ValueError:
            args = {}
    elif isinstance(arguments, dict):
        args = arguments
    else:
        args = {}

    if name not in ctx.tools_used:
        ctx.tools_used.append(name)

    try:
        if name == "web_search":
            query = str(args.get("query") or "").strip()[:240]
            if not query:
                return "오류: query가 비어 있습니다."
            use_deep = bool(args.get("deep")) or is_complex_search_query(query)
            if use_deep:
                deep_res = deep_search(query, llm_fn=ctx.llm_fn)
                if deep_res:
                    ctx.add_sources(deep_res.sources)
                    ctx.add_evidence(deep_res.context)
                    return deep_res.context[:4500]
            bundle = search_web_details(query)
            if not bundle:
                return "검색 결과를 찾지 못했습니다."
            ctx.add_sources(bundle.sources)
            ctx.add_evidence(bundle.context)
            return bundle.context[:3800]

        if name == "read_webpage":
            url = str(args.get("url") or "").strip()
            if not url:
                return "오류: url이 비어 있습니다."
            page_ctx, sources = fetch_webpage_contexts([url], limit=1)
            if not page_ctx:
                return "웹페이지를 읽을 수 없었습니다 (비공개 주소이거나 접근 실패)."
            ctx.add_sources(sources)
            ctx.add_evidence(page_ctx)
            return page_ctx[:3800]

        if name == "watch_youtube":
            url = str(args.get("url") or "").strip()
            q = str(args.get("question") or "")
            if not url:
                return "오류: url이 비어 있습니다."
            yt_ctx, imgs = fetch_youtube_contexts([url], q, len(ctx.extra_image_urls))
            if not yt_ctx:
                return "유튜브 영상을 불러오지 못했습니다."
            for img in imgs:
                if len(ctx.extra_image_urls) < 3 and img not in ctx.extra_image_urls:
                    ctx.extra_image_urls.append(img)
            ctx.add_evidence(yt_ctx)
            return yt_ctx[:4200]

        if name == "calculate":
            expr = str(args.get("expression") or "").strip()
            # 한글/유니코드 연산자 보정
            normalized = expr.replace("×", "*").replace("÷", "/").replace("^", "**").replace(",", "")
            val = safe_eval_math(normalized)
            if isinstance(val, float) and val.is_integer() and abs(val) < 1e15:
                val = int(val)
            elif isinstance(val, float):
                val = round(val, 10)
            return f"{expr} = {val}"

        if name == "search_memory":
            query = str(args.get("query") or "").strip()
            rows = retrieve_relevant_memories(ctx.user_id, ctx.character_id, query, limit=12)
            summary = db.get_summary(ctx.user_id, ctx.character_id)
            parts = []
            if rows:
                parts.append("[관련 기억]\n" + "\n".join(f"- [{r.get('category', 'general')}] {r['memory']}" for r in rows))
            if summary:
                parts.append(f"[이전 대화 요약]\n{summary[:1200]}")
            return "\n\n".join(parts) if parts else "저장된 관련 기억이 없습니다."

        if name == "save_memory_fact":
            fact = str(args.get("fact") or "").strip()
            cat = str(args.get("category") or "explicit")
            if cat not in ("explicit", "profile", "preference", "general"):
                cat = "explicit"
            if not fact:
                return "오류: fact가 비어 있습니다."
            saved = save_memory(ctx.user_id, ctx.character_id, fact, category=cat)
            return f"기억 저장 완료: {fact}" if saved else f"이미 동일한 기억이 존재합니다: {fact}"

        if name == "manage_alarm":
            action = str(args.get("action") or "list").lower()
            if action == "list":
                rows = db.get_user_alarms(ctx.user_id, ctx.channel_id)
                if not rows:
                    return "현재 채널에 예약된 알람이 없습니다."
                now_ts = time.time()
                lines = []
                for row in rows[:10]:
                    rem_min = max(1, int((row["fire_at"] - now_ts) // 60))
                    lines.append(f"#{row['id']} {row['note'] or '알람'} ({_format_delay(rem_min)} 후)")
                return "예약된 알람:\n" + "\n".join(lines)
            if action == "cancel":
                cnt = db.cancel_user_alarms(ctx.user_id, ctx.channel_id)
                return f"알람 {cnt}개를 취소했습니다."
            if action == "add":
                if not ctx.channel_id:
                    return "오류: 채널 정보가 없어 알람을 등록할 수 없습니다."
                try:
                    mins = max(1, min(10080, int(args.get("delay_minutes") or 1)))
                except (TypeError, ValueError):
                    return "오류: delay_minutes가 올바르지 않습니다."
                note = str(args.get("note") or "알람").strip()[:100] or "알람"
                repeat = str(args.get("repeat") or "none").lower()
                repeat_sec = {"daily": 86400, "weekly": 604800}.get(repeat, 0)
                aid = db.add_alarm(ctx.user_id, ctx.channel_id, time.time() + mins * 60, note, repeat_sec)
                return f"알람 #{aid} 설정 완료: {_format_delay(mins)} 후 '{note}' (반복: {repeat})"
            return f"알 수 없는 알람 action: {action}"

        if name == "get_current_time":
            tz_name = str(args.get("timezone_name") or "Asia/Seoul").strip()
            try:
                tz = ZoneInfo(tz_name)
            except Exception:
                tz = timezone(timedelta(hours=9))
                tz_name = "Asia/Seoul"
            now = datetime.now(tz)
            weekdays = ("월", "화", "수", "목", "금", "토", "일")
            return now.strftime(f"%Y년 %m월 %d일 ({weekdays[now.weekday()]}요일) %H:%M:%S [{tz_name}]")

        if name == "search_gif":
            q = str(args.get("query") or "").strip()
            if not q:
                return "오류: query가 비어 있습니다."
            gif_url = search_gif(q)
            if not gif_url:
                return "적절한 GIF를 찾지 못했습니다."
            if gif_url not in ctx.attached_gifs:
                ctx.attached_gifs.append(gif_url)
            return f"GIF 준비 완료: {gif_url}"

        return f"알 수 없는 도구: {name}"
    except Exception as exc:
        return f"도구 실행 오류 ({name}): {exc}"


def parse_text_tool_call(text: str) -> tuple[str, dict] | None:
    """네이티브 tool_calls 미지원 모델을 위한 <tool_call>{...}</tool_call> 텍스트 폴백 파서."""
    m = re.search(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", text or "", flags=re.DOTALL)
    if not m:
        return None
    try:
        payload = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(payload, dict) or not payload.get("name"):
        return None
    return str(payload["name"]), payload.get("arguments") or {}
