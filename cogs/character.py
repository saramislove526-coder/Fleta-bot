import asyncio
import logging
import os
import re
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands

from config import MAX_CHARACTER_NAME_LENGTH, PUBLIC_CHARACTER_CHANNEL_ID
from database.database import db
from services.affection import AffectionService
from services.mood import MoodService
from ui.character_modal import CharacterModal
from ui.character_view import CharacterView
from utils.embeds import affection_bar
from utils.helpers import check_character_safety, sanitize_character_field

log = logging.getLogger(__name__)


def _is_valid_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except (ValueError, TypeError):
        return False


class PublicCharacterSelectView(discord.ui.View):
    def __init__(self, character_id: int):
        super().__init__(timeout=None)
        self.character_id = character_id
        self.select_character.custom_id = f"public_character_select:{character_id}"

    @discord.ui.button(label="이 캐릭터 선택", style=discord.ButtonStyle.primary)
    async def select_character(self, interaction: discord.Interaction, button: discord.ui.Button):
        character = await asyncio.to_thread(db.get_character, self.character_id)
        if not character:
            await interaction.response.send_message("죄송합니다. 이 캐릭터를 찾을 수 없습니다.", ephemeral=True)
            return

        await asyncio.to_thread(db.set_selected_character, interaction.user.id, self.character_id)
        await interaction.response.send_message(
            f"✅ **{character['name']}** 캐릭터를 선택했습니다. 이제 일반 채팅으로 대화하세요.",
            ephemeral=True,
        )


