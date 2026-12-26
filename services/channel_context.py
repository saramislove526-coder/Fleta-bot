"""Discord 서버 채널의 단기 대화 흐름을 메모리 부담 없이 유지하는 경량 링 버퍼."""
from __future__ import annotations

from collections import OrderedDict, deque
import threading

_MAX_CHANNELS = 120
_MAX_MESSAGES_PER_CHANNEL = 10
_LOCK = threading.Lock()
_CHANNEL_BUFFERS: OrderedDict[int, deque[tuple[int, str, str]]] = OrderedDict()


def record_channel_message(channel_id: int | None, author_id: int, author_name: str, content: str) -> None:
    if not channel_id:
        return
    clean_text = " ".join((content or "").split()).strip()[:220]
    if not clean_text:
        return
    clean_author = " ".join((author_name or "유저").split())[:30]
    with _LOCK:
        buf = _CHANNEL_BUFFERS.get(channel_id)
        if buf is None:
            buf = deque(maxlen=_MAX_MESSAGES_PER_CHANNEL)
            _CHANNEL_BUFFERS[channel_id] = buf
        else:
            _CHANNEL_BUFFERS.move_to_end(channel_id)
        buf.append((int(author_id), clean_author, clean_text))
        while len(_CHANNEL_BUFFERS) > _MAX_CHANNELS:
            _CHANNEL_BUFFERS.popitem(last=False)


def get_recent_channel_context(
    channel_id: int | None,
    *,
    limit: int = 6,
    exclude_author_id: int | None = None,
    exclude_text: str = "",
) -> str:
    if not channel_id:
        return ""
    with _LOCK:
        buf = _CHANNEL_BUFFERS.get(channel_id)
        if not buf:
            return ""
        items = list(buf)

    clean_excl = " ".join((exclude_text or "").split()).strip()
    lines: list[str] = []
    for uid, name, text in items[-limit:]:
        if exclude_author_id is not None and uid == exclude_author_id and clean_excl and text == clean_excl[:220]:
            continue
        lines.append(f"- {name}: {text}")
    return "\n".join(lines[-limit:])
