import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import AUTO_TASK_LOOP_ENABLED
from database.database import db
from utils.helpers import sanitize_mentions

log = logging.getLogger(__name__)

_REPEAT_LABEL = {"daily": "매일", "weekly": "매주"}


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
    """저장된 알람 및 예약 자율 작업(Task)을 주기적으로 실행한다."""

    alarm = app_commands.Group(name="alarm", description="예약된 알람을 확인·추가·취소합니다.")
    task = app_commands.Group(name="task", description="Fleta의 자율 예약 작업(브리핑/리서치)을 관리합니다.")

    def __init__(self, bot):
        self.bot = bot
        self._task_busy = False

    async def cog_load(self):
        self.alarm_loop.start()
        if AUTO_TASK_LOOP_ENABLED:
            self.autonomous_task_loop.start()

    async def cog_unload(self):
        self.alarm_loop.cancel()
        self.autonomous_task_loop.cancel()

    @tasks.loop(seconds=20)
    async def alarm_loop(self):
        try:
            await self._fire_due_alarms()
        except Exception:
            log.exception("Alarm loop error")

    @alarm_loop.before_loop
    async def before_alarm_loop(self):
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=60)
    async def autonomous_task_loop(self):
        if self._task_busy:
            return
        self._task_busy = True
        try:
            await self._run_due_agent_tasks()
        except Exception:
            log.exception("Autonomous task loop error")
        finally:
            self._task_busy = False

    @autonomous_task_loop.before_loop
    async def before_autonomous_task_loop(self):
        await self.bot.wait_until_ready()

    @alarm.command(name="list", description="예약된 내 알람 목록을 확인합니다.")
    async def alarm_list(self, interaction: discord.Interaction):
        channel_id = interaction.channel.id if interaction.channel else None
        rows = await asyncio.to_thread(db.get_user_alarms, interaction.user.id, channel_id)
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
        alarm_id = await asyncio.to_thread(
            db.add_alarm,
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

    @alarm.command(name="cancel", description="예약된 알람을 취소합니다. (번호 생략 시 이 채널 알람 전체 취소)")
    @app_commands.describe(alarm_id="취소할 알람 번호 (비워두면 이 채널의 모든 알람 취소)")
    async def alarm_cancel(self, interaction: discord.Interaction, alarm_id: int | None = None):
        if alarm_id is not None:
            if await asyncio.to_thread(db.cancel_alarm_by_id, interaction.user.id, alarm_id):
                await interaction.response.send_message(f"🔕 알람 `#{alarm_id}`을 취소했어요.", ephemeral=True)
            else:
                await interaction.response.send_message(f"알람 `#{alarm_id}`을 찾을 수 없어요.", ephemeral=True)
            return
        channel_id = interaction.channel.id if interaction.channel else None
        count = await asyncio.to_thread(db.cancel_user_alarms, interaction.user.id, channel_id)
        if count:
            await interaction.response.send_message(f"🔕 이 채널의 알람 **{count}개**를 모두 취소했어요!", ephemeral=True)
        else:
            await interaction.response.send_message("😴 이 채널에 취소할 알람이 없어요.", ephemeral=True)

    @alarm_cancel.autocomplete("alarm_id")
    async def alarm_cancel_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        channel_id = interaction.channel.id if interaction.channel else None
        rows = await asyncio.to_thread(db.get_user_alarms, interaction.user.id, channel_id)
        q = (current or "").strip().casefold()
        choices: list[app_commands.Choice[int]] = []
        now = time.time()
        for row in rows[:25]:
            label = f"#{row['id']} {row['note'] or '알람'} ({_format_remaining(row['fire_at'], now)} 후)"
            if q and q not in label.casefold():
                continue
            choices.append(app_commands.Choice(name=label[:100], value=int(row["id"])))
        return choices

    # --- 자율 작업(/task) 관리 ---
    @task.command(name="add", description="Fleta가 주기적으로 검색·요약해서 알려줄 자율 작업을 등록합니다.")
    @app_commands.describe(
        title="작업 이름 (예: 아침 AI 뉴스 브리핑)",
        goal="Fleta에게 맡길 구체적 지시 (예: 오늘 한국 주요 IT AI 뉴스 요약해줘)",
        delay_minutes="첫 실행까지 대기 분 (1 ~ 10080분)",
        repeat="반복 주기",
    )
    @app_commands.choices(repeat=[
        app_commands.Choice(name="1회만 실행", value="none"),
        app_commands.Choice(name="매일 반복", value="daily"),
        app_commands.Choice(name="매주 반복", value="weekly"),
    ])
    async def task_add(
        self,
        interaction: discord.Interaction,
        title: str,
        goal: str,
        delay_minutes: app_commands.Range[int, 1, 10080] = 60,
        repeat: str = "daily",
    ):
        if interaction.channel is None:
            await interaction.response.send_message("이 채널에서는 작업을 등록할 수 없습니다.", ephemeral=True)
            return
        existing = await asyncio.to_thread(db.get_user_agent_tasks, interaction.user.id)
        if len(existing) >= 3:
            await interaction.response.send_message(
                "⚠️ 512MB 호스팅 안정성을 위해 사용자당 활성 자율 작업은 최대 3개까지 등록할 수 있어요.",
                ephemeral=True,
            )
            return
        repeat_seconds = {"daily": 86400, "weekly": 604800}.get(repeat, 0)
        guild_id = interaction.guild.id if interaction.guild else None
        tid = await asyncio.to_thread(
            db.add_agent_task,
            interaction.user.id,
            interaction.channel.id,
            title.strip()[:100],
            goal.strip()[:500],
            time.time() + int(delay_minutes) * 60,
            repeat_seconds,
            guild_id,
        )
        await interaction.response.send_message(
            f"🤖 자율 작업 `#{tid}` (**{title.strip()[:60]}**)을 등록했어요! {delay_minutes}분 뒤에 실행할게요.",
            ephemeral=True,
        )

    @task.command(name="list", description="등록된 내 자율 작업 목록을 봅니다.")
    async def task_list(self, interaction: discord.Interaction):
        rows = await asyncio.to_thread(db.get_user_agent_tasks, interaction.user.id)
        if not rows:
            await interaction.response.send_message("등록된 활성 자율 작업이 없어요.", ephemeral=True)
            return
        now = time.time()
        lines = []
        for r in rows[:10]:
            rep = repeat_label(r["repeat_seconds"] or 0) or "1회"
            lines.append(f"• `#{r['id']}` **{r['title']}** ({rep} · {_format_remaining(r['next_run_at'], now)} 후)\n  └ {r['goal'][:90]}")
        await interaction.response.send_message("\n".join(lines)[:1980], ephemeral=True)

    @task.command(name="cancel", description="등록된 자율 작업을 취소합니다.")
    @app_commands.describe(task_id="취소할 작업 번호")
    async def task_cancel(self, interaction: discord.Interaction, task_id: int):
        ok = await asyncio.to_thread(db.cancel_agent_task, interaction.user.id, task_id)
        if ok:
            await interaction.response.send_message(f"🛑 자율 작업 `#{task_id}`을 취소했어요.", ephemeral=True)
        else:
            await interaction.response.send_message(f"자율 작업 `#{task_id}`을 찾을 수 없어요.", ephemeral=True)

    async def _fire_due_alarms(self):
        now_ts = time.time()
        due_alarms = await asyncio.to_thread(db.get_due_alarms, now_ts)
        for alarm in due_alarms:
            channel = self.bot.get_channel(alarm["channel_id"])
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(alarm["channel_id"])
                except discord.DiscordException:
                    channel = None
            repeat = alarm["repeat_seconds"] or 0

            # 오프라인 복구 시 과거 주기를 한 번에 건너뛰어 도배를 방지
            if repeat > 0:
                next_fire = float(alarm["fire_at"]) + repeat
                while next_fire <= now_ts:
                    next_fire += repeat
                await asyncio.to_thread(db.reschedule_alarm, alarm["id"], next_fire)
            else:
                await asyncio.to_thread(db.delete_alarm, alarm["id"])

            if not isinstance(channel, discord.abc.Messageable):
                log.warning("Alarm channel %s not found, alarm dropped", alarm["channel_id"])
                continue
            note = sanitize_mentions(alarm["note"] or "알람")
            repeat_tag = f" ({repeat_label(repeat)} 반복)" if repeat in (86400, 604800) else ""
            try:
                await channel.send(
                    f"⏰ <@{alarm['user_id']}> 알람 시간이에요! **{note}**{repeat_tag}",
                    allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False),
                )
            except discord.DiscordException:
                log.exception("Failed to send alarm to channel %s", alarm["channel_id"])

    async def _run_due_agent_tasks(self):
        now_ts = time.time()
        due_tasks = await asyncio.to_thread(db.get_due_agent_tasks, now_ts)
        if not due_tasks:
            return
        from services.ai_service import generate_response

        # 512MB RAM 및 무료 API 한도 보호를 위해 틱당 최대 1건만 실행
        task_row = due_tasks[0]
        repeat = int(task_row["repeat_seconds"] or 0)
        if repeat > 0:
            next_run = float(task_row["next_run_at"]) + repeat
            while next_run <= now_ts:
                next_run += repeat
            next_status = "active"
        else:
            next_run = None
            next_status = "completed"

        channel = self.bot.get_channel(task_row["channel_id"])
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(task_row["channel_id"])
            except discord.DiscordException:
                channel = None

        if not isinstance(channel, discord.abc.Messageable):
            await asyncio.to_thread(db.update_agent_task_run, task_row["id"], next_run, "채널 접근 실패", "paused")
            return

        try:
            prompt = f"[예약된 자율 작업 '{task_row['title']}']\n{task_row['goal']}"
            response_text, _ = await generate_response(
                task_row["user_id"],
                task_row["guild_id"],
                prompt,
                channel_id=task_row["channel_id"],
                defer_maintenance=True,
            )
            await channel.send(
                sanitize_mentions(f"🤖 <@{task_row['user_id']}> **{task_row['title']}**\n{response_text}")[:1980],
                allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False),
            )
            await asyncio.to_thread(db.update_agent_task_run, task_row["id"], next_run, response_text[:500], next_status)
        except Exception as err:
            log.warning("Scheduled autonomous task #%s failed: %s", task_row["id"], err)
            await asyncio.to_thread(db.update_agent_task_run, task_row["id"], next_run, f"실패: {err}", next_status)


async def setup(bot):
    await bot.add_cog(Alarms(bot))
