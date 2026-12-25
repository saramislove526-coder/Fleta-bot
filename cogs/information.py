import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from services.media import profile_text
from services.ai_service import VisionUnsupportedError, describe_images
from services.web_search import fetch_webpage_details

log = logging.getLogger(__name__)

_URL_ERRORS = {
    "private_network": "내부망·로컬·클라우드 메타데이터 주소는 읽지 않습니다.",
    "unsupported_url": "이 주소는 페이지 읽기를 지원하지 않는 형식입니다.",
    "not_found": "페이지를 찾을 수 없습니다 (404).",
    "login_required": "이 페이지는 로그인/권한이 필요해 본문을 읽을 수 없습니다.",
    "javascript_required": "자바스크립트로 화면을 그리는 페이지라 단순 요청으로는 본문을 읽을 수 없습니다.",
    "too_large": "페이지가 너무 커서 읽지 않았습니다 (250KiB 제한).",
    "unsupported_type": "HTML/텍스트가 아닌 형식(PDF, 이미지 등)이라 이 기능으로는 읽지 않습니다.",
    "timeout": "페이지 응답이 시간 초과되었습니다.",
    "network_error": "페이지에 연결하지 못했습니다.",
    "empty": "페이지에서 읽을 수 있는 본문을 찾지 못했습니다.",
    "http_error": "페이지가 오류를 반환했습니다.",
    "bad_url": "주소 형식이 올바르지 않습니다.",
}


class Information(commands.Cog):
    """공개 프로필 조회와 단일 URL 읽기 (검색과 구분)."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="profile", description="유저의 공개 프로필 정보를 확인합니다.")
    @app_commands.describe(
        user="확인할 유저 (비우면 본인)",
        user_id="확인할 유저의 Discord ID (선택, user 대신 사용 가능)",
        describe_avatar="아바타를 비전 모델로 설명할지 여부",
    )
    async def profile(
        self,
        interaction: discord.Interaction,
        user: discord.Member | None = None,
        user_id: str | None = None,
        describe_avatar: bool = True,
    ):
        target = user or interaction.user
        if user_id and str(user_id).strip():
            try:
                parsed_id = int(str(user_id).strip())
            except ValueError:
                await interaction.response.send_message("❌ 유저 ID는 숫자여야 합니다.", ephemeral=True)
                return
            try:
                target = await self.bot.fetch_user(parsed_id)
            except discord.NotFound:
                await interaction.response.send_message("❌ 해당 유저를 찾을 수 없습니다.", ephemeral=True)
                return
            except discord.DiscordException:
                await interaction.response.send_message("❌ 유저 정보를 가져오지 못했습니다.", ephemeral=True)
                return
        member = target if isinstance(target, discord.Member) else None
        if member is None and interaction.guild is not None:
            member = interaction.guild.get_member(target.id)
            if member is None:
                try:
                    member = await interaction.guild.fetch_member(target.id)
                except (discord.NotFound, discord.Forbidden):
                    member = None

        text = profile_text(target, member, interaction.guild)
        embed = discord.Embed(
            title=f"{target.display_name} 프로필",
            description=text[:4096],
            color=discord.Color.blurple(),
        )
        try:
            embed.set_thumbnail(url=target.display_avatar.url)
        except Exception:
            pass

        if describe_avatar:
            try:
                description = await asyncio.to_thread(describe_images, [target.display_avatar.url], avatar=True)
                embed.add_field(name="아바타 시각 설명", value=(description or "설명 없음")[:1024], inline=False)
            except VisionUnsupportedError as err:
                embed.add_field(name="아바타 시각 설명", value=f"지금은 이미지 분석을 할 수 없습니다.\n{err}", inline=False)
            except Exception:
                log.exception("Avatar description failed for %s", target.id)
                embed.add_field(name="아바타 시각 설명", value="아바타 이미지를 읽지 못했습니다.", inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="url", description="URL 페이지의 제목/본문 요약을 읽습니다. (웹 검색과 다름)")
    @app_commands.describe(url="읽을 페이지 주소")
    async def read_url(self, interaction: discord.Interaction, url: str):
        await interaction.response.defer(ephemeral=True)
        try:
            results = await asyncio.to_thread(fetch_webpage_details, [url], 1)
        except Exception:
            log.exception("URL fetch crashed")
            await interaction.followup.send("페이지를 읽는 중 내부 오류가 발생했습니다.", ephemeral=True)
            return

        result = results[0] if results else None
        if not result or not result.get("ok"):
            reason = (result or {}).get("error") or "network_error"
            await interaction.followup.send(_URL_ERRORS.get(reason, "페이지를 읽지 못했습니다."), ephemeral=True)
            return

        embed = discord.Embed(
            title=(result.get("title") or "웹 페이지")[:256],
            description=(result.get("content") or "본문이 비어 있습니다.")[:4000],
            url=result.get("final_url") or url,
            color=discord.Color.green(),
        )
        if result.get("http_status"):
            embed.set_footer(text=f"HTTP {result['http_status']} · 이 주소만 읽음 (검색 결과 아님)")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Information(bot))