class Character(commands.Cog):
    character = app_commands.Group(name="character", description="내 캐릭터를 관리합니다.")

    def __init__(self, bot):
        self.bot = bot
        self._runtime_public_channel_id: int | None = None
        self._views_registered = False

    @commands.Cog.listener()
    async def on_ready(self):
        if self._views_registered:
            return
        try:
            rows = await asyncio.to_thread(db.get_public_characters_with_threads)
            for row in rows:
                self.bot.add_view(PublicCharacterSelectView(row["id"]))
            self._views_registered = True
        except Exception:
            log.exception("Failed to re-register persistent public character views")

    def _get_public_character_channel_id(self, guild_id: int | None = None) -> int:
        if self._runtime_public_channel_id is not None:
            return self._runtime_public_channel_id

        db_channel_id = db.get_public_character_channel_id(guild_id)
        if db_channel_id:
            try:
                return int(db_channel_id)
            except ValueError:
                pass

        try:
            env_channel_id = int(os.getenv("PUBLIC_CHARACTER_CHANNEL_ID", "0"))
            if env_channel_id:
                return env_channel_id
        except ValueError:
            pass

        return PUBLIC_CHARACTER_CHANNEL_ID

    async def _announce_public_character(self, interaction: discord.Interaction, character):
        guild_id = getattr(getattr(interaction, "guild", None), "id", None)
        channel_id_val = await asyncio.to_thread(self._get_public_character_channel_id, guild_id)
        if not channel_id_val:
            log.warning("Public character channel ID is not configured; aborting announce")
            return
        channel = self.bot.get_channel(channel_id_val)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id_val)
            except discord.DiscordException as exc:
                log.exception("Failed to fetch channel %s: %s", channel_id_val, exc)
                return
        if channel is None:
            return

        embed = discord.Embed(
            title=f"🌟 새 공개 캐릭터: {character['name']}",
            description=character["description"] or "소개 없음",
            color=discord.Color.green(),
        )
        if character["avatar"] and _is_valid_http_url(character["avatar"]):
            embed.set_thumbnail(url=character["avatar"])
        embed.add_field(name="성격", value=character["personality"] or "없음", inline=True)
        embed.add_field(name="말투", value=character["speech"] or "없음", inline=True)
        embed.add_field(name="세계관", value=character["world"] or "없음", inline=False)
        embed.set_footer(text=f"작성자: {interaction.user.display_name} ({interaction.user.id})")
        view = PublicCharacterSelectView(character["id"])
        embed.add_field(name="선택 방법", value="아래 버튼을 눌러 캐릭터를 선택할 수 있습니다.", inline=False)

        posted = False
        try:
            if isinstance(channel, discord.ForumChannel) or hasattr(channel, "create_post"):
                try:
                    thread_with_message = await channel.create_thread(
                        name=character["name"], embed=embed, view=view
                    )
                    thread = getattr(thread_with_message, "thread", thread_with_message)
                    if hasattr(thread, "id"):
                        await asyncio.to_thread(db.set_character_thread, character["id"], thread.id)
                    posted = True
                except Exception:
                    try:
                        post_result = await channel.create_post(
                            name=character["name"], embed=embed, view=view
                        )
                        thread = getattr(post_result, "thread", post_result)
                        if hasattr(thread, "id"):
                            await asyncio.to_thread(db.set_character_thread, character["id"], thread.id)
                        posted = True
                    except Exception:
                        pass

            if not posted and hasattr(channel, "create_thread"):
                try:
                    result = await channel.create_thread(name=character["name"])
                    thread = getattr(result, "thread", result)
                    if hasattr(thread, "send"):
                        await thread.send(embed=embed, view=view)
                        await asyncio.to_thread(db.set_character_thread, character["id"], thread.id)
                        posted = True
                    elif hasattr(result, "send"):
                        await result.send(embed=embed, view=view)
                        await asyncio.to_thread(db.set_character_thread, character["id"], result.id)
                        posted = True
                except Exception:
                    pass
        except Exception:
            posted = False

        if not posted and hasattr(channel, "send"):
            try:
                msg = await channel.send(embed=embed, view=view)
                if hasattr(msg, "create_thread"):
                    try:
                        thread = await msg.create_thread(name=character["name"])
                        await asyncio.to_thread(db.set_character_thread, character["id"], thread.id)
                    except Exception:
                        pass
                posted = True
            except Exception:
                log.exception("Failed to post public character to channel %s", channel_id_val)

        if not posted:
            try:
                await interaction.followup.send(
                    "공개 캐릭터 게시에 실패했습니다. 봇에게 해당 채널에 쓰기 권한이 있는지, 채널 ID가 올바른지 확인해 주세요.",
                    ephemeral=True,
                )
            except Exception:
                pass

    @character.command(name="create", description="새 캐릭터를 만듭니다.")
    @app_commands.describe(
        name="캐릭터 이름",
        description="간단한 소개",
        personality="성격",
        speech="말투",
        world="세계관",
        avatar="캐릭터 대표 이미지 URL",
        public="다른 사용자가 선택할 수 있게 공개할까요?",
        dialogue_examples="대화 말투 예시 (선택)",
        honorific_policy="존댓말/반말 고정 정책 (선택)",
    )
    @app_commands.choices(honorific_policy=[
        app_commands.Choice(name="자동 (유저 톤 맞춤)", value="auto"),
        app_commands.Choice(name="반말 고정", value="banmal"),
        app_commands.Choice(name="존댓말 고정", value="jondaetmal"),
    ])
    async def create(
        self,
        interaction,
        name: str,
        description: str,
        personality: str = "",
        speech: str = "",
        world: str = "",
        avatar: str = "",
        public: bool = True,
        dialogue_examples: str = "",
        honorific_policy: str = "auto",
    ):
        name = name.strip()
        if not name or len(name) > MAX_CHARACTER_NAME_LENGTH:
            await interaction.response.send_message(f"이름은 1~{MAX_CHARACTER_NAME_LENGTH}자로 입력해 주세요.", ephemeral=True)
            return
        if await asyncio.to_thread(db.get_character_by_name, interaction.user.id, name):
            await interaction.response.send_message("같은 이름의 캐릭터가 이미 있습니다.", ephemeral=True)
            return

        for field_name, field_val in [
            ("이름", name),
            ("소개", description),
            ("성격", personality),
            ("말투", speech),
            ("세계관", world),
            ("대화 예시", dialogue_examples),
        ]:
            if error_msg := check_character_safety(field_val):
                await interaction.response.send_message(
                    f"🚫 캐릭터 {field_name}에 {error_msg} 건전한 설정을 입력해 주세요.", ephemeral=True
                )
                return

        name = sanitize_character_field(name)
        description = sanitize_character_field(description)
        personality = sanitize_character_field(personality)
        speech = sanitize_character_field(speech)
        world = sanitize_character_field(world)
        dialogue_examples = sanitize_character_field(dialogue_examples)[:1200]
        if honorific_policy not in ("auto", "banmal", "jondaetmal"):
            honorific_policy = "auto"

        avatar_url = avatar.strip()
        if avatar_url and not _is_valid_http_url(avatar_url):
            await interaction.response.send_message(
                "아바타 URL은 `http://` 또는 `https://`로 시작하는 올바른 이미지 주소여야 합니다.",
                ephemeral=True,
            )
            return

        character_id = await asyncio.to_thread(
            db.create_character,
            interaction.user.id,
            name,
            description[:500],
            personality[:500],
            speech[:500],
            world[:500],
            avatar_url,
            1 if public else 0,
            dialogue_examples,
            honorific_policy,
        )
        visibility = "공개" if public else "비공개"

        embed = discord.Embed(
            title=f"✨ 새 캐릭터 **{name}** 생성 완료! ({visibility})",
            description=f"**소개**: {description[:300] or '소개 없음'}\n**성격**: {personality[:200] or '미설정'}",
            color=discord.Color.green(),
        )
        if avatar_url:
            embed.set_thumbnail(url=avatar_url)
        embed.set_footer(text="`/character select` 명령어로 이 캐릭터를 선택하면 바로 대화할 수 있습니다.")
        await interaction.response.send_message(embed=embed)

        if public:
            guild_id = getattr(getattr(interaction, "guild", None), "id", None)
            channel_id_val = await asyncio.to_thread(self._get_public_character_channel_id, guild_id)
            if channel_id_val:
                character = await asyncio.to_thread(db.get_character, character_id)
                try:
                    await self._announce_public_character(interaction, character)
                except Exception:
                    log.exception("Failed to announce public character %s", name)

    async def _handle_public_character_selection(self, interaction: discord.Interaction, character_id: int):
        character = await asyncio.to_thread(db.get_character, character_id)
        if not character:
            await interaction.response.send_message("해당 캐릭터를 찾을 수 없습니다.", ephemeral=True)
            return

        await asyncio.to_thread(db.set_selected_character, interaction.user.id, character_id)
        await interaction.response.send_message(
            f"✅ **{character['name']}** 캐릭터를 선택했습니다. 이제 일반 채팅으로 대화하세요.",
            ephemeral=True,
        )

    async def _apply_character_updates(
        self,
        interaction: discord.Interaction,
        character,
        *,
        new_name: str | None = None,
        description: str | None = None,
        personality: str | None = None,
        speech: str | None = None,
        world: str | None = None,
        avatar: str | None = None,
        public: bool | None = None,
        dialogue_examples: str | None = None,
        honorific_policy: str | None = None,
    ):
        updates: dict[str, object] = {}
        fields_to_check: list[tuple[str, str]] = []

        if new_name is not None:
            cleaned_name = new_name.strip()
            if not cleaned_name or len(cleaned_name) > MAX_CHARACTER_NAME_LENGTH:
                await interaction.response.send_message(
                    f"이름은 1~{MAX_CHARACTER_NAME_LENGTH}자로 입력해 주세요.", ephemeral=True
                )
                return
            if cleaned_name.casefold() != (character["name"] or "").casefold():
                if await asyncio.to_thread(db.get_character_by_name, interaction.user.id, cleaned_name):
                    await interaction.response.send_message("같은 이름의 캐릭터가 이미 있습니다.", ephemeral=True)
                    return
            fields_to_check.append(("이름", cleaned_name))
            updates["name"] = cleaned_name

        for label, key, raw_val in (
            ("소개", "description", description),
            ("성격", "personality", personality),
            ("말투", "speech", speech),
            ("세계관", "world", world),
            ("대화 예시", "dialogue_examples", dialogue_examples),
        ):
            if raw_val is not None:
                fields_to_check.append((label, raw_val))
                updates[key] = raw_val

        for field_name, field_val in fields_to_check:
            if error_msg := check_character_safety(field_val):
                await interaction.response.send_message(
                    f"🚫 캐릭터 {field_name}에 {error_msg} 건전한 설정을 입력해 주세요.", ephemeral=True
                )
                return

        if "name" in updates:
            updates["name"] = sanitize_character_field(str(updates["name"]))[:MAX_CHARACTER_NAME_LENGTH]
        for key in ("description", "personality", "speech", "world"):
            if key in updates:
                updates[key] = sanitize_character_field(str(updates[key]))[:500]
        if "dialogue_examples" in updates:
            updates["dialogue_examples"] = sanitize_character_field(str(updates["dialogue_examples"]))[:1200]
        if honorific_policy is not None and honorific_policy in ("auto", "banmal", "jondaetmal"):
            updates["honorific_policy"] = honorific_policy

        if avatar is not None:
            avatar_url = avatar.strip()
            if avatar_url.lower() in ("", "none", "없음"):
                updates["avatar"] = ""
            elif not _is_valid_http_url(avatar_url):
                await interaction.response.send_message(
                    "아바타 URL은 `http://` 또는 `https://`로 시작하는 올바른 이미지 주소여야 합니다.",
                    ephemeral=True,
                )
                return
            else:
                updates["avatar"] = avatar_url

        if public is not None:
            updates["is_public"] = 1 if public else 0

        if not updates:
            await interaction.response.send_message("변경할 내용이 없습니다.", ephemeral=True)
            return

        if not await asyncio.to_thread(db.update_character, interaction.user.id, character["id"], **updates):
            await interaction.response.send_message("캐릭터 정보를 수정하지 못했습니다.", ephemeral=True)
            return

        updated = await asyncio.to_thread(db.get_character, character["id"])
        embed = discord.Embed(
            title=f"✏️ **{updated['name']}** 프로필 수정 완료",
            description=f"**소개**: {updated['description'] or '소개 없음'}",
            color=discord.Color.blurple(),
        )
        if updated["avatar"] and _is_valid_http_url(updated["avatar"]):
            embed.set_thumbnail(url=updated["avatar"])
        embed.add_field(name="성격", value=updated["personality"] or "없음", inline=True)
        embed.add_field(name="말투", value=updated["speech"] or "없음", inline=True)
        embed.add_field(name="세계관", value=updated["world"] or "없음", inline=False)
        embed.add_field(name="공개 여부", value="공개" if updated["is_public"] else "비공개", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @character.command(name="edit", description="내 캐릭터의 프로필을 수정합니다. (옵션 생략 시 수정 창 열기)")
    @app_commands.describe(
        target_name="수정할 내 캐릭터 이름",
        new_name="새 이름 (선택)",
        description="새 소개 (선택)",
        personality="새 성격 (선택)",
        speech="새 말투 (선택)",
        world="새 세계관 (선택)",
        avatar="새 아바타 URL (비우려면 '없음', 선택)",
        public="공개 여부 변경 (선택)",
        dialogue_examples="새 대화 예시 (선택)",
        honorific_policy="존댓말/반말 고정 정책 (선택)",
    )
    @app_commands.choices(honorific_policy=[
        app_commands.Choice(name="자동 (유저 톤 맞춤)", value="auto"),
        app_commands.Choice(name="반말 고정", value="banmal"),
        app_commands.Choice(name="존댓말 고정", value="jondaetmal"),
    ])
    async def edit(
        self,
        interaction: discord.Interaction,
        target_name: str,
        new_name: str | None = None,
        description: str | None = None,
        personality: str | None = None,
        speech: str | None = None,
        world: str | None = None,
        avatar: str | None = None,
        public: bool | None = None,
        dialogue_examples: str | None = None,
        honorific_policy: str | None = None,
    ):
        character = await asyncio.to_thread(db.get_character_by_name, interaction.user.id, target_name.strip())
        if not character:
            await interaction.response.send_message("내가 만든 해당 이름의 캐릭터를 찾을 수 없습니다.", ephemeral=True)
            return

        if all(
            v is None
            for v in (new_name, description, personality, speech, world, avatar, public, dialogue_examples, honorific_policy)
        ):
            async def _on_modal_submit(modal_interaction, m_name, m_desc, m_personality, m_speech, m_world):
                await self._apply_character_updates(
                    modal_interaction,
                    character,
                    new_name=m_name,
                    description=m_desc,
                    personality=m_personality,
                    speech=m_speech,
                    world=m_world,
                )

            modal = CharacterModal(
                _on_modal_submit,
                initial=dict(character),
                title=f"캐릭터 수정: {character['name'][:28]}",
            )
            await interaction.response.send_modal(modal)
            return

        await self._apply_character_updates(
            interaction,
            character,
            new_name=new_name,
            description=description,
            personality=personality,
            speech=speech,
            world=world,
            avatar=avatar,
            public=public,
            dialogue_examples=dialogue_examples,
            honorific_policy=honorific_policy,
        )

    @character.command(name="list", description="내 캐릭터 목록을 봅니다.")
    async def list_characters(self, interaction):
        characters = await asyncio.to_thread(db.get_user_characters, interaction.user.id)
        if not characters:
            await interaction.response.send_message("아직 만든 캐릭터가 없습니다. `/character create`로 먼저 만들어 주세요.", ephemeral=True)
            return
        total_count = len(characters)

        def _build_embed(page_items, page, total_pages):
            suffix = f" ({page + 1}/{total_pages}페이지)" if total_pages > 1 else ""
            embed = discord.Embed(title=f"🎭 내 캐릭터 ({total_count}개){suffix}", color=discord.Color.blurple())
            for c in page_items:
                embed.add_field(name=c["name"], value=f"{c['description'] or '소개 없음'}\n공개: {'예' if c['is_public'] else '아니오'}", inline=False)
            embed.set_footer(text="아래 메뉴에서 바로 선택하거나 `/character select`을 사용하세요.")
            return embed

        view = CharacterView(
            characters,
            self._handle_public_character_selection,
            embed_builder=_build_embed,
            owner_id=interaction.user.id,
        )
        embed = _build_embed(view._page_slice(), 0, view.total_pages)
        await interaction.response.send_message(embed=embed, view=view)

    @character.command(name="public", description="공개된 캐릭터를 검색하거나 둘러봅니다.")
    @app_commands.describe(query="검색어를 입력하면 이름, 소개, 설정에서 일치하는 공개 캐릭터를 찾아줍니다.")
    async def public_characters(self, interaction, query: str = ""):
        if query:
            characters = await asyncio.to_thread(db.search_public_characters, query)
            if not characters:
                await interaction.response.send_message(f"'{query}'에 해당하는 공개 캐릭터가 없습니다.", ephemeral=True)
                return
            title = f"🔍 공개 캐릭터 검색 결과: {query}"
        else:
            characters = await asyncio.to_thread(db.get_public_characters)
            if not characters:
                await interaction.response.send_message("아직 공개된 캐릭터가 없습니다.", ephemeral=True)
                return
            title = "🌍 공개 캐릭터"

        def _build_embed(page_items, page, total_pages):
            suffix = f" ({page + 1}/{total_pages}페이지)" if total_pages > 1 else ""
            embed = discord.Embed(title=f"{title}{suffix}", color=discord.Color.green())
            for c in page_items:
                owner_display = "공식" if c["owner_id"] == 0 else f"<@{c['owner_id']}>"
                embed.add_field(
                    name=f"{c['name']} — {owner_display}",
                    value=f"{c['description'] or '소개 없음'}\n선택: `/character select {c['name']} {c['owner_id']}`",
                    inline=False,
                )
            embed.set_footer(text="같은 이름이 여러 개면 owner_id를 함께 입력해 주세요.")
            return embed

        view = CharacterView(
            characters,
            self._handle_public_character_selection,
            embed_builder=_build_embed,
            owner_id=interaction.user.id,
        )
        embed = _build_embed(view._page_slice(), 0, view.total_pages)
        await interaction.response.send_message(embed=embed, view=view)

    @character.command(name="current", description="현재 선택된 캐릭터 정보를 봅니다.")
    async def current(self, interaction):
        character = await asyncio.to_thread(
            lambda uid: db.get_selected_character(uid) or db.get_official_fleta_character(),
            interaction.user.id,
        )
        if not character:
            await interaction.response.send_message("선택된 캐릭터가 없습니다. `/character select`로 먼저 선택해 주세요.", ephemeral=True)
            return
        value = await asyncio.to_thread(AffectionService.get, interaction.user.id, character["id"])
        mood_state = await asyncio.to_thread(MoodService.get, interaction.user.id, character["id"])
        embed = discord.Embed(title="🧠 현재 선택된 캐릭터", color=discord.Color.blurple())
        if character["avatar"] and _is_valid_http_url(character["avatar"]):
            embed.set_thumbnail(url=character["avatar"])
        embed.add_field(name="이름", value=character["name"], inline=False)
        embed.add_field(name="소개", value=character["description"] or "소개 없음", inline=False)
        embed.add_field(name="성격", value=character["personality"] or "없음", inline=True)
        embed.add_field(name="말투", value=character["speech"] or "없음", inline=True)
        embed.add_field(name="🎭 현재 기분", value=f"{mood_state['label']} ({mood_state['intensity']}/100)", inline=True)
        embed.add_field(name="세계관", value=character["world"] or "없음", inline=False)
        embed.add_field(
            name="💕 호감도",
            value=f"**{value}/100** {affection_bar(value)}\n{AffectionService.get_level(value)}",
            inline=False,
        )
        embed.set_footer(text="일반 채팅을 입력하면 이 캐릭터와 대화합니다.")
        await interaction.response.send_message(embed=embed)

    async def _owned_character_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        query = (current or "").strip().casefold()
        choices: list[app_commands.Choice[str]] = []
        rows = await asyncio.to_thread(db.get_user_characters, interaction.user.id)
        for row in rows:
            name = row["name"]
            if query and query not in name.casefold():
                continue
            choices.append(app_commands.Choice(name=name[:100], value=name[:100]))
            if len(choices) >= 25:
                break
        return choices

    async def _selectable_character_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        query = (current or "").strip().casefold()
        choices: list[app_commands.Choice[str]] = []
        seen_names: set[str] = set()
        own_rows = await asyncio.to_thread(db.get_user_characters, interaction.user.id)
        pub_rows = await asyncio.to_thread(db.get_public_characters, 50)
        for row in list(own_rows) + list(pub_rows):
            name = row["name"]
            key = name.casefold()
            if key in seen_names or (query and query not in key):
                continue
            seen_names.add(key)
            tag = "내 캐릭터" if row["owner_id"] == interaction.user.id else ("공식" if row["owner_id"] == 0 else "공개")
            choices.append(app_commands.Choice(name=f"{name[:85]} ({tag})"[:100], value=name[:100]))
            if len(choices) >= 25:
                break
        return choices

    @edit.autocomplete("target_name")
    async def edit_target_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._owned_character_autocomplete(interaction, current)

    @character.command(name="select", description="대화할 캐릭터를 선택합니다.")
    @app_commands.describe(name="캐릭터 이름", owner_id="공개 캐릭터 소유자 ID 또는 멘션 (필요 시 입력)")
    async def select(self, interaction, name: str, owner_id: str = ""):
        owner_id_int = None
        if owner_id:
            mention_match = re.match(r"^<@!?(\d+)>$", owner_id)
            if mention_match:
                owner_id = mention_match.group(1)
            try:
                owner_id_int = int(owner_id)
            except ValueError:
                await interaction.response.send_message("owner_id는 숫자 또는 멘션 형식이어야 합니다.", ephemeral=True)
                return

        character = None
        if owner_id_int is not None:
            character = await asyncio.to_thread(db.get_character_by_name, owner_id_int, name)
        else:
            own_character = await asyncio.to_thread(db.get_character_by_name, interaction.user.id, name)
            if own_character:
                character = own_character
            else:
                public_characters = await asyncio.to_thread(db.get_public_character_by_name, name)
                if len(public_characters) == 1:
                    character = public_characters[0]
                elif len(public_characters) > 1:
                    await interaction.response.send_message("같은 이름의 공개 캐릭터가 여러 개 있습니다. owner_id를 함께 입력해 주세요.", ephemeral=True)
                    return

        if not character or (character["is_public"] == 0 and character["owner_id"] != interaction.user.id):
            await interaction.response.send_message("캐릭터를 찾을 수 없습니다. 공개 캐릭터는 `/character public`에서 확인하세요.", ephemeral=True)
            return

        await asyncio.to_thread(db.set_selected_character, interaction.user.id, character["id"])
        await interaction.response.send_message(f"✅ 현재 캐릭터를 **{character['name']}**(으)로 선택했습니다.")

    @select.autocomplete("name")
    async def select_name_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._selectable_character_autocomplete(interaction, current)

    @character.command(name="delete", description="캐릭터를 삭제합니다.")
    async def delete(self, interaction, name: str):
        await interaction.response.defer(ephemeral=True)

        character = await asyncio.to_thread(db.get_character_by_name, interaction.user.id, name)
        if not character:
            await interaction.followup.send("캐릭터를 찾을 수 없습니다.", ephemeral=True)
            return

        thread_id = character["thread_id"] if "thread_id" in character.keys() else None
        if thread_id:
            try:
                thread_channel = self.bot.get_channel(int(thread_id))
                if thread_channel is None:
                    thread_channel = await self.bot.fetch_channel(int(thread_id))
                if thread_channel is not None:
                    await thread_channel.delete(reason=f"Public character '{name}' deleted by owner")
            except discord.NotFound:
                pass
            except discord.DiscordException:
                log.exception("Failed to delete thread %s for character %s", thread_id, name)

        if not await asyncio.to_thread(db.delete_character, interaction.user.id, name):
            await interaction.followup.send("캐릭터를 삭제하는 중 오류가 발생했습니다.", ephemeral=True)
            return

        await interaction.followup.send(f"🗑️ **{name}** 캐릭터를 삭제했습니다.", ephemeral=True)

    @delete.autocomplete("name")
    async def delete_name_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._owned_character_autocomplete(interaction, current)


async def setup(bot):
    await bot.add_cog(Character(bot))