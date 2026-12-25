from urllib.parse import urlparse

import discord

from utils.embeds import affection_bar


def _is_valid_http_url(url: str | None) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(str(url).strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except (ValueError, TypeError):
        return False


def build_affection_card(result: dict) -> discord.ui.LayoutView:
    """
    호감도 변화 상황을 Components V2 카드(LayoutView)로 만든다.
    AI 응답 직후 events.py에서 별도 메시지로 함께 전송된다.
    """
    name = result.get("character_name", "캐릭터")
    delta = result.get("delta", 0)
    old_value = result.get("old_value", 0)
    new_value = result.get("new_value", 0)
    mood_emoji = "✨" if delta > 0 else "💧"
    mood_label = result.get("mood_label")
    mood_suffix = f"\n현재 기분: **{mood_label}**" if mood_label else ""

    header = discord.ui.TextDisplay(f"### {mood_emoji} {name}와의 관계에 변화가 있어요")
    change = discord.ui.TextDisplay(
        f"**호감도 {old_value}** ➡️ **{new_value}** ({delta:+d})\n"
        f"{affection_bar(new_value)}\n"
        f"{result.get('old_level', '-')} ➡️ **{result.get('new_level', '-')}**"
        f"{mood_suffix}"
    )

    avatar = str(result.get("avatar") or "").strip()
    if _is_valid_http_url(avatar):
        top = discord.ui.Section(header, change, accessory=discord.ui.Thumbnail(avatar))
    else:
        top = [header, change]  # 아바타가 없거나 잘못된 URL이면 섹션 없이 텍스트 직접 배치

    reasons = result.get("reasons") or []
    reason_text = "\n".join(f"- {reason}" for reason in reasons) or "- 자연스러운 대화의 흐름"
    reasons_display = discord.ui.TextDisplay(f"**이번에 느낀 것**\n{reason_text}")
    footer = discord.ui.TextDisplay("-# `/status` 명령어로 관계를 자세히 볼 수 있어요")

    children = top if isinstance(top, list) else [top]
    container = discord.ui.Container(
        *children,
        discord.ui.Separator(),
        reasons_display,
        footer,
        accent_colour=discord.Colour.pink() if delta > 0 else discord.Colour.blurple(),
    )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view
