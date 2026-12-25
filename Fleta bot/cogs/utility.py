"""유틸리티 명령어 모음: 채널 요약, 투표, 정보 조회, 번역, 수학 등"""
import ast
import asyncio
import logging
import math
import operator
import random
import re
from datetime import datetime, timezone, timedelta

import discord
from discord import app_commands
from discord.ext import commands

from services.ai_service import _request_generation
from utils.helpers import sanitize_mentions

log = logging.getLogger(__name__)


_SAFE_MATH_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_MATH_NAMES = {
    "pi": math.pi,
    "e": math.e,
}
_SAFE_MATH_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "pow": pow,
    "floor": math.floor,
    "ceil": math.ceil,
    "min": min,
    "max": max,
}


def safe_eval_math(expression: str) -> int | float:
    """Safely evaluate basic math expressions using AST without eval()."""
    expr = (expression or "").strip()
    if not expr or len(expr) > 200:
        raise ValueError("Expression empty or too long")
    node = ast.parse(expr, mode="eval")

    def _eval(n: ast.AST, depth: int = 0) -> int | float:
        if depth > 25:
            raise ValueError("Expression too complex")
        if isinstance(n, ast.Expression):
            return _eval(n.body, depth + 1)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in _SAFE_MATH_NAMES:
                return _SAFE_MATH_NAMES[n.id]
            raise ValueError(f"Unknown name: {n.id}")
        if isinstance(n, ast.UnaryOp) and type(n.op) in _SAFE_UNARY_OPS:
            return _SAFE_UNARY_OPS[type(n.op)](_eval(n.operand, depth + 1))
        if isinstance(n, ast.BinOp) and type(n.op) in _SAFE_MATH_OPS:
            left = _eval(n.left, depth + 1)
            right = _eval(n.right, depth + 1)
            if isinstance(n.op, ast.Pow):
                if abs(right) > 1000 or (abs(left) > 10000 and abs(right) > 20):
                    raise ValueError("Exponent too large")
            return _SAFE_MATH_OPS[type(n.op)](left, right)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            func = _SAFE_MATH_FUNCS.get(n.func.id)
            if func is None:
                raise ValueError(f"Unknown function: {n.func.id}")
            args = [_eval(arg, depth + 1) for arg in n.args]
            if not args or len(args) > 10:
                raise ValueError("Invalid argument count")
            if n.func.id == "pow" and len(args) == 2:
                if abs(args[1]) > 1000 or (abs(args[0]) > 10000 and abs(args[1]) > 20):
                    raise ValueError("Exponent too large")
            return func(*args)
        raise ValueError("Unsupported expression")

    result = _eval(node)
    if not isinstance(result, (int, float)) or math.isnan(result) or math.isinf(result):
        raise ValueError("Invalid numeric result")
    return result


