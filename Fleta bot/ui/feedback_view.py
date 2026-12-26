"""Discord 응답 피드백(👍/👎/🔄) 버튼 UI — 10분 타임아웃으로 512MB 메모리 누수 방지."""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

import discord

from services.learning import record_explicit_feedback


class FeedbackView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        character_id: int,
        trace_id: int | None,
        regenerate_callback: Callable[[discord.Interaction], Awaitable[None]] | None = None,
        timeout: float = 600.0,
    ):
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id)
        self.character_id = int(character_id)
        self.trace_id = trace_id
        self.regenerate_callback = regenerate_callback
        self._voted = False
        if regenerate_callback is None:
            self.remove_item(self.btn_regenerate)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "이 버튼은 질문을 보낸 사용자만 사용할 수 있어요.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(emoji="👍", label="좋아요", style=discord.ButtonStyle.secondary)
    async def btn_like(self, interaction: discord.Interaction, button: discord.ui.Button):
        await asyncio.to_thread(
            record_explicit_feedback, self.trace_id, self.owner_id, self.character_id, 1, "버튼 긍정 평가"
        )
        self._voted = True
        button.disabled = True
        self.btn_dislike.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.followup.send("💚 피드백 고마워! 앞으로 더 잘 맞춰갈게.", ephemeral=True)

    @discord.ui.button(emoji="👎", label="아쉬워요", style=discord.ButtonStyle.secondary)
    async def btn_dislike(self, interaction: discord.Interaction, button: discord.ui.Button):
        await asyncio.to_thread(
            record_explicit_feedback, self.trace_id, self.owner_id, self.character_id, -1, "버튼 부정 평가"
        )
        self._voted = True
        button.disabled = True
        self.btn_like.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            "📝 피드백 반영했어. 어떤 점이 아쉬웠는지 말로 알려주면 바로 배울게!", ephemeral=True
        )

    @discord.ui.button(emoji="🔄", label="다시 답변", style=discord.ButtonStyle.secondary)
    async def btn_regenerate(self, interaction: discord.Interaction, button: discord.ui.Button):
        await asyncio.to_thread(
            record_explicit_feedback, self.trace_id, self.owner_id, self.character_id, 0, "재생성 요청"
        )
        button.disabled = True
        if self.regenerate_callback is not None:
            await self.regenerate_callback(interaction)
        else:
            await interaction.response.edit_message(view=self)
