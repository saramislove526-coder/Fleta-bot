import asyncio
import datetime
from collections import deque
import logging
import os
import re
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from database.database import db
from services.moderation import (
    MAX_TIMEOUT_SECONDS,
    audit_line,
    check_moderation_permissions,
    default_action,
    detect_rule_violation,
    repeat_count_in_window,
)
from ui.confirm_view import ConfirmView

log = logging.getLogger(__name__)

AUDIT_CHANNEL_ID = int(os.getenv("MOD_AUDIT_CHANNEL_ID", "0") or 0)
_REVIEW_COOLDOWN_SECONDS = 600
_last_review_at: dict[tuple[int, int], float] = {}
_recent_repeats: dict[tuple[int, int], deque] = {}


def _clean_reason(reason: str | None, limit: int = 500) -> str:
    text = " ".join((reason or "").split())
    text = text.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    return text[:limit]


def _human_duration(seconds: int) -> str:
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = []
    if days:
        parts.append(f"{days}일")
    if hours:
        parts.append(f"{hours}시간")
    if minutes or not parts:
        parts.append(f"{minutes}분")
    return " ".join(parts)


class Moderation(commands.Cog):
    """운영자용 제재/검토 명령. 자동 제재는 하지 않는다."""

    mod = app_commands.Group(name="mod", description="제재·검토·관리 기록 (운영자 전용)")

    def __init__(self, bot):
        self.bot = bot

    # ── 공통 헬퍼 ──
    async def _audit(self, interaction: discord.Interaction, action: str, target_id: int, target_name: str,
                    reason: str, rule_code: str = "", evidence: str = "", status: str = "applied") -> int:
        action_id = db.record_moderation_action(
            guild_id=interaction.guild.id,
            user_id=target_id,
            action=action,
            reason=_clean_reason(reason),
            moderator_id=interaction.user.id,
            rule_code=rule_code,
            evidence=evidence,
            status=status,
        )
        embed = discord.Embed(title=f"🛡 제재/검토 기록 — {action}", color=discord.Color.orange() if status == "applied" else discord.Color.grey())
        embed.add_field(name="대상", value=f"<@{target_id}> ({target_id})", inline=False)
        embed.add_field(name="실행자", value=f"<@{interaction.user.id}> ({interaction.user.id})", inline=False)
        embed.add_field(name="사유", value=(reason or "(없음)")[:1000], inline=False)
        if rule_code:
            embed.add_field(name="규칙", value=rule_code, inline=True)
        if evidence:
            embed.add_field(name="근거", value=evidence[:1000], inline=False)
        embed.add_field(name="상태", value=status, inline=True)
        embed.add_field(name="기록 ID", value=f"`#{action_id}`", inline=True)
        embed.timestamp = discord.utils.utcnow()
        try:
            channel = self.bot.get_channel(AUDIT_CHANNEL_ID) if AUDIT_CHANNEL_ID else None
            if channel is None and AUDIT_CHANNEL_ID:
                channel = await self.bot.fetch_channel(AUDIT_CHANNEL_ID)
            if channel is not None and hasattr(channel, "send"):
                await channel.send(embed=embed)
        except discord.DiscordException:
            log.exception("Failed to send moderation audit log")
        return action_id

    async def _resolved_member(self, interaction: discord.Interaction, user: discord.Member) -> Optional[discord.Member]:
        if interaction.guild is None:
            return None
        member = interaction.guild.get_member(user.id)
        if member is not None:
            return member
        try:
            return await interaction.guild.fetch_member(user.id)
        except discord.DiscordException:
            return None

    async def _bot_member(self, interaction: discord.Interaction) -> discord.Member | None:
        guild = interaction.guild
        if guild is None:
            return None
        member = guild.me
        if member is not None:
            return member
        try:
            return await guild.fetch_member(self.bot.user.id)
        except discord.DiscordException:
            return None

    async def _check_moderation(
        self, interaction: discord.Interaction, action: str, member: discord.Member | None = None
    ) -> tuple[bool, str]:
        bot_member = await self._bot_member(interaction)
        if bot_member is None:
            return False, "봇의 서버 멤버 정보를 확인할 수 없습니다."
        return check_moderation_permissions(
            interaction.user,
            member,
            bot_member,
            action,
            interaction.guild.owner_id if interaction.guild else None,
        )

    async def _run_sanction(
        self,
        interaction: discord.Interaction,
        *,
        action: str,
        member: discord.Member,
        reason: str,
        minutes: int | None = None,
        delete_days: int = 0,
    ) -> None:
        ok, reason_denied = await self._check_moderation(interaction, action, member)
        if not ok:
            await interaction.followup.send(f"❌ {reason_denied}", ephemeral=True)
            return

        try:
            if action == "timeout":
                await member.timeout(datetime.timedelta(minutes=int(minutes or 10)), reason=_clean_reason(reason))
            elif action == "kick":
                await member.kick(reason=_clean_reason(reason))
            elif action == "ban":
                await member.ban(reason=_clean_reason(reason), delete_message_days=int(delete_days))
            else:
                await interaction.followup.send("❌ 알 수 없는 제재입니다.", ephemeral=True)
                return
        except discord.Forbidden:
            await self._audit(interaction, action, member.id, str(member), reason, status="failed")
            await interaction.followup.send("❌ 권한이 부족하거나 대상이 제재할 수 없는 상태입니다. (역할 계층/봇 권한 확인)", ephemeral=True)
            return
        except discord.HTTPException as err:
            await self._audit(interaction, action, member.id, str(member), reason, status="failed")
            await interaction.followup.send(f"❌ Discord API 오류: {err.status}", ephemeral=True)
            return
        except Exception as err:
            await self._audit(interaction, action, member.id, str(member), reason, status="failed")
            await interaction.followup.send(f"❌ 제재 실행 중 오류: {err}", ephemeral=True)
            return

        await self._audit(interaction, action, member.id, str(member), reason)
        await interaction.followup.send(
            f"✅ **{action}** 완료: {member.mention} ({_human_duration(minutes * 60) if action == 'timeout' else '즉시'})",
            ephemeral=True,
        )

    # ── 명령 ──
    @mod.command(name="warn", description="경고 기록을 남깁니다. (Discord 제재 아님)")
    @app_commands.describe(user="대상 유저", reason="경고 사유")
    @app_commands.guild_only()
    async def warn(self, interaction: discord.Interaction, user: discord.Member, reason: str):
        ok, why = await self._check_moderation(interaction, "warn", user)
        if not ok:
            await interaction.response.send_message(f"❌ {why}", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        action_id = await self._audit(interaction, "warn", user.id, str(user), reason, status="warning")
        await interaction.followup.send(f"⚠️ 경고를 기록했습니다: `#{action_id}` (Discord 경고/차단은 아님)", ephemeral=True)

    @mod.command(name="timeout", description="유저를 일시 정지(타임아웃)시킵니다.")
    @app_commands.describe(user="대상 유저", minutes="분 (1 ~ 40320)", reason="사유")
    @app_commands.guild_only()
    async def timeout(self, interaction: discord.Interaction, user: discord.Member,
                     minutes: app_commands.Range[int, 1, 40320], reason: str):
        member = await self._resolved_member(interaction, user)
        if member is None:
            await interaction.response.send_message("❌ 대상 유저를 서버에서 찾을 수 없습니다.", ephemeral=True)
            return
        ok, why = await self._check_moderation(interaction, "timeout", member)
        if not ok:
            await interaction.response.send_message(f"❌ {why}", ephemeral=True)
            return
        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            f"⚠️ **{member.display_name}** 님을 **{_human_duration(minutes * 60)}** 타임아웃합니다.\n사유: {reason[:500]}\n진행할까요?",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            return
        await self._run_sanction(interaction, action="timeout", member=member, reason=reason, minutes=int(minutes))

    @mod.command(name="kick", description="유저를 서버에서 추방합니다.")
    @app_commands.describe(user="대상 유저", reason="사유")
    @app_commands.guild_only()
    async def kick(self, interaction: discord.Interaction, user: discord.Member, reason: str):
        member = await self._resolved_member(interaction, user)
        if member is None:
            await interaction.response.send_message("❌ 대상 유저를 서버에서 찾을 수 없습니다.", ephemeral=True)
            return
        ok, why = await self._check_moderation(interaction, "kick", member)
        if not ok:
            await interaction.response.send_message(f"❌ {why}", ephemeral=True)
            return
        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            f"⚠️ **{member.display_name}** 님을 추방합니다.\n사유: {reason[:500]}\n진행할까요?",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            return
        await self._run_sanction(interaction, action="kick", member=member, reason=reason)

    @mod.command(name="ban", description="유저를 서버에서 차단(밴)합니다.")
    @app_commands.describe(user="대상 유저", reason="사유", delete_days="최근 메시지 삭제 기간(0~7일)")
    @app_commands.guild_only()
    async def ban(self, interaction: discord.Interaction, user: discord.Member, reason: str,
                 delete_days: app_commands.Range[int, 0, 7] = 0):
        member = await self._resolved_member(interaction, user)
        if member is None:
            await interaction.response.send_message("❌ 대상 유저를 서버에서 찾을 수 없습니다.", ephemeral=True)
            return
        ok, why = await self._check_moderation(interaction, "ban", member)
        if not ok:
            await interaction.response.send_message(f"❌ {why}", ephemeral=True)
            return
        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            f"⛔ **{member.display_name}** 님을 밴합니다.\n사유: {reason[:500]}\n진행할까요?",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed is not True:
            return
        await self._run_sanction(interaction, action="ban", member=member, reason=reason, delete_days=int(delete_days))

    @mod.command(name="unban", description="밴을 해제합니다.")
    @app_commands.describe(user_id="밴된 유저의 Discord ID", reason="사유")
    @app_commands.guild_only()
    async def unban(self, interaction: discord.Interaction, user_id: int, reason: str):
        if not hasattr(interaction.user, "guild_permissions") or not interaction.user.guild_permissions.ban_members:
            await interaction.response.send_message("❌ 서버 밴 관리 권한이 필요합니다.", ephemeral=True)
            return
        bot_member = await self._bot_member(interaction)
        if bot_member is None or not bot_member.guild_permissions.ban_members:
            await interaction.response.send_message("❌ 봇에 밴 관리 권한이 필요합니다.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await interaction.guild.unban(discord.Object(id=user_id), reason=_clean_reason(reason))
        except discord.NotFound:
            await interaction.followup.send("❌ 해당 유저의 밴을 찾을 수 없습니다.", ephemeral=True)
            return
        except discord.Forbidden:
            await interaction.followup.send("❌ 밴 해제 권한이 부족합니다.", ephemeral=True)
            return
        await self._audit(interaction, "unban", user_id, f"ID:{user_id}", reason)
        await interaction.followup.send(f"✅ 밴을 해제했습니다: `#{user_id}`", ephemeral=True)

    @mod.command(name="removetimeout", description="타임아웃을 해제합니다.")
    @app_commands.describe(user="대상 유저", reason="사유")
    @app_commands.guild_only()
    async def removetimeout(self, interaction: discord.Interaction, user: discord.Member, reason: str):
        member = await self._resolved_member(interaction, user)
        if member is None:
            await interaction.response.send_message("❌ 대상 유저를 서버에서 찾을 수 없습니다.", ephemeral=True)
            return
        ok, why = await self._check_moderation(interaction, "removetimeout", member)
        if not ok:
            await interaction.response.send_message(f"❌ {why}", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await member.timeout(None, reason=_clean_reason(reason))
        except discord.Forbidden:
            await interaction.followup.send("❌ 타임아웃 해제 권한이 부족합니다.", ephemeral=True)
            return
        except discord.HTTPException as err:
            await interaction.followup.send(f"❌ Discord API 오류: {err.status}", ephemeral=True)
            return
        await self._audit(interaction, "removetimeout", user.id, str(user), reason)
        await interaction.followup.send(f"✅ 타임아웃을 해제했습니다: {user.mention}", ephemeral=True)

    @mod.command(name="undo", description="밴/타임아웃을 되돌립니다. (추방은 재초대 필요)")
    @app_commands.describe(action_id="기록 ID (/mod audit 에서 확인)", reason="사유")
    @app_commands.guild_only()
    async def undo(self, interaction: discord.Interaction, action_id: int, reason: str):
        actor = interaction.user
        row = db.get_moderation_action(action_id)
        if not row or row["guild_id"] != interaction.guild.id:
            await interaction.response.send_message("❌ 해당 기록을 찾을 수 없습니다.", ephemeral=True)
            return
        action = row["action"]
        target_id = row["user_id"]
        if action == "ban":
            required_permission = "ban_members"
            permission_label = "밴 관리"
        elif action in ("timeout", "removetimeout"):
            required_permission = "moderate_members"
            permission_label = "타임아웃 해제"
        else:
            await interaction.response.send_message(
                "❌ 이 기록은 되돌리기 지원하지 않습니다. (추방은 재초대 필요)", ephemeral=True
            )
            return
        if not hasattr(actor, "guild_permissions") or not getattr(actor.guild_permissions, required_permission, False):
            await interaction.response.send_message(f"❌ 서버 {permission_label} 권한이 필요합니다.", ephemeral=True)
            return
        bot_member = await self._bot_member(interaction)
        if bot_member is None:
            await interaction.response.send_message("❌ 봇의 서버 멤버 정보를 확인할 수 없습니다.", ephemeral=True)
            return
        member = None
        if action == "ban":
            if not bot_member.guild_permissions.ban_members:
                await interaction.response.send_message("❌ 봇에 밴 관리 권한이 필요합니다.", ephemeral=True)
                return
        elif action in ("timeout", "removetimeout"):
            member = interaction.guild.get_member(target_id) or await interaction.guild.fetch_member(target_id)
            if member is None:
                await interaction.response.send_message("❌ 대상 유저를 서버에서 찾을 수 없습니다.", ephemeral=True)
                return
            ok, why = check_moderation_permissions(
                actor, member, bot_member, action, interaction.guild.owner_id if interaction.guild else None
            )
            if not ok:
                await interaction.response.send_message(f"❌ {why}", ephemeral=True)
                return
        else:
            await interaction.response.send_message(
                "❌ 이 기록은 되돌리기 지원하지 않습니다. (추방은 재초대 필요)", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if action == "ban":
                await interaction.guild.unban(discord.Object(id=target_id), reason=_clean_reason(reason))
            elif action in ("timeout", "removetimeout"):
                assert member is not None
                await member.timeout(None, reason=_clean_reason(reason))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            await interaction.followup.send("❌ 되돌리기 실패: 대상이 없거나 권한이 부족합니다.", ephemeral=True)
            return
        await self._audit(interaction, f"undo:{action}", target_id, f"ID:{target_id}", reason, status="undone")
        await interaction.followup.send(f"✅ 되돌리기 완료: `#{action_id}` → {action}", ephemeral=True)

    @mod.command(name="audit", description="최근 제재/검토 기록을 확인합니다. (관리자)")
    @app_commands.describe(limit="개수 (1~50)")
    @app_commands.guild_only()
    async def audit(self, interaction: discord.Interaction, limit: app_commands.Range[int, 1, 50] = 10):
        if not getattr(interaction.user.guild_permissions, "administrator", False):
            await interaction.response.send_message("❌ 서버 관리자만 확인할 수 있습니다.", ephemeral=True)
            return
        rows = db.list_moderation_actions(interaction.guild.id, limit)
        if not rows:
            await interaction.response.send_message("기록된 제재/검토가 없습니다.", ephemeral=True)
            return
        lines = []
        for row in rows[:20]:
            lines.append(
                f"`#{row['id']}` {row['created_at']} · {row['action']} · <@{row['user_id']}> · "
                f"<@{row['moderator_id']}> · {row['status']}" + (f" · {row['reason'][:80]}" if row["reason"] else "")
            )
        await interaction.response.send_message("🛡 최근 기록:\n" + "\n".join(lines)[:1900], ephemeral=True)

    @mod.command(name="reviews", description="자동 검토 대기 목록을 확인합니다.")
    @app_commands.guild_only()
    async def reviews(self, interaction: discord.Interaction):
        if not getattr(interaction.user.guild_permissions, "moderate_members", False):
            await interaction.response.send_message("❌ 모더레이터 권한이 필요합니다.", ephemeral=True)
            return
        rows = db.list_moderation_reviews(interaction.guild.id, "open", 20)
        if not rows:
            await interaction.response.send_message("검토 대기 중인 항목이 없습니다.", ephemeral=True)
            return
        lines = []
        for row in rows[:20]:
            lines.append(
                f"`#{row['id']}` · {row['rule_code']} ({row['severity']}) · <@{row['user_id']}> · "
                f"<https://discord.com/channels/{row['guild_id']}/{row['channel_id']}/{row['message_id']}>"
                if row["message_id"] and row["channel_id"]
                else f"`#{row['id']}` · {row['rule_code']} ({row['severity']}) · <@{row['user_id']}>"
            )
        await interaction.response.send_message("📋 검토 대기:\n" + "\n".join(lines)[:1900], ephemeral=True)

    @mod.command(name="resolve", description="검토 항목을 오탐/조치 완료로 처리합니다.")
    @app_commands.describe(review_id="검토 번호", note="처리 메모")
    @app_commands.guild_only()
    async def resolve(self, interaction: discord.Interaction, review_id: int, note: str):
        if not getattr(interaction.user.guild_permissions, "moderate_members", False):
            await interaction.response.send_message("❌ 모더레이터 권한이 필요합니다.", ephemeral=True)
            return
        ok = db.resolve_moderation_review(
            review_id, interaction.user.id, note, guild_id=interaction.guild.id
        )
        if not ok:
            await interaction.response.send_message("❌ 검토 항목을 찾을 수 없거나 이미 처리되었습니다.", ephemeral=True)
            return
        await self._audit(interaction, "review:resolve", review_id, "review", note, status="resolved")
        await interaction.response.send_message(f"✅ 검토 `#{review_id}`를 처리했습니다.", ephemeral=True)

    @mod.command(name="warn_review", description="검토 항목을 경고 기록으로 전환하고 닫습니다.")
    @app_commands.describe(review_id="검토 번호", note="사유/메모")
    @app_commands.guild_only()
    async def warn_review(self, interaction: discord.Interaction, review_id: int, note: str):
        if not getattr(interaction.user.guild_permissions, "moderate_members", False):
            await interaction.response.send_message("❌ 모더레이터 권한이 필요합니다.", ephemeral=True)
            return
        rows = db.list_moderation_reviews(interaction.guild.id, "open", 100)
        row = next((r for r in rows if r["id"] == review_id), None)
        if row is None:
            await interaction.response.send_message("❌ 대기 중인 검토 항목을 찾을 수 없습니다.", ephemeral=True)
            return
        action_id = await self._audit(interaction, "warn", row["user_id"], f"review:#{review_id}", note, status="warning")
        db.resolve_moderation_review(
            review_id, interaction.user.id, f"warn 기록 #{action_id}", guild_id=interaction.guild.id
        )
        await interaction.response.send_message(
            f"⚠️ 검토 `#{review_id}`를 경고 `#{action_id}`로 전환하고 닫았습니다.", ephemeral=True
        )

    # ── 자동 검토 기록 (자동 제재 없음) ──
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None or not message.content:
            return
        content = message.content
        try:
            mentions = len(re.findall(r"<@!?&?\d+>|@(?:everyone|here)", content))
            links = len(re.findall(r"https?://", content))
            repeat_count = repeat_count_in_window(
                _recent_repeats,
                (message.guild.id, message.author.id),
                content,
                time.time(),
            )
            violations = detect_rule_violation(
                content,
                repeat_count=repeat_count,
                mention_count=mentions,
                link_count=links,
            )
        except Exception:
            log.exception("Moderation detection failed")
            return
        if not violations:
            return
        key = (message.guild.id, message.author.id)
        now = time.time()
        if now - _last_review_at.get(key, 0) < _REVIEW_COOLDOWN_SECONDS:
            return
        _last_review_at[key] = now
        for violation in violations[:2]:
            try:
                review_id = db.add_moderation_review(
                    guild_id=message.guild.id,
                    user_id=message.author.id,
                    rule_code=violation.rule,
                    severity=violation.severity,
                    excerpt=violation.evidence,
                    message_id=message.id,
                    channel_id=message.channel.id,
                )
                log.warning("Moderation review #%s: %s (%s) for user %s in guild %s",
                            review_id, violation.rule, violation.severity, message.author.id, message.guild.id)
            except Exception:
                log.exception("Failed to save moderation review")


async def setup(bot):
    await bot.add_cog(Moderation(bot))