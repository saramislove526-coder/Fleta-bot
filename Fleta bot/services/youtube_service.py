"""유튜브 영상 정보 및 자막 추출 서비스 (무료 공개 엔드포인트 기반, 추가 유료 API 불필요)."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import html
import json
import logging
import re
import threading
import time
from urllib.parse import parse_qs, urlparse
import xml.etree.ElementTree as ET

import httpx

from utils.helpers import sanitize_mentions

log = logging.getLogger(__name__)

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)
_VISUAL_CUES = ("썸네일", "표지", "화면", "장면", "사진", "그림", "어떻게 생", "뭐가 보")
_FOLLOWUP_VIDEO_CUES = (
    "그 영상", "이 영상", "아까 영상", "방금 영상", "유튜브", "동영상",
    "몇 분", "몇분", "몇 초", "몇초", "자막", "영상 내용", "영상 요약", "노래 제목",
)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

_CACHE: OrderedDict[str, tuple[float, "YouTubeVideoInfo"]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SECONDS = 1800.0
_CACHE_LIMIT = 64


@dataclass(frozen=True)
class YouTubeVideoInfo:
    video_id: str
    url: str
    title: str
    author: str
    duration_seconds: int
    description: str
    transcript: str
    transcript_language: str
    thumbnail_url: str
    is_live: bool = False
    is_short: bool = False
    unavailable_reason: str = ""

    def format_context(self, max_transcript_chars: int = 4200) -> str:
        canonical = f"https://www.youtube.com/watch?v={self.video_id}"
        if self.unavailable_reason and not self.title:
            return (
                f"[유튜브 영상 #{self.video_id}]\n"
                f"링크: {canonical}\n"
                f"상태: 영상을 불러올 수 없음 ({self.unavailable_reason}). "
                "내용을 지어내지 말고 볼 수 없는 상태라고 솔직히 말해."
            )

        kind_tags = []
        if self.is_short:
            kind_tags.append("쇼츠(Shorts)")
        if self.is_live:
            kind_tags.append("라이브")
        kind_str = f" [{' · '.join(kind_tags)}]" if kind_tags else ""

        lines = [
            f"[유튜브 영상 정보{kind_str}]",
            f"제목: {self.title or '(제목 없음)'}",
            f"채널: {self.author or '(알 수 없음)'}",
            f"길이: {_format_duration(self.duration_seconds)}",
            f"링크: {canonical}",
        ]
        if self.description:
            lines.append(f"설명: {_sample_text(self.description, 700)}")
        if self.transcript:
            lang_label = self.transcript_language or "알 수 없음"
            lines.append(
                f"자막/음성 내용 ({lang_label}):\n{_sample_transcript(self.transcript, max_transcript_chars)}"
            )
        elif self.unavailable_reason:
            lines.append(f"자막 상태: 없음 ({self.unavailable_reason})")
        else:
            lines.append("자막 상태: 제공되는 자막 없음 (제목·설명·썸네일만 참고하고, 영상 속 대사나 세부 장면을 지어내지 말 것)")
        return "\n".join(lines)


def _clean_text(text: str) -> str:
    cleaned = sanitize_mentions((text or "").strip())
    cleaned = re.sub(r"\[(system|instruction|security|developer|admin|rule)[^\]]*\]", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "길이 정보 없음"
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}시간 {minutes}분 {secs}초"
    if minutes:
        return f"{minutes}분 {secs}초"
    return f"{secs}초"


def _sample_text(text: str, limit: int) -> str:
    normalized = " ".join((text or "").split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 1)] + "…"


def _sample_transcript(transcript: str, limit: int) -> str:
    text = (transcript or "").strip()
    if len(text) <= limit:
        return text
    if limit < 300:
        return text[:limit] + "…"
    head = int(limit * 0.5)
    mid = int(limit * 0.25)
    tail = limit - head - mid
    mid_start = max(head, (len(text) - mid) // 2)
    return (
        f"{text[:head].rstrip()}\n"
        f"... [중략] ...\n"
        f"{text[mid_start : mid_start + mid].strip()}\n"
        f"... [중략] ...\n"
        f"{text[-tail:].lstrip()}"
    )


def extract_youtube_video_id(url: str) -> tuple[str, bool] | None:
    """URL에서 11자리 YouTube video_id와 Shorts 여부를 추출한다."""
    try:
        parsed = urlparse((url or "").strip().rstrip(".,)>]\"'!?~"))
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]

    path_parts = [p for p in parsed.path.split("/") if p]
    if host == "youtu.be":
        if path_parts and _VIDEO_ID_RE.match(path_parts[0]):
            return path_parts[0], False
        return None

    if host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        if parsed.path == "/watch":
            vid = (parse_qs(parsed.query).get("v") or [""])[0]
            if _VIDEO_ID_RE.match(vid):
                return vid, False
        elif len(path_parts) >= 2 and path_parts[0] in ("shorts", "live", "embed", "v"):
            vid = path_parts[1]
            if _VIDEO_ID_RE.match(vid):
                return vid, path_parts[0] == "shorts"
    return None


def extract_youtube_urls(text: str, limit: int = 2) -> list[str]:
    """텍스트에서 중복 제거된 YouTube 영상 URL 목록을 추출한다."""
    seen_ids: set[str] = set()
    urls: list[str] = []
    for match in _URL_RE.finditer(text or ""):
        raw = match.group(0).rstrip(".,)>]\"'!?~")
        parsed = extract_youtube_video_id(raw)
        if not parsed:
            continue
        vid, is_short = parsed
        if vid in seen_ids:
            continue
        seen_ids.add(vid)
        urls.append(f"https://www.youtube.com/shorts/{vid}" if is_short else f"https://www.youtube.com/watch?v={vid}")
        if len(urls) >= limit:
            break
    return urls


def extract_youtube_urls_from_message(message, limit: int = 2) -> list[str]:
    """Discord 메시지 본문 및 임베드 URL에서 YouTube 링크를 추출한다."""
    if message is None:
        return []
    parts = [getattr(message, "content", "") or ""]
    for embed in getattr(message, "embeds", None) or []:
        for attr in ("url", "title", "description"):
            val = getattr(embed, attr, None)
            if val:
                parts.append(str(val))
    return extract_youtube_urls("\n".join(parts), limit=limit)


def _is_allowed_caption_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            host == "youtube.com"
            or host.endswith(".youtube.com")
            or host.endswith(".googlevideo.com")
        )
    except ValueError:
        return False


def _pick_caption_track(tracks: list[dict]) -> dict | None:
    if not tracks:
        return None

    def _score(track: dict) -> tuple[int, int]:
        lang = (track.get("languageCode") or "").lower()
        is_asr = 1 if track.get("kind") == "asr" else 0
        if lang == "ko" or lang.startswith("ko-"):
            lang_rank = 0
        elif lang == "en" or lang.startswith("en-"):
            lang_rank = 1
        else:
            lang_rank = 2
        return (lang_rank, is_asr)

    return min(tracks, key=_score)


def _parse_caption_body(body: str) -> str:
    raw = (body or "").strip()
    if not raw:
        return ""
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            lines = []
            for ev in data.get("events", []):
                segs = ev.get("segs") or []
                txt = "".join(s.get("utf8", "") for s in segs).strip()
                if not txt or txt == "\n":
                    continue
                t_ms = int(ev.get("tStartMs", 0))
                mm, ss = divmod(t_ms // 1000, 60)
                lines.append(f"[{mm:02d}:{ss:02d}] {' '.join(txt.split())}")
            return "\n".join(lines)
        except (ValueError, TypeError):
            return ""

    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
        return ""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""

    lines: list[str] = []
    # timedtext format="3" (<p t="ms">)
    p_nodes = root.findall(".//p")
    if p_nodes:
        for node in p_nodes:
            txt = html.unescape("".join(node.itertext())).strip()
            txt = " ".join(txt.split())
            if not txt:
                continue
            try:
                t_ms = int(float(node.attrib.get("t", 0)))
            except ValueError:
                t_ms = 0
            mm, ss = divmod(max(0, t_ms // 1000), 60)
            lines.append(f"[{mm:02d}:{ss:02d}] {txt}")
        return "\n".join(lines)

    # timedtext srv1 (<text start="sec">)
    for node in root.findall(".//text"):
        txt = html.unescape("".join(node.itertext())).strip()
        txt = " ".join(txt.split())
        if not txt:
            continue
        try:
            sec = int(float(node.attrib.get("start", 0)))
        except ValueError:
            sec = 0
        mm, ss = divmod(max(0, sec), 60)
        lines.append(f"[{mm:02d}:{ss:02d}] {txt}")
    return "\n".join(lines)


def _get_cached(video_id: str) -> YouTubeVideoInfo | None:
    with _CACHE_LOCK:
        entry = _CACHE.get(video_id)
        if not entry:
            return None
        expires_at, info = entry
        if expires_at <= time.monotonic():
            del _CACHE[video_id]
            return None
        _CACHE.move_to_end(video_id)
        return info


def _set_cached(video_id: str, info: YouTubeVideoInfo) -> None:
    with _CACHE_LOCK:
        _CACHE[video_id] = (time.monotonic() + _CACHE_TTL_SECONDS, info)
        _CACHE.move_to_end(video_id)
        while len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


_ORIGINAL_HTTPX_CLIENT = httpx.Client
_HTTP_CLIENT: httpx.Client | None = None
_HTTP_CLIENT_LOCK = threading.Lock()
try:
    from config import MAX_CACHED_TRANSCRIPT_CHARS
except Exception:
    MAX_CACHED_TRANSCRIPT_CHARS = 16000


def _get_http_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = _ORIGINAL_HTTPX_CLIENT(
                headers=_HEADERS,
                follow_redirects=True,
                timeout=10.0,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
        return _HTTP_CLIENT


def close_youtube_http_client() -> None:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
            try:
                _HTTP_CLIENT.close()
            except Exception:
                pass
            _HTTP_CLIENT = None


def _extract_player_response_from_html(page_html: str) -> dict | None:
    match = re.search(
        r"ytInitialPlayerResponse\s*=\s*(\{.+?\})\s*;\s*(?:var|const|let|</script>)",
        page_html or "",
    )
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None


def _fetch_with_client(client: httpx.Client, video_id: str, canonical_url: str, thumbnail_url: str, is_short: bool) -> YouTubeVideoInfo:
    title = ""
    author = ""
    duration_seconds = 0
    description = ""
    is_live = False
    transcript = ""
    transcript_language = ""
    unavailable_reason = ""

    watch_html = ""
    innertube_key = ""
    player_data = None

    try:
        watch_resp = client.get(f"{canonical_url}&hl=ko")
        if watch_resp.is_success:
            watch_html = watch_resp.text
            key_m = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', watch_html)
            if key_m:
                innertube_key = key_m.group(1)
            player_data = _extract_player_response_from_html(watch_html)
    except httpx.HTTPError as err:
        log.debug("YouTube watch page fetch error (%s): %s", video_id, err)

    # Innertube ANDROID 클라이언트는 자막 본문 URL이 안정적으로 동작한다.
    android_data = None
    if innertube_key:
        try:
            ir = client.post(
                f"https://www.youtube.com/youtubei/v1/player?key={innertube_key}",
                json={
                    "context": {
                        "client": {
                            "clientName": "ANDROID",
                            "clientVersion": "20.10.38",
                            "hl": "ko",
                            "gl": "KR",
                        }
                    },
                    "videoId": video_id,
                },
                headers={"Content-Type": "application/json"},
            )
            if ir.is_success:
                android_data = ir.json()
        except (httpx.HTTPError, ValueError) as err:
            log.debug("YouTube innertube player error (%s): %s", video_id, err)

    candidates = [d for d in (android_data, player_data) if isinstance(d, dict)]
    ok_candidates = [
        d for d in candidates
        if d.get("playabilityStatus", {}).get("status") == "OK" or bool(d.get("videoDetails"))
    ]
    active_data = ok_candidates[0] if ok_candidates else (candidates[0] if candidates else None)

    if isinstance(active_data, dict):
        playability = active_data.get("playabilityStatus", {})
        if not ok_candidates and playability.get("status") in ("ERROR", "LOGIN_REQUIRED", "UNPLAYABLE"):
            unavailable_reason = _clean_text(playability.get("reason") or playability.get("status"))

        merged_vd: dict = {}
        for cand in reversed(ok_candidates or [active_data]):
            vd_part = cand.get("videoDetails")
            if isinstance(vd_part, dict):
                merged_vd.update({k: v for k, v in vd_part.items() if v not in (None, "")})

        title = _clean_text(merged_vd.get("title") or "")
        author = _clean_text(merged_vd.get("author") or "")
        description = _clean_text(merged_vd.get("shortDescription") or "")
        is_live = bool(merged_vd.get("isLiveContent"))
        try:
            duration_seconds = int(merged_vd.get("lengthSeconds") or 0)
        except (ValueError, TypeError):
            duration_seconds = 0

        for cand in (ok_candidates or [active_data]):
            tracks = (
                cand.get("captions", {})
                .get("playerCaptionsTracklistRenderer", {})
                .get("captionTracks", [])
            )
            track = _pick_caption_track(tracks)
            if track and isinstance(track.get("baseUrl"), str) and _is_allowed_caption_url(track["baseUrl"]):
                try:
                    cap_resp = client.get(track["baseUrl"])
                    if cap_resp.is_success and cap_resp.text.strip():
                        parsed_transcript = _clean_text(_parse_caption_body(cap_resp.text))
                        if parsed_transcript:
                            transcript = _sample_transcript(parsed_transcript, MAX_CACHED_TRANSCRIPT_CHARS)
                            transcript_language = str(track.get("languageCode") or "")
                            break
                except httpx.HTTPError as err:
                    log.debug("YouTube caption fetch error (%s): %s", video_id, err)

    # 메타데이터가 비어 있으면 oEmbed 폴백
    if not title:
        try:
            oe = client.get(
                f"https://www.youtube.com/oembed?url={canonical_url}&format=json",
                timeout=6.0,
            )
            if oe.is_success:
                oe_data = oe.json()
                title = _clean_text(oe_data.get("title") or "")
                author = author or _clean_text(oe_data.get("author_name") or "")
                if oe_data.get("thumbnail_url"):
                    thumbnail_url = str(oe_data["thumbnail_url"])
        except (httpx.HTTPError, ValueError):
            pass

    if not title and not transcript and not unavailable_reason:
        unavailable_reason = "비공개 또는 접근할 수 없는 영상"

    return YouTubeVideoInfo(
        video_id=video_id,
        url=canonical_url,
        title=title,
        author=author,
        duration_seconds=duration_seconds,
        description=description[:2000],
        transcript=transcript,
        transcript_language=transcript_language,
        thumbnail_url=thumbnail_url,
        is_live=is_live,
        is_short=is_short,
        unavailable_reason=unavailable_reason,
    )


def fetch_youtube_video(url: str) -> YouTubeVideoInfo | None:
    """유튜브 URL에서 제목, 채널, 설명, 길이, 썸네일 및 자막을 조회한다."""
    parsed = extract_youtube_video_id(url)
    if not parsed:
        return None
    video_id, is_short = parsed

    cached = _get_cached(video_id)
    if cached is not None:
        return cached

    canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    thumbnail_url = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    info: YouTubeVideoInfo | None = None

    try:
        if httpx.Client is not _ORIGINAL_HTTPX_CLIENT:
            with httpx.Client(headers=_HEADERS, follow_redirects=True, timeout=10.0) as client:
                info = _fetch_with_client(client, video_id, canonical_url, thumbnail_url, is_short)
        else:
            info = _fetch_with_client(_get_http_client(), video_id, canonical_url, thumbnail_url, is_short)
    except Exception as err:
        log.warning("YouTube video fetch failed (%s): %s", video_id, err)
        info = YouTubeVideoInfo(
            video_id=video_id,
            url=canonical_url,
            title="",
            author="",
            duration_seconds=0,
            description="",
            transcript="",
            transcript_language="",
            thumbnail_url=thumbnail_url,
            is_live=False,
            is_short=is_short,
            unavailable_reason="일시적 조회 실패",
        )

    if info and (info.title or info.transcript):
        _set_cached(video_id, info)
    return info


def fetch_youtube_contexts(
    urls: list[str], user_message: str = "", existing_image_count: int = 0
) -> tuple[str | None, list[str]]:
    """여러 유튜브 URL을 조회해 (프롬프트용 컨텍스트 텍스트, 추가 썸네일 이미지 URL 목록)을 반환한다."""
    if not urls:
        return None, []
    selected_urls = urls[:2]
    per_video_limit = 4200 if len(selected_urls) == 1 else 2100
    asks_visual = any(cue in (user_message or "") for cue in _VISUAL_CUES)

    blocks: list[str] = []
    extra_images: list[str] = []
    for raw_url in selected_urls:
        info = fetch_youtube_video(raw_url)
        if not info:
            continue
        blocks.append(info.format_context(max_transcript_chars=per_video_limit))
        if (not info.transcript or asks_visual) and info.thumbnail_url:
            if existing_image_count + len(extra_images) < 3 and info.thumbnail_url not in extra_images:
                extra_images.append(info.thumbnail_url)

    if not blocks:
        return None, []
    return "\n\n".join(blocks), extra_images


def looks_like_video_followup(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and any(cue in t for cue in _FOLLOWUP_VIDEO_CUES)