class Utility(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    # ── 채널 요약 ──
    @app_commands.command(name="summarize", description="현재 채널의 최근 대화를 AI가 요약해줍니다.")
    @app_commands.describe(count="요약할 메시지 수 (기본 30, 최대 100)")
    async def summarize(self, interaction: discord.Interaction, count: int = 30):
        count = max(5, min(count, 100))
        await interaction.response.defer()

        try:
            messages_list = []
            async for msg in interaction.channel.history(limit=count):
                if self.bot.user and msg.author.bot and msg.author.id == self.bot.user.id:
                    continue
                content = msg.content.strip()
                if not content:
                    continue
                author = msg.author.display_name
                messages_list.append(f"{author}: {content[:200]}")

            messages_list.reverse()

            if len(messages_list) < 2:
                await interaction.followup.send("요약할 메시지가 충분하지 않아요!", ephemeral=True)
                return

            transcript = "\n".join(messages_list)[:4000]

            ai_messages = [
                {"role": "system", "content": (
                    "You are a helpful assistant that summarizes Discord chat conversations. "
                    "Summarize in Korean with bullet points for key topics. "
                    "Start with a one-line overview, then bullet points. Be concise."
                )},
                {"role": "user", "content": f"다음 대화를 요약해줘:\n\n{transcript}"},
            ]

            summary = await asyncio.to_thread(_request_generation, ai_messages, max_tokens=600, temperature=0.3)
            summary = sanitize_mentions(summary)

            embed = discord.Embed(
                title=f"📋 채널 대화 요약 (최근 {count}개 메시지)",
                description=summary[:4000],
                color=discord.Color.blue(),
            )
            embed.set_footer(text=f"요청: {interaction.user.display_name}")
            await interaction.followup.send(embed=embed)
        except Exception:
            log.exception("Channel summarize failed")
            await interaction.followup.send("요약 생성 중 오류가 발생했어요. 잠시 후 다시 시도해주세요.", ephemeral=True)

    # ── 투표 ──
    @app_commands.command(name="poll", description="간단한 투표를 만듭니다.")
    @app_commands.describe(
        question="투표 질문",
        option1="선택지 1", option2="선택지 2",
        option3="선택지 3 (선택)", option4="선택지 4 (선택)", option5="선택지 5 (선택)",
    )
    async def poll(self, interaction: discord.Interaction, question: str, option1: str, option2: str,
                   option3: str = "", option4: str = "", option5: str = ""):
        options = [o for o in [option1, option2, option3, option4, option5] if o.strip()]
        emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
        description = "\n".join(f"{emojis[i]} {opt}" for i, opt in enumerate(options))
        embed = discord.Embed(title=f"📊 {question}", description=description, color=discord.Color.gold())
        embed.set_footer(text=f"투표 생성: {interaction.user.display_name} · 이모지를 눌러 투표하세요!")
        await interaction.response.send_message(embed=embed)
        try:
            msg = await interaction.original_response()
            for i in range(len(options)):
                await msg.add_reaction(emojis[i])
        except discord.DiscordException:
            pass

    # ── 서버 정보 ──
    @app_commands.command(name="serverinfo", description="서버 정보를 확인합니다.")
    async def serverinfo(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("이 명령어는 서버에서만 사용할 수 있어요!", ephemeral=True)
            return
        embed = discord.Embed(title=f"📌 {guild.name} 서버 정보", color=discord.Color.green())
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="👑 서버장", value=str(guild.owner) if guild.owner else "알 수 없음", inline=True)
        embed.add_field(name="👥 멤버 수", value=f"{guild.member_count}명", inline=True)
        embed.add_field(name="💬 채널 수", value=f"텍스트 {len(guild.text_channels)} / 음성 {len(guild.voice_channels)}", inline=True)
        embed.add_field(name="🎭 역할 수", value=f"{len(guild.roles)}개", inline=True)
        embed.add_field(name="📅 생성일", value=guild.created_at.strftime("%Y-%m-%d"), inline=True)
        embed.add_field(name="🔒 인증 수준", value=str(guild.verification_level), inline=True)
        if guild.description:
            embed.add_field(name="📝 서버 설명", value=guild.description[:200], inline=False)
        await interaction.response.send_message(embed=embed)

    # ── 유저 정보 ──
    @app_commands.command(name="userinfo", description="유저 정보를 확인합니다.")
    @app_commands.describe(user="정보를 볼 유저 (비워두면 본인)")
    async def userinfo(self, interaction: discord.Interaction, user: discord.Member = None):
        target = user or interaction.user
        target_color = getattr(target, "color", None) or discord.Color.blurple()
        embed = discord.Embed(title=f"👤 {target.display_name}", color=target_color)
        if target.avatar:
            embed.set_thumbnail(url=target.avatar.url)
        embed.add_field(name="🏷️ 사용자명", value=str(target), inline=True)
        embed.add_field(name="🆔 ID", value=str(target.id), inline=True)
        embed.add_field(name="📅 계정 생성", value=target.created_at.strftime("%Y-%m-%d"), inline=True)
        if hasattr(target, "joined_at") and target.joined_at:
            embed.add_field(name="📥 서버 참가", value=target.joined_at.strftime("%Y-%m-%d"), inline=True)
        raw_roles = getattr(target, "roles", None) or []
        roles = [r.mention for r in raw_roles[1:]][:10]
        if roles:
            embed.add_field(name=f"🎭 역할 ({len(raw_roles) - 1}개)", value=" ".join(roles), inline=False)
        await interaction.response.send_message(embed=embed)

    # ── 아바타 ──
    @app_commands.command(name="avatar", description="유저의 프로필 사진을 크게 봅니다.")
    @app_commands.describe(user="프로필을 볼 유저 (비워두면 본인)")
    async def avatar(self, interaction: discord.Interaction, user: discord.Member = None):
        target = user or interaction.user
        embed = discord.Embed(title=f"🖼️ {target.display_name}의 프로필 사진", color=discord.Color.blurple())
        embed.set_image(url=target.display_avatar.url)
        await interaction.response.send_message(embed=embed)

    # ── 주사위 ──
    @app_commands.command(name="dice", description="주사위를 굴립니다.")
    @app_commands.describe(sides="주사위 면 수 (기본 6)", count="주사위 개수 (기본 1)")
    async def dice(self, interaction: discord.Interaction, sides: int = 6, count: int = 1):
        sides = max(2, min(sides, 100))
        count = max(1, min(count, 10))
        results = [random.randint(1, sides) for _ in range(count)]
        dice_str = ", ".join(str(r) for r in results)
        msg = f"🎲 **{sides}면 주사위 {count}개 결과**: {dice_str}"
        if count > 1:
            msg += f"\n**합계**: {sum(results)}"
        await interaction.response.send_message(msg)

    # ── 선택 ──
    @app_commands.command(name="choose", description="여러 선택지 중 하나를 골라줍니다.")
    @app_commands.describe(choices="선택지들을 쉼표(,)로 구분해서 입력하세요")
    async def choose(self, interaction: discord.Interaction, choices: str):
        options = [c.strip() for c in choices.split(",") if c.strip()]
        if len(options) < 2:
            await interaction.response.send_message("최소 2개의 선택지를 쉼표로 구분해서 입력해주세요!", ephemeral=True)
            return
        await interaction.response.send_message(f"🤔 고민 끝! **{random.choice(options)}** (으)로 결정! 🎯")

    # ── 번역 ──
    @app_commands.command(name="translate", description="텍스트를 다른 언어로 번역합니다.")
    @app_commands.describe(text="번역할 텍스트", to="번역할 언어 (기본: 영어)")
    @app_commands.choices(to=[
        app_commands.Choice(name="영어", value="English"),
        app_commands.Choice(name="한국어", value="Korean"),
        app_commands.Choice(name="일본어", value="Japanese"),
        app_commands.Choice(name="중국어", value="Chinese"),
        app_commands.Choice(name="스페인어", value="Spanish"),
        app_commands.Choice(name="프랑스어", value="French"),
    ])
    async def translate(self, interaction: discord.Interaction, text: str, to: str = "English"):
        await interaction.response.defer()
        try:
            ai_messages = [
                {"role": "system", "content": f"You are a translator. Translate the following text to {to}. Output ONLY the translated text, nothing else."},
                {"role": "user", "content": text[:1000]},
            ]
            result = await asyncio.to_thread(_request_generation, ai_messages, max_tokens=500, temperature=0.1)
            result = sanitize_mentions(result)
            embed = discord.Embed(title=f"🌐 번역 → {to}", color=discord.Color.teal())
            embed.add_field(name="원문", value=text[:500], inline=False)
            embed.add_field(name="번역", value=result[:1000], inline=False)
            await interaction.followup.send(embed=embed)
        except Exception:
            log.exception("Translation failed")
            await interaction.followup.send("번역 중 오류가 발생했어요. 잠시 후 다시 시도해주세요.", ephemeral=True)

    # ── 계산기 ──
    @app_commands.command(name="calc", description="수학 계산을 해줍니다.")
    @app_commands.describe(expression="계산할 수식 (예: 2+3*4, sqrt(16), 15%4)")
    async def calc(self, interaction: discord.Interaction, expression: str):
        safe_expr = expression.strip()
        try:
            result = safe_eval_math(safe_expr)
            if isinstance(result, float):
                if result == int(result) and abs(result) < 1e15:
                    result = int(result)
                else:
                    result = round(result, 10)
            await interaction.response.send_message(f"🧮 `{safe_expr}` = **{result}**")
        except ZeroDivisionError:
            await interaction.response.send_message("❌ 0으로 나눌 수 없어요!", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ 계산할 수 없는 수식이에요!", ephemeral=True)

    # ── 핑 ──
    @app_commands.command(name="ping", description="봇의 응답 속도를 확인합니다.")
    async def ping(self, interaction: discord.Interaction):
        latency = round(self.bot.latency * 1000)
        if latency < 100:
            status = "🟢 매우 빠름"
        elif latency < 200:
            status = "🟡 양호"
        else:
            status = "🔴 느림"
        await interaction.response.send_message(f"🏓 퐁! **{latency}ms** {status}")

    # ── 웹 검색 ──
    @app_commands.command(name="search", description="실시간 웹·뉴스·위키·날씨·환율 검색 및 복잡한 질문 심층 검토")
    @app_commands.describe(
        query="검색할 키워드나 질문 (예: RTX 5080 vs RX 9070 XT 비교, 서울 날씨, 100달러 환율)",
        mode="검색 방식 (기본: 복잡한 질문 자동 심층 검토)",
        ai_summary="검색 결과 기반 AI 요약도 함께 볼지 여부 (기본: 켜짐)",
    )
    @app_commands.choices(mode=[
        app_commands.Choice(name="자동 판단 (복잡한 질문은 심층 검토)", value="auto"),
        app_commands.Choice(name="심층 검토 (질의 분해·교차확인·원문 열람)", value="deep"),
        app_commands.Choice(name="빠른 검색 (단일 패스)", value="fast"),
    ])
    async def search_command(
        self,
        interaction: discord.Interaction,
        query: str,
        mode: str = "auto",
        ai_summary: bool = True,
    ):
        await interaction.response.defer()
        clean_query = query.strip()[:240]
        if not clean_query:
            await interaction.followup.send("검색어를 입력해 주세요!", ephemeral=True)
            return

        from services.deep_search import deep_search, is_complex_search_query
        from services.web_search import search_web_details

        use_deep = (mode == "deep") or (mode == "auto" and is_complex_search_query(clean_query))
        deep_result = None
        bundle = None

        if use_deep:
            from services.ai_service import _PROVIDER_ENV
            import os
            has_ai = any(os.getenv(k) for k in _PROVIDER_ENV.values())
            llm_cb = (lambda msgs, mt, tmp: _request_generation(msgs, max_tokens=mt, temperature=tmp)) if has_ai else None
            deep_result = await asyncio.to_thread(deep_search, clean_query, llm_cb)
            if not deep_result:
                await interaction.followup.send(f"🔍 **'{clean_query}'**에 대한 심층 검색 결과를 찾지 못했어요.", ephemeral=True)
                return
            evidence_text = deep_result.context
            items = deep_result.items
            engines = deep_result.engines
        else:
            bundle = await asyncio.to_thread(search_web_details, clean_query)
            if not bundle:
                await interaction.followup.send(f"🔍 **'{clean_query}'**에 대한 검색 결과를 찾지 못했어요.", ephemeral=True)
                return
            evidence_text = bundle.context
            items = bundle.items
            engines = bundle.engines

        summary_text = ""
        if ai_summary:
            try:
                sys_prompt = (
                    "You are a thorough Korean research assistant. Answer ONLY from the supplied search evidence. "
                    "If the question compares items or asks multiple parts, organize clearly per item/topic. "
                    "Cite sources inline like [1], [2]. Highlight discrepancies or missing data openly; never invent facts."
                )
                ai_messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": f"[질문] {clean_query}\n\n[검색 자료]\n{evidence_text[:5400]}"},
                ]
                summary_text = await asyncio.to_thread(
                    _request_generation,
                    ai_messages,
                    max_tokens=600 if use_deep else 400,
                    temperature=0.15,
                )
                summary_text = sanitize_mentions(summary_text.strip())
            except Exception:
                summary_text = ""

        embed = discord.Embed(
            title=f"{'🧠 심층 검토 검색' if deep_result else '🔎 검색 결과'}: {clean_query[:190]}",
            description=summary_text[:1800] if summary_text else "수집·검토된 주요 출처입니다.",
            color=discord.Color.purple() if deep_result else discord.Color.blue(),
        )
        if deep_result:
            q_preview = " / ".join(deep_result.queries_run[:4])
            review_val = f"{deep_result.review_summary}\n하위 질의: `{q_preview}`"
            embed.add_field(name="🧪 검색 검토 결과", value=review_val[:1024], inline=False)

        for idx, item in enumerate(items[:6], 1):
            meta_bits = [bit for bit in (item.get("engine"), item.get("published_at")) if bit]
            meta_tag = f" `({' · '.join(meta_bits)})`" if meta_bits else ""
            snippet = " ".join((item.get("snippet") or "").split())[:200]
            field_val = f"[{item['title'][:80]}]({item['url']}){meta_tag}\n{snippet}"
            embed.add_field(name=f"[{idx}] {item['title'][:60]}", value=field_val[:1024], inline=False)

        engines_str = " · ".join(engines) if engines else "Web"
        mode_tag = f"딥서치 {deep_result.passes}단계" if deep_result else "빠른 검색"
        embed.set_footer(text=f"{mode_tag} · 엔진: {engines_str} · 요청: {interaction.user.display_name}")
        await interaction.followup.send(embed=embed)

    # ── GIF / 움짤 검색 (Klipy) ──
    @app_commands.command(name="gif", description="Klipy에서 애니메이션 GIF(움짤)을 검색하여 전송합니다.")
    @app_commands.describe(query="검색할 키워드 (예: 고양이, dance, 축하, laugh)")
    async def gif_command(self, interaction: discord.Interaction, query: str):
        await interaction.response.defer()
        from services.gif_service import search_gif
        gif_url = await asyncio.to_thread(search_gif, query)
        if gif_url:
            await interaction.followup.send(gif_url)
        else:
            await interaction.followup.send(f"🔍 **'{query}'**에 대한 GIF를 찾을 수 없어요. 다른 키워드로 검색해 보세요!", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Utility(bot))
