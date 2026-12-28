import asyncio
import logging
import time

import discord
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
    """대화/도구로 예약된 알람 및 자율 작업을 백그라운드에서 주기적으로 실행한다."""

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
                # 작업 주인 멘션은 살리고, 제목·AI 응답에 섞인 멘션만 무력화한다
                (f"🤖 <@{task_row['user_id']}> " + sanitize_mentions(f"**{task_row['title']}**\n{response_text}"))[:1980],
                allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False),
            )
            await asyncio.to_thread(db.update_agent_task_run, task_row["id"], next_run, response_text[:500], next_status)
        except Exception as err:
            log.warning("Scheduled autonomous task #%s failed: %s", task_row["id"], err)
            await asyncio.to_thread(db.update_agent_task_run, task_row["id"], next_run, f"실패: {err}", next_status)


async def setup(bot):
    await bot.add_cog(Alarms(bot))
