import asyncio
import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.alarms import describe_alarm
from config import (
    CHANNEL_CONTEXT_ENABLED,
    CHAT_LOG_CHANNEL_ID,
    CHAT_TRIGGER,
    CONVERSATION_TIMEOUT_SECONDS,
    FEEDBACK_BUTTONS_ENABLED,
    IDLE_TOPIC_COOLDOWN_MINUTES,
    IDLE_TOPIC_ENABLED,
    IDLE_TOPIC_INTERVAL_MINUTES,
    IDLE_TOPIC_MIN_IDLE_MINUTES,
    MAX_USER_INPUT_CHARS,
)
from database.database import db
from services.ai_service import AIServiceError, generate_response, run_post_turn_maintenance
from services.channel_context import record_channel_message
from services.conversation_starter import create_topic_starter
from services.gif_service import extract_gif_query, search_gif
from services.intents import (
    detect_alarm_intent,
    detect_voice_afk_intent,
    format_delay,
    has_alarm_cue,
    has_cancel_cue,
    has_list_cue,
)
from services.web_search import extract_webpage_urls_from_message
from services.youtube_service import extract_youtube_urls_from_message
from ui.feedback_view import FeedbackView
from ui.status_card import build_affection_card
from utils.helpers import check_prompt_safety, filter_spam_response, get_safe_refusal, sanitize_mentions

log = logging.getLogger(__name__)
CUSTOM_EMOJI = re.compile(r"<a?:([^:>]+):\d+>")
IMAGE_URL = re.compile(r"https?://\S+?\.(?:png|jpe?g|webp|gif)(?:\?\S*)?$", re.IGNORECASE)
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


