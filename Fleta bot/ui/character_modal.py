import discord


class CharacterModal(discord.ui.Modal, title="캐릭터 만들기"):
    name = discord.ui.TextInput(label="이름", max_length=50)
    description = discord.ui.TextInput(label="소개", style=discord.TextStyle.paragraph, max_length=500)
    personality = discord.ui.TextInput(label="성격 (선택)", required=False, max_length=500)
    speech = discord.ui.TextInput(label="말투 (선택)", required=False, max_length=500)
    world = discord.ui.TextInput(label="세계관 (선택)", required=False, max_length=500)

    def __init__(self, callback, initial: dict | None = None, title: str = "캐릭터 만들기"):
        super().__init__(title=title)
        self.callback = callback
        if initial:
            self.name.default = (initial.get("name") or "")[:50]
            self.description.default = (initial.get("description") or "")[:500]
            self.personality.default = (initial.get("personality") or "")[:500]
            self.speech.default = (initial.get("speech") or "")[:500]
            self.world.default = (initial.get("world") or "")[:500]

    async def on_submit(self, interaction: discord.Interaction):
        await self.callback(
            interaction,
            self.name.value,
            self.description.value,
            self.personality.value,
            self.speech.value,
            self.world.value,
        )
