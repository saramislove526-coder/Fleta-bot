import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from database.database import db
from utils.helpers import sanitize_mentions

log = logging.getLogger(__name__)

_REPEAT_LABEL = {"daily": "매일", "weekly": "매주"}
_ALARM_MAX_ATTEMPTS = 3
_ALARM_RETRY_SECONDS = 60


def repeat_label(repeat_seconds: int) -> str:
    """반복 주기를 사람이 읽을 라벨로 변환 (86400=매일, 604800=매주, 그 외=빈 문자열)."""
    if repeat_seconds == 86400:
        return "매일"
    if repeat_seconds == 604800:
        return "매주"
    return ""


def _format_remaining(fire_at: float, now: float) -> str:
    seconds = max(1, int(fire_at - now))
    if seconds < 60:
        return f"{seconds}초"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}분"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}시간 {mins}분" if mins else f"{hours}시간"
    days, hours = divmod(hours, 24)
    return f"{days}일 {hours}시간" if hours else f"{days}일"


def describe_alarm(alarm) -> str:
    """알람 한 건을 '• `#3` **메모** — 3시간 20분 후 · 매일 반복' 형태로 요약."""
    now = time.time()
    repeat = alarm["repeat_seconds"] or 0
    repeat_tag = f" · {repeat_label(repeat)} 반복" if repeat in (86400, 604800) else ""
    alarm_id = alarm["id"] if "id" in alarm.keys() else None
    id_tag = f"`#{alarm_id}` " if alarm_id is not None else ""
    return f"• {id_tag}**{alarm['note'] or '알람'}** — {_format_remaining(alarm['fire_at'], now)} 후{repeat_tag}"


