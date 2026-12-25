import discord

from ui.character_select import CharacterSelect


class CharacterView(discord.ui.View):
    """캐릭터 선택 드롭다운 뷰 (25개 초과 시 자동 페이지네이션 지원)."""

    PAGE_SIZE = 25

    def __init__(
        self,
        characters,
        callback,
        timeout: float = 120,
        embed_builder=None,
        owner_id: int | None = None,
    ):
        super().__init__(timeout=timeout)
        self.characters = list(characters)
        self.callback_handler = callback
        self.embed_builder = embed_builder
        self.owner_id = owner_id
        self.page = 0
        self.total_pages = max(1, (len(self.characters) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self._rebuild_items()

    def _page_slice(self):
        start = self.page * self.PAGE_SIZE
        return self.characters[start : start + self.PAGE_SIZE]

    def _rebuild_items(self):
        self.clear_items()
        page_items = self._page_slice()
        if page_items:
            self.add_item(CharacterSelect(page_items, self.callback_handler))
        if self.total_pages > 1:
            prev_btn = discord.ui.Button(
                label="◀ 이전",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page <= 0),
                row=1,
            )
            page_btn = discord.ui.Button(
                label=f"{self.page + 1} / {self.total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=1,
            )
            next_btn = discord.ui.Button(
                label="다음 ▶",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page >= self.total_pages - 1),
                row=1,
            )
            prev_btn.callback = self._on_prev
            next_btn.callback = self._on_next
            self.add_item(prev_btn)
            self.add_item(page_btn)
            self.add_item(next_btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.owner_id is not None and interaction.user.id != self.owner_id:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "이 메뉴는 명령을 실행한 사용자만 조작할 수 있습니다.", ephemeral=True
                )
            return False
        return True

    async def _update_page(self, interaction: discord.Interaction):
        self._rebuild_items()
        kwargs = {"view": self}
        if self.embed_builder is not None:
            kwargs["embed"] = self.embed_builder(self._page_slice(), self.page, self.total_pages)
        await interaction.response.edit_message(**kwargs)

    async def _on_prev(self, interaction: discord.Interaction):
        if self.page > 0:
            self.page -= 1
        await self._update_page(interaction)

    async def _on_next(self, interaction: discord.Interaction):
        if self.page < self.total_pages - 1:
            self.page += 1
        await self._update_page(interaction)
