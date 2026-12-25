import asyncio
import logging
import os

import discord
import httpx
from discord import app_commands
from discord.ext import commands

from config import DISCORD_GUILD_ID
from services.hosting import (
    SETTINGS,
    HostingAgentError,
    HostingSettings,
    HostingUnavailable,
    HostingValidationError,
    get_client,
    unavailable_message,
)
from services.media import _is_public_host
from ui.confirm_view import ConfirmView
from services.hosting import SERVER_ID_RE

log = logging.getLogger(__name__)


def _is_operator(interaction: discord.Interaction) -> bool:
    if not SETTINGS.enabled:
        return False
    if interaction.guild is None:
        return False
    if DISCORD_GUILD_ID and interaction.guild.id != DISCORD_GUILD_ID:
        return False
    if SETTINGS.operator_role_id:
        roles = {getattr(r, "id", None) for r in getattr(interaction.user, "roles", [])}
        if SETTINGS.operator_role_id in roles:
            return True
    return bool(getattr(interaction.user.guild_permissions, "manage_guild", False))


async def _safe_send(interaction: discord.Interaction, message: str, ephemeral: bool = True) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(message, ephemeral=ephemeral)
    except discord.DiscordException:
        log.exception("Failed to send hosting response")


class Hosting(commands.Cog):
    """호스트 에이전트를 통한 허가된 운영 명령. 임의 셸/경로 입력은 받지 않는다."""

    mc = app_commands.Group(name="mc", description="마인크래프트 서버 상태/시작/중지/로그/백업")
    site = app_commands.Group(name="site", description="정적 사이트 호스팅 상태")

    def __init__(self, bot):
        self.bot = bot

    async def _prepare(self, interaction: discord.Interaction):
        if not _is_operator(interaction):
            await interaction.response.send_message(
                "❌ 호스팅 명령은 운영 역할 또는 서버 관리 권한이 있는 사람만 사용할 수 있습니다.", ephemeral=True
            )
            return None
        client = get_client()
        if client is None:
            await interaction.response.send_message(unavailable_message(), ephemeral=True)
            return None
        await interaction.response.defer(ephemeral=True)
        return client

    async def _run(self, interaction: discord.Interaction, label: str, factory, *args, **kwargs):
        if args and not SERVER_ID_RE.match(str(args[0] or "")):
            await interaction.followup.send("❌ 서버 ID 형식이 올바르지 않습니다.", ephemeral=True)
            return
        client = get_client()
        if client is None:
            await interaction.followup.send(unavailable_message(), ephemeral=True)
            return
        try:
            data = await asyncio.to_thread(factory, client, *args, **kwargs)
        except HostingValidationError as err:
            await interaction.followup.send(f"❌ 요청 거부: {err}", ephemeral=True)
            return
        except HostingAgentError as err:
            await interaction.followup.send(f"❌ 호스트 에이전트 오류: {err}", ephemeral=True)
            return
        except HostingUnavailable as err:
            await interaction.followup.send(f"❌ 사용 불가: {err}", ephemeral=True)
            return
        except Exception:
            log.exception("Hosting operation failed: %s", label)
            await interaction.followup.send("❌ 호스팅 작업 중 알 수 없는 오류가 발생했습니다.", ephemeral=True)
            return

        await self._audit(interaction, label, data)
        await interaction.followup.send(self._format(label, data), ephemeral=True)

    async def _audit(self, interaction: discord.Interaction, label: str, data: dict) -> None:
        if not SETTINGS.audit_channel_id:
            return
        try:
            channel = self.bot.get_channel(SETTINGS.audit_channel_id) or await self.bot.fetch_channel(SETTINGS.audit_channel_id)
            if channel is None or not hasattr(channel, "send"):
                return
            embed = discord.Embed(title=f"🖥 호스팅 작업: {label}", color=discord.Color.blurple())
            embed.add_field(name="실행자", value=f"<@{interaction.user.id}>", inline=True)
            embed.add_field(name="결과", value="성공" if data.get("ok") else "확인 필요", inline=True)
            detail = {k: v for k, v in data.items() if k not in ("ok", "logs")}
            embed.add_field(name="응답", value=f"```{str(detail)[:900]}```", inline=False)
            if data.get("logs"):
                embed.add_field(name="로그(발췌)", value=f"```{str(data['logs'])[:1200]}```", inline=False)
            await channel.send(embed=embed)
        except discord.DiscordException:
            log.exception("Failed to send hosting audit log")

    @staticmethod
    def _format(label: str, data: dict) -> str:
        if label == "mc.logs":
            logs = str(data.get("logs") or "")
            return f"📜 **로그 (마지막 {len(logs.splitlines())}줄)**\n```{logs[:1800] or '(비어 있음)'}```"
        if label == "mc.status":
            return (
                f"🖥 **서버 상태**\n"
                f"- 상태: {data.get('status', 'unknown')}\n"
                f"- 버전: {data.get('version', '-')}\n"
                f"- 플레이어: {data.get('players', '-')} / {data.get('max_players', '-')}\n"
                f"- 포트: {data.get('port', '-')}"
            )
        return f"✅ **{label}** 완료\n```{str({k: v for k, v in data.items() if k != 'logs'})[:1500]}```"

    @mc.command(name="status", description="마인크래프트 서버 상태를 확인합니다.")
    @app_commands.describe(server="서버 ID (예: main)")
    async def mc_status(self, interaction: discord.Interaction, server: str):
        client = await self._prepare(interaction)
        if client is None:
            return
        await self._run(interaction, "mc.status", client.status, server)

    @mc.command(name="start", description="마인크래프트 서버를 시작합니다. (허용 버전/자원 범위만)")
    @app_commands.describe(
        server="서버 ID",
        version="마인크래프트 버전 (허용 목록)",
        ram_mb="RAM MB (512~설정 최대)",
        disk_mb="디스크 MB (1024~설정 최대)",
    )
    async def mc_start(
        self,
        interaction: discord.Interaction,
        server: str,
        version: str,
        ram_mb: app_commands.Range[int, 512, 8192],
        disk_mb: app_commands.Range[int, 1024, 16384],
    ):
        client = await self._prepare(interaction)
        if client is None:
            return
        await self._run(interaction, "mc.start", client.start, server, version, ram_mb, disk_mb)

    @mc.command(name="stop", description="마인크래프트 서버를 중지합니다. (정상 종료 절차 사용)")
    @app_commands.describe(server="서버 ID")
    async def mc_stop(self, interaction: discord.Interaction, server: str):
        client = await self._prepare(interaction)
        if client is None:
            return
        await self._run(interaction, "mc.stop", client.stop, server)

    @mc.command(name="logs", description="마인크래프트 서버 로그 마지막 부분을 조회합니다.")
    @app_commands.describe(server="서버 ID", lines="줄 수 (1~200)")
    async def mc_logs(self, interaction: discord.Interaction, server: str, lines: app_commands.Range[int, 1, 200] = 50):
        client = await self._prepare(interaction)
        if client is None:
            return
        await self._run(interaction, "mc.logs", client.logs, server, lines)

    @mc.command(name="backup", description="마인크래프트 서버 백업을 요청합니다. (운영자 확인 필요)")
    @app_commands.describe(server="서버 ID")
    async def mc_backup(self, interaction: discord.Interaction, server: str):
        client = await self._prepare(interaction)
        if client is None:
            return
        view = ConfirmView(interaction.user.id)
        await interaction.followup.send(
            "🗄 백업은 디스크 저장 공간을 사용합니다. 진행할까요?",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            return
        await self._run(interaction, "mc.backup", client.backup, server)

    @site.command(name="status", description="정적 사이트 호스팅 상태를 확인합니다.")
    async def site_status(self, interaction: discord.Interaction):
        client = await self._prepare(interaction)
        if client is None:
            return
        site_url = os.getenv("SITE_STATUS_URL", "").strip()
        if not site_url:
            await interaction.followup.send(
                "정적 사이트 호스팅이 아직 구성되지 않았습니다. `SITE_STATUS_URL`을 설정하면 상태를 확인할 수 있습니다.",
                ephemeral=True,
            )
            return
        parsed = httpx.URL(site_url)
        if parsed.scheme != "https" or not _is_public_host(parsed.hostname or ""):
            await interaction.followup.send("❌ `SITE_STATUS_URL`은 공개 HTTPS 주소여야 합니다.", ephemeral=True)
            return
        try:
            response = await asyncio.to_thread(
                httpx.get, site_url, timeout=8.0, headers={"Accept-Encoding": "identity"}
            )
        except httpx.HTTPError:
            await interaction.followup.send("❌ 사이트 상태 요청에 실패했습니다.", ephemeral=True)
            return
        await interaction.followup.send(
            f"🌐 **정적 사이트 상태**\n- HTTP {response.status_code}\n- URL: {site_url}",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Hosting(bot))