class Alarms(commands.Cog):
    """저장된 알람을 주기적으로 확인해 시간이 되면 유저를 멘션하며 알려준다."""

    alarm = app_commands.Group(name="alarm", description="예약된 알람을 확인·추가·취소합니다.")

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.alarm_loop.start()

    async def cog_unload(self):
        self.alarm_loop.cancel()

    @tasks.loop(seconds=20)
    async def alarm_loop(self):
        try:
            await self._fire_due_alarms()
        except Exception:
            log.exception("Alarm loop error")

    @alarm_loop.before_loop
    async def before_alarm_loop(self):
        await self.bot.wait_until_ready()

    @alarm.command(name="list", description="예약된 내 알람 목록을 확인합니다.")
    async def alarm_list(self, interaction: discord.Interaction):
        channel_id = interaction.channel.id if interaction.channel else None
        rows = db.get_user_alarms(interaction.user.id, channel_id)
        if not rows:
            await interaction.response.send_message(
                "😴 이 채널에 예약된 알람이 없어요. `/alarm add` 또는 `\"10분 뒤에 알려줘\"`로 설정할 수 있어요.",
                ephemeral=True,
            )
            return
        lines = "\n".join(describe_alarm(row) for row in rows[:15])
        await interaction.response.send_message(
            sanitize_mentions(f"⏰ 예약된 알람 **{len(rows)}개**:\n{lines}")[:1980],
            ephemeral=True,
        )

    @alarm.command(name="add", description="새 알람을 예약합니다.")
    @app_commands.describe(
        minutes="몇 분 뒤에 알릴까요? (1 ~ 10080분)",
        note="알람 메모 내용",
        repeat="반복 주기 (선택)",
    )
    @app_commands.choices(repeat=[
        app_commands.Choice(name="반복 없음 (1회)", value="none"),
        app_commands.Choice(name="매일 반복", value="daily"),
        app_commands.Choice(name="매주 반복", value="weekly"),
    ])
    async def alarm_add(
        self,
        interaction: discord.Interaction,
        minutes: app_commands.Range[int, 1, 10080],
        note: str = "알람",
        repeat: str = "none",
    ):
        if interaction.channel is None:
            await interaction.response.send_message("이 채널에서는 알람을 설정할 수 없습니다.", ephemeral=True)
            return
        clean_note = sanitize_mentions(" ".join((note or "알람").split())[:100]) or "알람"
        repeat_seconds = {"daily": 86400, "weekly": 604800}.get(repeat, 0)
        alarm_id = db.add_alarm(
            interaction.user.id,
            interaction.channel.id,
            time.time() + int(minutes) * 60,
            clean_note,
            repeat_seconds,
        )
        from services.intents import format_delay
        repeat_tag = f" ({repeat_label(repeat_seconds)} 반복)" if repeat_seconds else ""
        await interaction.response.send_message(
            f"⏰ 알람 `#{alarm_id}` 설정 완료! **{format_delay(int(minutes))}** 뒤에 \"{clean_note}\"(으)로 알려드릴게요.{repeat_tag}",
            ephemeral=True,
        )

    @alarm.command(name="update", description="예약된 알람의 시간/메모/반복을 수정합니다.")
    @app_commands.describe(
        alarm_id="알람 번호 (/alarm list에서 확인)",
        minutes="새 시각 (분 단위, 생략 시 유지)",
        note="새 메모 (생략 시 유지)",
        repeat="새 반복 주기",
    )
    @app_commands.choices(repeat=[
        app_commands.Choice(name="반복 없음 (1회)", value="none"),
        app_commands.Choice(name="매일 반복", value="daily"),
        app_commands.Choice(name="매주 반복", value="weekly"),
    ])
    async def alarm_update(
        self,
        interaction: discord.Interaction,
        alarm_id: int,
        minutes: app_commands.Range[int, 1, 10080] | None = None,
        note: str | None = None,
        repeat: str | None = None,
    ):
        from services.intents import format_delay

        row = db.get_alarm(alarm_id, interaction.user.id)
        if row is None:
            await interaction.response.send_message(
                "❌ 해당 번호의 내 알람을 찾을 수 없습니다. `/alarm list`로 확인해 주세요.", ephemeral=True
            )
            return
        new_fire = time.time() + int(minutes) * 60 if minutes is not None else row["fire_at"]
        if new_fire <= time.time():
            await interaction.response.send_message("❌ 새 시각은 현재 이후여야 합니다.", ephemeral=True)
            return
        if note is not None:
            clean_note = sanitize_mentions(" ".join((note or "알람").split())[:100]) or "알람"
        else:
            clean_note = row["note"]
        if repeat is None:
            effective_repeat = row["repeat_seconds"] or 0
        else:
            effective_repeat = {"daily": 86400, "weekly": 604800}.get(repeat, 0)
        updated = db.update_alarm(
            alarm_id, interaction.user.id, new_fire, clean_note,
            effective_repeat if repeat is not None else None,
        )
        if not updated:
            await interaction.response.send_message(
                "❌ 알람을 수정하지 못했습니다. (이미 지났거나 저장 오류가 있습니다)", ephemeral=True
            )
            return
        repeat_tag = f" ({repeat_label(effective_repeat)} 반복)" if effective_repeat else ""
        await interaction.response.send_message(
            f"✅ 알람 `#{alarm_id}` 수정 완료! **{format_delay(int(minutes)) if minutes is not None else _format_remaining(row['fire_at'], time.time())}** 뒤로"
            f" \"{clean_note}\"(으)로 알려줍니다.{repeat_tag}",
            ephemeral=True,
        )

    @alarm.command(name="cancel", description="예약된 알람을 취소합니다. (번호 생략 시 이 채널 알람 전체 취소)")
    @app_commands.describe(alarm_id="취소할 알람 번호 (비워두면 이 채널의 모든 알람 취소)")
    async def alarm_cancel(self, interaction: discord.Interaction, alarm_id: int | None = None):
        if alarm_id is not None:
            if db.cancel_alarm_by_id(interaction.user.id, alarm_id):
                await interaction.response.send_message(f"🔕 알람 `#{alarm_id}`을 취소했어요.", ephemeral=True)
            else:
                await interaction.response.send_message(f"알람 `#{alarm_id}`을 찾을 수 없어요.", ephemeral=True)
            return
        channel_id = interaction.channel.id if interaction.channel else None
        count = db.cancel_user_alarms(interaction.user.id, channel_id)
        if count:
            await interaction.response.send_message(f"🔕 이 채널의 알람 **{count}개**를 모두 취소했어요!", ephemeral=True)
        else:
            await interaction.response.send_message("😴 이 채널에 취소할 알람이 없어요.", ephemeral=True)

    @alarm_cancel.autocomplete("alarm_id")
    async def alarm_cancel_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        channel_id = interaction.channel.id if interaction.channel else None
        rows = db.get_user_alarms(interaction.user.id, channel_id)
        q = (current or "").strip().casefold()
        choices: list[app_commands.Choice[int]] = []
        now = time.time()
        for row in rows[:25]:
            label = f"#{row['id']} {row['note'] or '알람'} ({_format_remaining(row['fire_at'], now)} 후)"
            if q and q not in label.casefold():
                continue
            choices.append(app_commands.Choice(name=label[:100], value=int(row["id"])))
        return choices

    async def _fire_due_alarms(self):
        for alarm in db.get_due_alarms(time.time()):
            channel = self.bot.get_channel(alarm["channel_id"])
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(alarm["channel_id"])
                except discord.DiscordException:
                    channel = None
            repeat = alarm["repeat_seconds"] or 0
            note = sanitize_mentions(alarm["note"] or "알람")
            repeat_tag = f" ({repeat_label(repeat)} 반복)" if repeat in (86400, 604800) else ""

            async def fail(reason: str) -> None:
                attempts = db.bump_alarm_attempt(alarm["id"], reason)
                if attempts >= _ALARM_MAX_ATTEMPTS:
                    db.delete_alarm(alarm["id"])
                    log.error(
                        "Alarm #%s dropped after %s attempts in channel %s: %s",
                        alarm["id"], attempts, alarm["channel_id"], reason,
                    )
                else:
                    db.reschedule_alarm(alarm["id"], time.time() + _ALARM_RETRY_SECONDS)
                    log.warning(
                        "Alarm #%s send failed (attempt %s/%s); retrying in %ss",
                        alarm["id"], attempts, _ALARM_MAX_ATTEMPTS, _ALARM_RETRY_SECONDS,
                    )

            # 전송 성공 후에만 재예약/삭제한다. 실패 시 최대 3회 재시도.
            if not isinstance(channel, discord.abc.Messageable):
                await fail("channel not found")
                continue
            try:
                await channel.send(
                    f"⏰ <@{alarm['user_id']}> 알람 시간이에요! **{note}**{repeat_tag}",
                    allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False),
                )
            except discord.DiscordException as err:
                log.exception("Failed to send alarm to channel %s", alarm["channel_id"])
                await fail(f"send: {type(err).__name__}: {err}")
                continue
            db.reset_alarm_attempts(alarm["id"])
            if repeat > 0:
                db.reschedule_alarm(alarm["id"], alarm["fire_at"] + repeat)
            else:
                db.delete_alarm(alarm["id"])


async def setup(bot):
    await bot.add_cog(Alarms(bot))
