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
            description="자연스럽고 똑똑한 AI 캐릭터 챗봇, 플레타입니다!\n멘션이나 `플레타`로 시작하는 말로 대화를 시작해보세요. 이름 호출은 서버 설정에 따라 꺼질 수 있습니다.",
            color=discord.Color.pink()
        )
        embed.add_field(
            name="🗣️ 기본 대화",
            value=(
                "- 봇을 멘션(`@플레타`)하거나, 이름 호출이 ON일 때 `플레타`로 시작하면 대답합니다.\n"
                "- 유튜브·뉴스·웹페이지 링크를 보내거나 답장하며 부르면 내용을 읽고 답해줘요.\n"
                "- 날씨·환율·뉴스·백과 질문은 실시간 검색 자료를 바탕으로 근거 있게 답합니다.\n"
                "- `10분 뒤에 알려줘`처럼 자연어로 알람을 설정할 수 있어요.\n"
                "- `고양이 gif 보내줘`, `춤추는 움짤 줘`처럼 GIF도 요청할 수 있어요.\n"
                "- 이미지를 첨부하면 이미지를 보고 대답합니다.\n"
                "- 애니 추천, 음악 추천, 고민 상담 등 뭐든 물어보세요!"
            ),
            inline=False
        )
        embed.add_field(
            name="🎭 캐릭터 · 기억",
            value=(
                "`/character create` - 새 캐릭터 생성\n"
                "`/character edit` - 내 캐릭터 프로필 수정 (모달/직접 입력)\n"
                "`/character select` - 캐릭터 선택\n"
                "`/character list` - 내 캐릭터 목록\n"
                "`/character public` - 공개 캐릭터 검색\n"
                "`/status` - 호감도/기분/관계 확인\n"
                "`/memory list|add|remove|clear` - 캐릭터 기억 확인·관리\n"
                "`/clear` - 대화 기록 초기화"
            ),
            inline=False
        )
        embed.add_field(
            name="🛠️ 유틸리티",
            value=(
                "`/search` - 실시간 웹·뉴스·날씨·환율 및 심층 검토 검색\n"
                "`/alarm list|add|cancel` - 알람 목록·설정·취소\n"
                "`/summarize` - 채널 대화 AI 요약\n"
                "`/translate` - 텍스트 번역 (6개 언어)\n"
                "`/calc` - 수학 계산기\n"
                "`/poll` - 투표 생성\n"
                "`/serverinfo` - 서버 정보\n"
                "`/userinfo` - 유저 정보\n"
                "`/avatar` - 프로필 사진 확대\n"
                "`/dice` - 주사위 굴리기\n"
                "`/choose` - 선택 도우미\n"
                "`/gif` - Klipy 애니메이션 GIF(움짤) 검색\n"
                "`/ping` - 봇 응답 속도"
            ),
            inline=False
        )
        embed.add_field(
            name="⚙️ 관리자 전용",
            value=(
                "`/sync` - 슬래시 명령어 동기화\n"
                "`/봇재시작` - 봇 프로세스 재시작\n"
                "`/set_log_channel` - 공개 캐릭터 포럼 채널 설정\n"
                "`/set_chat_log_channel` - 대화 로그 채널 설정\n"
                "`/호출설정 on|off` - 이름 호출 자동 응답 설정"
            ),
            inline=False
        )
        embed.set_footer(text="궁금한 점이 있다면 대화로 물어보셔도 좋아요!")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Help(bot))
