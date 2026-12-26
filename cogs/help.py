import discord
from discord import app_commands
from discord.ext import commands


class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="플레타 봇의 사용 방법과 명령어 목록을 확인합니다.")
    async def help_command(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="✨ 플레타 봇 도움말",
            description="자연스럽고 똑똑한 AI 파트너, 플레타입니다!\n멘션이나 `플레타`로 시작하는 말로 대화를 시작해보세요. (기본 캐릭터가 자동 선택되며 `/character`로 바꿀 수 있습니다.)",
            color=discord.Color.pink()
        )
        embed.add_field(
            name="🗣️ 기본 대화 & 자율 도구",
            value=(
                "- 봇을 멘션(`@플레타`)하거나, 이름 호출이 ON일 때 `플레타`로 시작하면 대답합니다.\n"
                "- 질문에 따라 실시간 검색·심층 검증·계산기·기억 검색·알람 도구를 자율 조합해 답합니다.\n"
                "- 유튜브·뉴스·웹페이지 링크를 보내거나 답장하며 부르면 내용을 읽고 답해줘요.\n"
                "- `10분 뒤에 알려줘`처럼 자연어로 알람을 설정하고, 응답 아래 `👍/👎/🔄` 버튼으로 피드백할 수 있어요.\n"
                "- `고양이 gif 보내줘`처럼 GIF를 요청하거나 이미지를 첨부해 질문할 수 있습니다."
            ),
            inline=False
        )
        embed.add_field(
            name="🎭 캐릭터 · 기억 · 학습",
            value=(
                "`/character create|edit|select|list|public` - 캐릭터 생성·수정·선택\n"
                "`/status` - 호감도/기분/관계 확인\n"
                "`/learning` - 학습된 내 대화 선호 및 피드백 통계\n"
                "`/memory list|search|add|remove|clear` - 하이브리드 장기 기억 관리\n"
                "`/clear` - 활성 대화 기록 초기화"
            ),
            inline=False
        )
        embed.add_field(
            name="🛠️ 유틸리티 · 자율 작업",
            value=(
                "`/search` - 실시간 웹·뉴스·날씨·환율 및 심층 검토 검색\n"
                "`/alarm list|add|cancel` - 알람 목록·설정·취소\n"
                "`/task list|add|cancel` - 주기적 자율 리서치/브리핑 예약\n"
                "`/summarize` - 채널 대화 AI 요약\n"
                "`/translate` - 텍스트 번역 (6개 언어)\n"
                "`/calc` - 수학 계산기 · `/poll` - 투표\n"
                "`/serverinfo` · `/userinfo` · `/avatar` · `/dice` · `/choose` · `/gif` · `/ping`"
            ),
            inline=False
        )
        embed.add_field(
            name="⚙️ 관리자 전용",
            value=(
                "`/sync` - 슬래시 명령어 동기화\n"
                "`/eval` - Fleta 품질 오프라인 자가 평가\n"
                "`/봇재시작` - 봇 프로세스 재시작\n"
                "`/set_log_channel` - 서버별 공개 캐릭터 포럼 채널 설정\n"
                "`/set_chat_log_channel` - 서버별 대화 로그 채널 설정\n"
                "`/호출설정 on|off` - 이름 호출 자동 응답 설정"
            ),
            inline=False
        )
        embed.set_footer(text="궁금한 점이 있다면 대화로 물어보셔도 좋아요!")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Help(bot))
