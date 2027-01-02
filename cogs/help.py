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
                "- 질문에 따라 실시간 웹 검색·심층 검증·계산기·번역·기억 조회를 자동으로 처리합니다.\n"
                "- 유튜브·뉴스·웹페이지 링크를 보내거나 답장하며 부르면 내용을 읽고 답해줘요.\n"
                "- `10분 뒤에 알려줘`, `알람 목록`, `알람 취소`처럼 자연어로 알람을 관리할 수 있어요.\n"
                "- `고양이 gif 보내줘`처럼 GIF를 요청하거나 이미지를 첨부해 질문할 수 있습니다."
            ),
            inline=False
        )
        embed.add_field(
            name="🎭 캐릭터 · 기억 관리",
            value=(
                "`/character create|edit|select|list|public|delete` - 캐릭터 생성·수정·선택·삭제\n"
                "`/status` - 호감도/기분/관계 상태 확인\n"
                "`/memory list|add|remove|clear` - 장기 기억 조회·추가·삭제\n"
                "`/clear` - 활성 대화 기록 초기화"
            ),
            inline=False
        )
        embed.add_field(
            name="🎧 음성 채널 (통방 잠수)",
            value=(
                "`/통방 잠수 [채널]` - 음성 채널에 들어가 조용히 자리를 지킵니다 (재시작 후에도 유지)\n"
                "`/통방 나가기` · `/통방 상태` - 음성 채널 퇴장 및 현재 잠수 상태 확인\n"
                "- 채팅으로도 `플레타 통방 잠수타`, `플레타 통방 나가`처럼 바로 요청할 수 있어요."
            ),
            inline=False
        )
        embed.add_field(
            name="⚙️ 관리자 전용",
            value=(
                "`/sync` - 슬래시 명령어 동기화\n"
                "`/봇재시작` - 봇 프로세스 재시작\n"
                "`/set_log_channel` - 서버별 공개 캐릭터 포럼 채널 설정/해제\n"
                "`/set_chat_log_channel` - 서버별 대화 로그 채널 설정/해제\n"
                "`/호출설정 on|off` - 이름 호출 자동 응답 설정"
            ),
            inline=False
        )
        embed.set_footer(text="검색·계산·번역·GIF·알람·통방 잠수는 별도 명령어 없이 대화로도 요청해 보세요!")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Help(bot))