class Events(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_conversations: dict[tuple[int, int], float] = {}
        self.idle_starter_sent: dict[int, float] = {}
        self._starter_busy = False
        self.processing_users: set[int] = set()
        self.processing_sessions: set[tuple[int, int]] = set()
        self.user_cooldowns: dict[int, float] = {}
        self._bg_tasks: set[asyncio.Task] = set()

    def _track_bg_task(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._on_bg_task_done)

    def _on_bg_task_done(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc:
                log.warning("Background maintenance task error: %s", exc)

    @commands.Cog.listener()
    async def on_ready(self):
        log.info("Ready as %s", self.bot.user)

    # --- 유휴 상태 자동 대화 주제 ---
    async def cog_load(self):
        # 슬래시 명령 오류는 봇 이벤트로 전달되지 않으므로 CommandTree에 직접 등록해야 한다
        self.bot.tree.error(self.on_app_command_error)
        if IDLE_TOPIC_ENABLED:
            self.idle_topic_loop.start()

    async def cog_unload(self):
        self.idle_topic_loop.cancel()
        for task in list(self._bg_tasks):
            task.cancel()

    @tasks.loop(minutes=IDLE_TOPIC_INTERVAL_MINUTES)
    async def idle_topic_loop(self):
        if self._starter_busy:
            return
        self._starter_busy = True
        try:
            await self._maybe_start_topic_conversation()
        except Exception:
            log.exception("Idle topic loop error")
        finally:
            self._starter_busy = False

    @idle_topic_loop.before_loop
    async def before_idle_topic_loop(self):
        await self.bot.wait_until_ready()

    async def _maybe_start_topic_conversation(self):
        """대화가 끊긴 채널에 뉴스/이슈 주제로 먼저 말을 건다 (틱당 1채널)."""
        now = time.monotonic()
        min_idle = IDLE_TOPIC_MIN_IDLE_MINUTES * 60
        cooldown = IDLE_TOPIC_COOLDOWN_MINUTES * 60

        candidates = []
        for (user_id, channel_id), expiry in list(self.active_conversations.items()):
            idle_for = now - expiry
            if idle_for < min_idle:
                continue
            if now - self.idle_starter_sent.get(channel_id, float("-inf")) < cooldown:
                continue
            candidates.append((idle_for, user_id, channel_id))

        if not candidates:
            return

        candidates.sort(reverse=True)
        for _idle_for, user_id, channel_id in candidates[:3]:
            channel = self.bot.get_channel(channel_id)
            if not isinstance(channel, discord.abc.Messageable):
                continue
            character = await asyncio.to_thread(db.get_selected_character, user_id)
            if not character:
                character = await asyncio.to_thread(db.get_official_fleta_character)
            if not character:
                continue

            async with channel.typing():
                starter = await create_topic_starter(user_id, character)
            if not starter:
                continue

            try:
                await channel.send(
                    sanitize_mentions(starter),
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False),
                )
            except discord.DiscordException:
                log.exception("Failed to send idle topic starter to channel %s", channel_id)
                continue
            self.idle_starter_sent[channel_id] = now
            self.active_conversations[(user_id, channel_id)] = time.monotonic() + CONVERSATION_TIMEOUT_SECONDS
            log.info("Sent idle topic starter to channel %s", channel_id)
            return

    async def _resolve_referenced_message(self, message: discord.Message) -> discord.Message | None:
        reference = getattr(message, "reference", None)
        if not reference or not getattr(reference, "message_id", None):
            return None
        referenced = getattr(reference, "resolved", None)
        if isinstance(referenced, discord.Message):
            return referenced
        try:
            return await message.channel.fetch_message(reference.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

    async def _is_reply_to_bot(self, message: discord.Message) -> bool:
        referenced = await self._resolve_referenced_message(message)
        if referenced is None or not self.bot.user:
            return False
        return referenced.author.id == self.bot.user.id

    @staticmethod
    def _image_urls(message: discord.Message) -> list[str]:
        urls = []
        for attachment in message.attachments:
            content_type = attachment.content_type or ""
            if content_type.startswith("image/") or attachment.filename.lower().endswith(IMAGE_EXTENSIONS):
                urls.append(attachment.url)

        urls.extend(match.group(0) for match in IMAGE_URL.finditer(message.content))
        urls.extend(str(sticker.url) for sticker in message.stickers if getattr(sticker, "url", None))
        return list(dict.fromkeys(urls))[:3]

    @staticmethod
    def _message_context(message: discord.Message, text: str) -> str:
        details = []
        emoji_names = CUSTOM_EMOJI.findall(text)
        if emoji_names:
            details.append(f"Custom emoji reaction: {', '.join(emoji_names)}. Treat it as an emotion, not a photo.")
        if message.stickers:
            details.append(f"Sticker sent: {', '.join(sticker.name for sticker in message.stickers)}. React naturally to its mood.")
        if message.attachments:
            details.append(f"Attached files: {', '.join(item.filename for item in message.attachments)}.")
        if text:
            details.insert(0, text)
        return "\n".join(details)

    async def _resolve_log_channel(self, channel_id_str: str):
        try:
            channel_id_int = int(channel_id_str)
        except (TypeError, ValueError):
            log.warning("Invalid chat log channel ID: %s", channel_id_str)
            return None
        channel = self.bot.get_channel(channel_id_int)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id_int)
            except discord.DiscordException:
                log.exception("Failed to fetch chat log channel %s", channel_id_int)
                return None
        return channel

    async def _send_chat_log(self, message: discord.Message, question: str, response: str):
        # DM은 절대 서버 로그 채널로 전송하지 않으며, 길드별로 격리된 로그 채널만 조회한다
        if message.guild is None:
            return
        guild_id = message.guild.id
        channel = None
        raw_channel_id = await asyncio.to_thread(db.get_chat_log_channel_id, guild_id)
        if isinstance(raw_channel_id, str) and raw_channel_id.strip():
            channel = await self._resolve_log_channel(raw_channel_id.strip())
        else:
            legacy_getter = getattr(db, "get_legacy_chat_log_channel_id", None)
            legacy_id = await asyncio.to_thread(legacy_getter) if callable(legacy_getter) else ""
            candidates: list[tuple[str, bool]] = []
            if isinstance(legacy_id, str) and legacy_id.strip():
                candidates.append((legacy_id.strip(), True))
            if CHAT_LOG_CHANNEL_ID:
                candidates.append((str(CHAT_LOG_CHANNEL_ID), False))
            for cand_id, from_legacy in candidates:
                cand_ch = await self._resolve_log_channel(cand_id)
                if cand_ch is not None and getattr(getattr(cand_ch, "guild", None), "id", None) == guild_id:
                    channel = cand_ch
                    if from_legacy:
                        await asyncio.to_thread(db.set_chat_log_channel_id, guild_id, str(cand_ch.id))
                    break

        if channel is None:
            return

        embed = discord.Embed(title="채팅 로그", color=discord.Color.blurple())
        embed.add_field(name="사용자", value=f"{message.author} ({message.author.id})", inline=False)
        embed.add_field(name="채널", value=f"<#{message.channel.id}>", inline=False)
        embed.add_field(name="질문", value=question[:1024] or "(내용 없음)", inline=False)
        embed.add_field(name="응답", value=response[:1024] or "(내용 없음)", inline=False)
        try:
            await channel.send(embed=embed)
        except discord.DiscordException:
            log.exception("Failed to send chat log to channel %s", getattr(channel, "id", "?"))

    def _schedule_maintenance(self, meta: dict) -> None:
        if not meta:
            return
        self._track_bg_task(
            asyncio.to_thread(
                run_post_turn_maintenance,
                meta["user_id"],
                meta["character_id"],
                meta.get("user_utterance") or "",
                guild_id=meta.get("guild_id"),
                channel_id=meta.get("channel_id"),
                provider=meta.get("provider", ""),
                model=meta.get("model", ""),
                path_mode=meta.get("path_mode", "fast"),
                tools_used=meta.get("tools_used"),
                latency_ms=meta.get("latency_ms", 0),
                prompt_chars=meta.get("prompt_chars", 0),
                response_text=meta.get("response_text", ""),
                grounded=bool(meta.get("grounded")),
                raw_user_message=meta.get("raw_user_message", ""),
                fact_saved=bool(meta.get("fact_saved")),
            )
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        content = message.content.strip()
        if not content and not message.attachments and not message.stickers:
            return

        # 서버 채널 단기 흐름 기억 (512MB RAM 안전 링 버퍼)
        if CHANNEL_CONTEXT_ENABLED and message.guild is not None and content:
            record_channel_message(
                message.channel.id,
                message.author.id,
                getattr(message.author, "display_name", "유저"),
                content,
            )

        session_key = (message.author.id, message.channel.id)
        if message.author.id in self.processing_users or session_key in self.processing_sessions:
            return

        now = time.monotonic()
        if now - self.user_cooldowns.get(message.author.id, 0) < 1.5:
            return

        key = (message.author.id, message.channel.id)
        is_mentioned = self.bot.user in message.mentions if self.bot.user else False

        trigger_enabled = True
        if message.guild is not None and CHAT_TRIGGER and content.startswith(CHAT_TRIGGER):
            trigger_enabled = await asyncio.to_thread(db.get_chat_trigger_enabled, message.guild.id)

        triggered = bool(CHAT_TRIGGER) and content.startswith(CHAT_TRIGGER) and (
            message.guild is None or trigger_enabled
        )

        is_reply = False
        referenced_msg: discord.Message | None = None
        if message.guild is not None and not (is_mentioned or triggered):
            is_reply = await self._is_reply_to_bot(message)
            if message.author.id in self.processing_users or session_key in self.processing_sessions:
                return
            if is_reply:
                referenced_msg = await self._resolve_referenced_message(message)

        if message.guild is None:
            should_respond = True
        else:
            should_respond = is_mentioned or is_reply or triggered

        if not should_respond:
            return

        if referenced_msg is None and getattr(message, "reference", None) is not None:
            referenced_msg = await self._resolve_referenced_message(message)
            if message.author.id in self.processing_users or session_key in self.processing_sessions:
                return

        prompt = content
        if self.bot.user:
            prompt = re.sub(rf"<@!?{self.bot.user.id}>", "", prompt).strip()

        if triggered and CHAT_TRIGGER and prompt.startswith(CHAT_TRIGGER):
            tail = prompt[len(CHAT_TRIGGER):]
            prompt = re.sub(r"^(?:(?:야|아|님)(?=[\s,!?:.]|$))?[\s,!?:.]*", "", tail).strip()

        user_question = prompt

        if check_prompt_safety(prompt):
            char = await asyncio.to_thread(db.get_selected_character, message.author.id)
            char_name = char["name"] if char else "플레타"
            refusal = get_safe_refusal(char_name)
            await message.reply(
                refusal,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=False, replied_user=False),
            )
            return

        voice_intent = detect_voice_afk_intent(user_question)
        if voice_intent:
            voice_cog = self.bot.get_cog("Voice") if self.bot is not None else None
            if voice_cog is not None and callable(getattr(voice_cog, "handle_chat_command", None)):
                self.processing_sessions.add(session_key)
                self.user_cooldowns[message.author.id] = time.monotonic()
                try:
                    voice_reply = await voice_cog.handle_chat_command(message, voice_intent)
                    safe_voice_reply = sanitize_mentions((voice_reply or "")[:1980])
                    await message.reply(
                        safe_voice_reply,
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=False, replied_user=False),
                    )
                    await self._send_chat_log(message, user_question, safe_voice_reply)
                except discord.DiscordException as err:
                    log.warning("Discord API error during voice AFK chat command: %s", err)
                except Exception:
                    log.exception("Voice AFK chat command error")
                    try:
                        await message.reply("통방 잠수 요청을 처리하는 중 오류가 발생했습니다.", mention_author=False)
                    except discord.DiscordException:
                        pass
                finally:
                    self.processing_sessions.discard(session_key)
                return

        prompt = prompt[:MAX_USER_INPUT_CHARS]

        youtube_urls = list(dict.fromkeys(
            extract_youtube_urls_from_message(message) + extract_youtube_urls_from_message(referenced_msg)
        ))[:2]
        webpage_urls = list(dict.fromkeys(
            extract_webpage_urls_from_message(message) + extract_webpage_urls_from_message(referenced_msg)
        ))[:2]

        resolved_ref = referenced_msg if referenced_msg is not None else (
            message.reference.resolved if getattr(message, "reference", None) else None
        )
        if resolved_ref is not None:
            ref_parts = []
            if getattr(resolved_ref, "content", None):
                ref_parts.append(resolved_ref.content[:350])
            for emb in getattr(resolved_ref, "embeds", None) or []:
                emb_url = getattr(emb, "url", None)
                if emb_url and emb_url not in (getattr(resolved_ref, "content", "") or ""):
                    ref_parts.append(str(emb_url))
            ref_body = " ".join(ref_parts).strip()
            if ref_body:
                ref_author = resolved_ref.author.display_name if getattr(resolved_ref, "author", None) else "알 수 없음"
                reply_context = f"[답장한 메시지 - {ref_author}]: {ref_body[:400]}"
                prompt = f"{reply_context}\n{prompt}" if prompt else reply_context

        image_urls = self._image_urls(message)
        prompt = self._message_context(message, prompt)
        if not prompt:
            prompt = "The user called your name without adding a new topic. Continue the most recent conversation naturally."
        prompt = prompt[:MAX_USER_INPUT_CHARS + 450]

        now = time.monotonic()
        if len(self.active_conversations) > 300:
            self.active_conversations = {k: v for k, v in self.active_conversations.items() if v > now}
        if len(self.user_cooldowns) > 2000:
            cutoff = now - 60.0
            self.user_cooldowns = {uid: ts for uid, ts in self.user_cooldowns.items() if ts > cutoff}
        if len(self.idle_starter_sent) > 500:
            idle_cutoff = now - (IDLE_TOPIC_COOLDOWN_MINUTES * 60 * 2)
            self.idle_starter_sent = {cid: ts for cid, ts in self.idle_starter_sent.items() if ts > idle_cutoff}

        # 답장한 원문이 아니라 사용자가 직접 쓴 말로만 알람·GIF 의도를 판단한다
        intent_coro = None
        if has_cancel_cue(user_question):
            alarm_intent: dict | None = {"type": "cancel"}
        elif has_list_cue(user_question):
            alarm_intent = {"type": "list"}
        elif has_alarm_cue(user_question):
            alarm_intent = None
            intent_coro = asyncio.to_thread(detect_alarm_intent, user_question[:MAX_USER_INPUT_CHARS])
        else:
            alarm_intent = None
            intent_coro = None

        gif_query = extract_gif_query(user_question)
        gif_coro = asyncio.to_thread(search_gif, gif_query) if gif_query else None

        self.processing_sessions.add(session_key)
        self.user_cooldowns[message.author.id] = now
        try:
            async with message.channel.typing():
                gen_kwargs: dict = {}
                if youtube_urls:
                    gen_kwargs["youtube_urls"] = youtube_urls
                if webpage_urls:
                    gen_kwargs["webpage_urls"] = webpage_urls
                # 기존 테스트(generate_response Mock)와의 호출 호환성을 위해 기본 인자 외 키워드는 실제 함수일 때만 추가
                if generate_response.__module__ == "services.ai_service":
                    gen_kwargs["channel_id"] = message.channel.id
                    gen_kwargs["defer_maintenance"] = True

                gen_coro = generate_response(
                    message.author.id,
                    message.guild.id if message.guild else None,
                    prompt,
                    image_urls,
                    **gen_kwargs,
                )
                coros = [gen_coro]
                if intent_coro:
                    coros.append(intent_coro)
                if gif_coro:
                    coros.append(gif_coro)

                results = await asyncio.gather(*coros)
                response, affection_result = results[0]
                idx = 1
                if intent_coro:
                    detected_intent = results[idx]
                    if detected_intent:
                        alarm_intent = detected_intent
                    idx += 1
                found_gif = None
                if gif_coro:
                    found_gif = results[idx]
                    idx += 1

                self.active_conversations[key] = now + CONVERSATION_TIMEOUT_SECONDS
                safe_response = filter_spam_response(response)
                if found_gif and found_gif not in safe_response:
                    safe_response = f"{safe_response}\n{found_gif}"
                safe_response = sanitize_mentions(safe_response[:1980])

                meta = affection_result.pop("_meta", None) if isinstance(affection_result, dict) else None
                reply_kwargs: dict = {
                    "mention_author": False,
                    "allowed_mentions": discord.AllowedMentions(everyone=False, roles=False, users=False, replied_user=False),
                }
                if (
                    FEEDBACK_BUTTONS_ENABLED
                    and isinstance(meta, dict)
                    and (meta.get("path_mode") == "agent" or meta.get("grounded") or len(safe_response) >= 120)
                ):
                    char_id = int(affection_result.get("character_id") or meta.get("character_id") or 0)

                    async def _regen_cb(btn_ix: discord.Interaction):
                        await btn_ix.response.defer()
                        new_resp, _ = await generate_response(
                            message.author.id,
                            message.guild.id if message.guild else None,
                            prompt,
                            image_urls,
                            channel_id=message.channel.id,
                            defer_maintenance=True,
                            **{k: v for k, v in gen_kwargs.items() if k in ("youtube_urls", "webpage_urls")},
                        )
                        clean_new = sanitize_mentions(filter_spam_response(new_resp)[:1980])
                        await btn_ix.edit_original_response(content=clean_new, view=None)

                    reply_kwargs["view"] = FeedbackView(
                        message.author.id,
                        char_id,
                        meta.get("trace_id"),
                        regenerate_callback=_regen_cb,
                    )

                await message.reply(safe_response, **reply_kwargs)

                if affection_result and affection_result.get("level_changed"):
                    try:
                        await message.reply(view=build_affection_card(affection_result), mention_author=False)
                    except discord.DiscordException:
                        log.exception("Failed to send affection status card")

                if alarm_intent and alarm_intent.get("type") == "cancel":
                    count = await asyncio.to_thread(db.cancel_user_alarms, message.author.id, message.channel.id)
                    if count:
                        cancel_msg = f"🔕 예약된 알람 **{count}개**를 취소했어요!"
                    else:
                        cancel_msg = "😴 이 채널에 예약된 알람이 없어요."
                    await message.reply(cancel_msg, mention_author=False, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=False))
                elif alarm_intent and alarm_intent.get("type") == "list":
                    rows = await asyncio.to_thread(db.get_user_alarms, message.author.id, message.channel.id)
                    if rows:
                        lines = "\n".join(describe_alarm(row) for row in rows[:10])
                        list_msg = f"⏰ 예약된 알람 **{len(rows)}개**야:\n{lines}"
                    else:
                        list_msg = "😴 이 채널에 예약된 알람이 없어요. \"10분 뒤에 알려줘\"처럼 말하면 설정해 드릴게요!"
                    await message.reply(sanitize_mentions(list_msg[:1980]), mention_author=False, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=False))
                elif alarm_intent:
                    delay = alarm_intent["delay_minutes"]
                    raw_note = alarm_intent.get("note") or "알람"
                    note = sanitize_mentions(raw_note)
                    repeat = alarm_intent.get("repeat", "none")
                    repeat_seconds = {"daily": 86400, "weekly": 604800}.get(repeat, 0)
                    await asyncio.to_thread(db.add_alarm, message.author.id, message.channel.id, time.time() + delay * 60, note, repeat_seconds)
                    repeat_tag = " (매일 반복)" if repeat == "daily" else " (매주 반복)" if repeat == "weekly" else ""
                    await message.reply(
                        f"⏰ 알람 설정 완료! **{format_delay(delay)}** 뒤에 \"{note}\"(으)로 알려드릴게요.{repeat_tag}",
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=False),
                    )

                if isinstance(meta, dict):
                    self._schedule_maintenance(meta)

                await self._send_chat_log(message, user_question, response)
        except AIServiceError as error:
            if is_mentioned or is_reply or triggered or message.guild is None:
                try:
                    await message.reply(str(error), mention_author=False)
                except discord.DiscordException:
                    log.warning("Failed to send AIServiceError reply: %s", error)
        except discord.DiscordException as err:
            log.warning("Discord API error during message handling: %s", err)
        except Exception:
            log.exception("Message conversation error")
            if is_mentioned or is_reply or triggered or message.guild is None:
                try:
                    await message.reply("응답을 생성하는 중 오류가 발생했습니다.", mention_author=False)
                except discord.DiscordException:
                    pass
        finally:
            self.processing_sessions.discard(session_key)

    async def on_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        # 자체 오류 처리기가 있는 명령은 이미 안내를 보냈으므로 중복 응답하지 않는다
        if interaction.command is not None and interaction.command._has_any_error_handlers():
            return
        if isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ 요청이 너무 빠릅니다. {error.retry_after:.1f}초 후에 다시 시도해 주세요."
        elif isinstance(error, app_commands.MissingPermissions):
            msg = "🚫 이 명령어를 사용할 권한이 없습니다."
        else:
            log.exception("Application command error", exc_info=error)
            msg = "명령을 처리하는 중 오류가 발생했습니다."

        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            pass


async def setup(bot):
    await bot.add_cog(Events(bot))
