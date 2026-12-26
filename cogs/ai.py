import asyncio
import discord
from discord import app_commands
from discord.ext import commands

from database.database import db
from services.affection import AffectionService
from services.memory import (
    clear_memories,
    delete_memory,
    get_memories_detailed,
    retrieve_relevant_memories,
    save_memory,
)
from services.mood import MoodService
from ui.confirm_view import ConfirmView
from utils.embeds import affection_bar
from utils.helpers import truncate


_CATEGORY_LABELS = {
    "explicit": "명시",
    "profile": "프로필",
    "preference": "취향",
    "general": "일반",
}


class AI(commands.Cog):
    memory = app_commands.Group(name="memory", description="현재 캐릭터가 기억하는 내 정보를 관리합니다.")

    def __init__(self, bot):
        self.bot = bot

    def _resolve_character(self, user_id: int):
        return db.get_selected_character(user_id) or db.get_official_fleta_character()

    @app_commands.command(name="status", description="선택한 캐릭터와의 관계 상태를 확인합니다.")
    async def status(self, interaction):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message(
                "선택된 캐릭터가 없습니다. `/character select`로 먼저 선택해 주세요.", ephemeral=True
            )
            return

        user_id = interaction.user.id
        value = await asyncio.to_thread(AffectionService.get, user_id, character["id"])
        mood_state = await asyncio.to_thread(MoodService.get, user_id, character["id"])
        memory_count = len(await asyncio.to_thread(db.get_memories, user_id, character["id"], 1000))
        chat_count = await asyncio.to_thread(db.count_conversations, user_id, character["id"])

        embed = discord.Embed(title=f"💬 {character['name']}와의 관계", color=discord.Color.pink())
        if character["avatar"]:
            embed.set_thumbnail(url=character["avatar"])
        embed.add_field(name="💕 호감도", value=f"**{value}/100**\n{affection_bar(value)}", inline=False)
        embed.add_field(name="관계 단계", value=AffectionService.get_level(value), inline=True)
        embed.add_field(
            name="🎭 현재 기분",
            value=f"{mood_state['label']} ({mood_state['intensity']}/100)",
            inline=True,
        )
        embed.add_field(name="🗂 저장된 기억", value=f"{memory_count}개", inline=True)
        embed.add_field(name="🗨 나눈 대화", value=f"{chat_count}통", inline=True)
        embed.add_field(name="소개", value=truncate(character["description"] or "소개 없음", 400), inline=False)
        embed.set_footer(text=f"캐릭터 #{character['id']} · 일반 채팅이나 멘션으로 대화할 수 있어요")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="learning", description="학습된 내 대화 선호와 피드백 통계를 확인합니다.")
    async def learning(self, interaction: discord.Interaction):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message("선택된 캐릭터가 없습니다.", ephemeral=True)
            return

        prefs = await asyncio.to_thread(db.get_user_preferences, interaction.user.id, character["id"])
        stats = await asyncio.to_thread(db.get_feedback_stats, interaction.user.id)

        pref_text = "\n".join(
            f"• `{r['pref_key']}`: {r['pref_value']} (신뢰도 {int(float(r['confidence']) * 100)}%)"
            for r in prefs[:10]
        ) or "아직 학습된 스타일 선호가 없습니다. 대화 중 피드백이나 요청을 주시면 자동으로 학습해요!"

        embed = discord.Embed(title=f"🧠 {character['name']}의 학습 & 피드백 현황", color=discord.Color.teal())
        embed.add_field(
            name="📊 내 상호작용 통계",
            value=(
                f"총 기록: **{stats['total_traces']}회** · "
                f"👍 **{stats['positive']}** · 👎 **{stats['negative']}** · 🔄 **{stats['regenerate']}**"
            ),
            inline=False,
        )
        embed.add_field(name="🎯 학습된 대화 선호", value=pref_text[:1024], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="clear", description="현재 캐릭터와의 대화 기록을 지웁니다.")
    async def clear(self, interaction):
        character = await asyncio.to_thread(db.get_selected_character, interaction.user.id)
        if not character:
            await interaction.response.send_message("선택된 캐릭터가 없습니다.", ephemeral=True)
            return

        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            f"⚠️ **{character['name']}**와의 대화 기록과 요약을 모두 지울까요?\n삭제하면 되돌릴 수 없습니다.",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed:
            await asyncio.to_thread(db.clear_conversation, interaction.user.id, character["id"])
            await interaction.followup.send("🧹 대화 기록을 모두 지웠습니다. 새로운 첫인사로 시작해요!", ephemeral=True)
        elif view.confirmed is None:
            await interaction.followup.send("⌛ 시간이 지나 취소되었습니다.", ephemeral=True)

    @memory.command(name="list", description="현재 캐릭터가 기억하고 있는 내 정보 목록을 봅니다.")
    async def memory_list(self, interaction: discord.Interaction):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message(
                "선택된 캐릭터가 없습니다. `/character select`로 먼저 선택해 주세요.", ephemeral=True
            )
            return

        rows = await asyncio.to_thread(get_memories_detailed, interaction.user.id, character["id"])
        if not rows:
            await interaction.response.send_message(
                f"📝 **{character['name']}**에게 아직 저장된 기억이 없습니다.\n`/memory add` 또는 대화 중 `기억해줘: ...`로 저장할 수 있어요.",
                ephemeral=True,
            )
            return

        lines = []
        total_len = 0
        for row in rows:
            tag = _CATEGORY_LABELS.get(row.get("category") or "general", "일반")
            line = f"`#{row['id']}` [{tag}] {truncate(row['memory'], 120)}"
            if total_len + len(line) + 1 > 3800:
                lines.append(f"… 외 {len(rows) - len(lines)}개 더 있음")
                break
            lines.append(line)
            total_len += len(line) + 1

        embed = discord.Embed(
            title=f"🧠 {character['name']}의 기억 목록 ({len(rows)}개)",
            description="\n".join(lines),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text="`/memory search 검색어` 또는 `/memory remove 번호`로 관리할 수 있어요.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @memory.command(name="search", description="저장된 기억 중에서 키워드·문맥으로 관련 기억을 검색합니다.")
    @app_commands.describe(query="찾고 싶은 기억 키워드나 질문")
    async def memory_search(self, interaction: discord.Interaction, query: str):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message("선택된 캐릭터가 없습니다.", ephemeral=True)
            return
        rows = await asyncio.to_thread(retrieve_relevant_memories, interaction.user.id, character["id"], query, 10)
        if not rows:
            await interaction.response.send_message(f"🔍 **'{query}'**와 관련된 기억을 찾지 못했어요.", ephemeral=True)
            return
        lines = [
            f"`#{r['id']}` [{_CATEGORY_LABELS.get(r.get('category') or 'general', '일반')}] {truncate(r['memory'], 140)}"
            for r in rows
        ]
        embed = discord.Embed(
            title=f"🔍 기억 검색 결과: {truncate(query, 60)}",
            description="\n".join(lines)[:3800],
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @memory.command(name="add", description="현재 캐릭터에게 꼭 기억할 내용을 직접 추가합니다.")
    @app_commands.describe(content="캐릭터가 기억할 내용 (최대 500자)")
    async def memory_add(self, interaction: discord.Interaction, content: str):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message(
                "선택된 캐릭터가 없습니다. `/character select`로 먼저 선택해 주세요.", ephemeral=True
            )
            return

        cleaned = " ".join((content or "").split()).strip()
        if not cleaned:
            await interaction.response.send_message("기억할 내용을 입력해 주세요.", ephemeral=True)
            return

        saved = await asyncio.to_thread(save_memory, interaction.user.id, character["id"], cleaned, category="explicit")
        if saved:
            await interaction.response.send_message(
                f"📝 **{character['name']}**의 기억에 저장했어요:\n> {truncate(cleaned, 300)}",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "이미 같은 내용이 기억되어 있어 중복 저장하지 않았어요.",
                ephemeral=True,
            )

    @memory.command(name="remove", description="기억 목록에서 특정 번호의 기억을 삭제합니다.")
    @app_commands.describe(memory_id="`/memory list`에 표시된 기억 번호(# 뒤 숫자)")
    async def memory_remove(self, interaction: discord.Interaction, memory_id: int):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message(
                "선택된 캐릭터가 없습니다. `/character select`로 먼저 선택해 주세요.", ephemeral=True
            )
            return

        if await asyncio.to_thread(delete_memory, interaction.user.id, character["id"], memory_id):
            await interaction.response.send_message(f"🗑️ 기억 `#{memory_id}`을 삭제했습니다.", ephemeral=True)
        else:
            await interaction.response.send_message(
                f"기억 `#{memory_id}`을 찾을 수 없습니다. `/memory list`에서 번호를 확인해 주세요.",
                ephemeral=True,
            )

    @memory_remove.autocomplete("memory_id")
    async def memory_remove_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            return []
        query = (current or "").strip().casefold()
        choices: list[app_commands.Choice[int]] = []
        rows = await asyncio.to_thread(get_memories_detailed, interaction.user.id, character["id"], 50)
        for row in rows:
            tag = _CATEGORY_LABELS.get(row.get("category") or "general", "일반")
            label = f"#{row['id']} [{tag}] {truncate(row['memory'], 75)}"
            if query and query not in label.casefold():
                continue
            choices.append(app_commands.Choice(name=label[:100], value=int(row["id"])))
            if len(choices) >= 25:
                break
        return choices

    @memory.command(name="clear", description="현재 캐릭터에 저장된 내 기억을 모두 지웁니다.")
    async def memory_clear(self, interaction: discord.Interaction):
        character = await asyncio.to_thread(self._resolve_character, interaction.user.id)
        if not character:
            await interaction.response.send_message("선택된 캐릭터가 없습니다.", ephemeral=True)
            return

        view = ConfirmView(interaction.user.id)
        await interaction.response.send_message(
            f"⚠️ **{character['name']}**에게 저장된 장기 기억을 모두 삭제할까요?\n삭제하면 되돌릴 수 없습니다.",
            view=view,
            ephemeral=True,
        )
        await view.wait()
        if view.confirmed:
            removed = await asyncio.to_thread(clear_memories, interaction.user.id, character["id"])
            await interaction.followup.send(f"🧹 저장된 기억 **{removed}개**를 모두 지웠습니다.", ephemeral=True)
        elif view.confirmed is None:
            await interaction.followup.send("⌛ 시간이 지나 취소되었습니다.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(AI(bot))
