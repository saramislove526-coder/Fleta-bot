"""프로필/이미지 처리.

Discord 봇 API로 실제로 읽을 수 있는 정보만 프로필 문장으로 만들고,
첨부/아바타 이미지는 안전한 다운로드 후 데이터 URL로 변환해
비전 지원 모델에만 전달한다. 텍스트 전용 모델에 URL만 넣어
"이미지 이해했다"고 처리하지 않는다.
"""

from __future__ import annotations

import base64
import ipaddress
import socket
from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import urlparse

import httpx

MAX_IMAGE_COUNT = 3
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 한 장당 5MiB
MAX_TOTAL_IMAGE_BYTES = 10 * 1024 * 1024  # 총 10MiB
ALLOWED_IMAGE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
}
ALLOWED_IMAGE_PORTS = {80, 443}
MAX_REDIRECTS = 2

_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa")


class ImageError(Exception):
    """이미지 다운로드/형식 오류. 사용자에게 그대로 보여줄 수 있는 한국어 사유를 담는다."""

    def __init__(self, message: str, reason: str = "download_failed"):
        super().__init__(message)
        self.message = message
        self.reason = reason


@dataclass(frozen=True)
class LoadedImage:
    data_url: str
    content_type: str
    size: int


def _is_public_host(hostname: str) -> bool:
    host = (hostname or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            return False
        # 사설/루프백/링크로컬/예약 주소는 모두 차단 (클라우드 메타데이터 169.254.169.254 포함)
        if not ip.is_global:
            return False
    return True


def _validate_image_url(url: str) -> tuple[str, int, str]:
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https"):
        raise ImageError("이미지 주소는 http/https 여야 합니다.", "bad_url")
    if parsed.username or parsed.password:
        raise ImageError("이미지 주소에 인증 정보가 포함되어 있습니다.", "bad_url")
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise ImageError("이미지 주소에 호스트가 없습니다.", "bad_url")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise ImageError("이미지 주소의 포트가 올바르지 않습니다.", "bad_url")
    if port not in ALLOWED_IMAGE_PORTS:
        raise ImageError("이미지 주소의 포트가 허용되지 않았습니다.", "bad_port")
    if not _is_public_host(hostname):
        raise ImageError("내부망/로컬 주소의 이미지는 읽을 수 없습니다.", "private_network")
    return url, port, parsed.scheme


def _read_limited(response: httpx.Response, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise ImageError("이미지가 너무 큽니다 (장당 5MiB 제한).", "too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def download_image(url: str, max_bytes: int = MAX_IMAGE_BYTES, timeout: float = 10.0) -> tuple[bytes, str]:
    """공개 이미지 URL 하나를 안전하게 내려받아 (바이트, MIME)를 돌려준다.

    - 매 홉마다 호스트/포트/공인 IP 재검사 (리다이렉트 포함)
    - 압축 해제 폭탄 방지: Accept-Encoding: identity
    - 크기/시간/형식 제한, SVG(스크립트 포함 가능) 거부
    """
    current = url
    headers = {"Accept-Encoding": "identity", "User-Agent": "FletaBot/1.0 (+https://discord.com)"}
    with httpx.Client(
        follow_redirects=False,
        timeout=httpx.Timeout(timeout, connect=5.0),
        headers=headers,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            current, _port, _scheme = _validate_image_url(current)
            try:
                with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise ImageError("이미지 리다이렉트에 주소가 없습니다.", "bad_url")
                        current = str(httpx.URL(current).join(location))
                        continue
                    if response.status_code != 200:
                        raise ImageError(
                            f"이미지를 가져오지 못했습니다 (HTTP {response.status_code}).",
                            "http_error",
                        )
                    content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if content_type and content_type not in ALLOWED_IMAGE_TYPES:
                        raise ImageError(f"지원하지 않는 이미지 형식입니다: {content_type or '알 수 없음'}", "bad_type")
                    declared = response.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise ImageError("이미지가 너무 큽니다 (장당 5MiB 제한).", "too_large")
                    if not content_type:
                        # 확장자로 대략 판단하되, 모호하면 거부
                        raise ImageError("이미지 형식을 확인할 수 없어 읽지 않았습니다.", "bad_type")
                    data = _read_limited(response, max_bytes)
            except httpx.TimeoutException:
                raise ImageError("이미지 요청이 시간 초과되었습니다.", "timeout")
            except httpx.HTTPError as err:
                raise ImageError(f"이미지 연결 실패: {err.__class__.__name__}", "network_error") from err
            if not data:
                raise ImageError("이미지 내용이 비어 있습니다.", "empty")
            return data, content_type
    raise ImageError("이미지 리다이렉트가 너무 많습니다.", "too_many_redirects")


def load_images(urls: Iterable[str], limit: int = MAX_IMAGE_COUNT) -> tuple[list[LoadedImage], list[tuple[str, str]]]:
    """최대 limit개 이미지를 데이터 URL로 변환한다. 실패는 (URL, 사유) 목록으로 분리."""
    data_urls: list[LoadedImage] = []
    failures: list[tuple[str, str]] = []
    seen: set[str] = set()
    total = 0
    for raw in urls or []:
        if len(data_urls) >= limit:
            break
        url = (raw or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        try:
            data, content_type = download_image(url)
        except ImageError as err:
            failures.append((url, err.message))
            continue
        if total + len(data) > MAX_TOTAL_IMAGE_BYTES:
            failures.append((url, "전체 이미지 용량 제한(10MiB)을 초과했습니다."))
            continue
        total += len(data)
        encoded = base64.b64encode(data).decode("ascii")
        data_urls.append(LoadedImage(f"data:{content_type};base64,{encoded}", content_type, len(data)))
    return data_urls, failures


def images_note(failures: list[tuple[str, str]]) -> str:
    if not failures:
        return ""
    shown = "; ".join(message[:120] for _url, message in failures[:2])
    more = "" if len(failures) <= 2 else f" 외 {len(failures) - 2}개"
    return f"⚠️ 일부 이미지를 읽지 못했습니다: {shown}{more}"


def profile_text(
    user,
    member=None,
    guild=None,
    *,
    include_avatar: bool = True,
) -> str:
    """Discord 봇 API로 실제 접근 가능한 정보만 사용해 프로필 문장을 만든다.

    주의: 자기소개(bio), 현재 상태/활동, 비공개 이메일은 봇 토큰으로 조회할 수 없으므로
    절대 추정하거나 '조회했다'고 말하지 않는다.
    """
    display_name = getattr(user, "display_name", None) or getattr(user, "username", "알 수 없음")
    username = getattr(user, "username", None) or "알 수 없음"
    avatar = getattr(user, "avatar", None)
    avatar_url = None
    if include_avatar:
        try:
            avatar_url = avatar.url if avatar is not None else user.display_avatar.url
        except Exception:
            avatar_url = None

    lines = [
        f"표시 이름: {display_name}",
        f"사용자 이름: @{username}",
        f"계정 생성일: {_fmt_date(getattr(user, 'created_at', None))}",
    ]
    if avatar_url:
        lines.append(f"아바타: {avatar_url}")

    if member is not None:
        joined = getattr(member, "joined_at", None)
        if joined:
            lines.append(f"서버 가입일: {_fmt_date(joined)}")
        roles = [r for r in getattr(member, "roles", []) or [] if getattr(r, "name", "") and getattr(r, "name", "") != "@everyone"]
        # @everyone 제외하고, 역할 계층상 위쪽 역할만 이름으로 노출한다.
        roles = sorted(roles, key=lambda r: getattr(r, "position", 0), reverse=True)
        if roles:
            lines.append("서버 역할: " + ", ".join(r.name for r in roles[:20]))
            if len(roles) > 20:
                lines.append(f"  … 외 {len(roles) - 20}개 역할")
        elif guild is not None:
            lines.append("서버 역할: 없음")
    elif guild is not None:
        lines.append("서버 내 역할/가입일: 멤버 객체를 조회하지 못해 표시하지 않음")

    lines.extend(
        [
            "자기소개(bio), 현재 상태/활동, 비공개 연락처: 봇 API로 제공되지 않아 표시하지 않음.",
            "이 프로필은 서버에 공개된 정보와 계정 정보만 포함한다.",
        ]
    )
    return "\n".join(lines)


def _fmt_date(value) -> str:
    if value is None:
        return "알 수 없음"
    try:
        import discord

        return discord.utils.format_dt(value, "d")
    except Exception:
        return str(value)[:10]