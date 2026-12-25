"""마인크래프트/정적 사이트 호스팅 제어 (엄격 허용 목록).

설계 원칙:
- 봇은 셸을 직접 실행하지 않는다. 별도로 분리된 호스트 에이전트(HTTP)에
  "정해진 작업"만 요청하고, 에이전트 쪽이 컨테이너/비특권 실행/자원 제한을 담당한다.
- 서버 ID, 마인크래프트 버전, RAM/디스크는 환경 설정/허용 목록으로 제한한다.
- 유료 리소스 생성·공개 포트·삭제/덮어쓰기는 이 모듈에서 자동으로 하지 않고
  운영자 확인과 별도 비용 안내를 전제로 한다(현 구현은 상태/시작/중지/로그/백업 조회).
- 실제 호스트/클라우드 계정/에이전트가 없으면 "미설정/미검증"으로 응답한다.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

SERVER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
DEFAULT_ALLOWED_VERSIONS = ("1.21.4", "1.21.1")
MIN_RAM_MB = 512
MIN_DISK_MB = 1024


class HostingUnavailable(RuntimeError):
    pass


class HostingValidationError(ValueError):
    pass


class HostingAgentError(RuntimeError):
    pass


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_optional_int(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _env_csv(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    raw = os.getenv(name, "")
    values = tuple(item.strip() for item in raw.split(",") if item.strip())
    return values or default


@dataclass(frozen=True)
class HostingSettings:
    enabled: bool
    control_url: str
    token: str
    allowed_versions: tuple[str, ...]
    max_ram_mb: int
    max_disk_mb: int
    port: int
    operator_role_id: int | None
    audit_channel_id: int

    @classmethod
    def from_env(cls) -> "HostingSettings":
        return cls(
            enabled=_env_bool("HOSTING_ENABLED", False),
            control_url=os.getenv("HOSTING_CONTROL_URL", "").strip().rstrip("/"),
            token=os.getenv("HOSTING_CONTROL_TOKEN", ""),
            allowed_versions=_env_csv("MINECRAFT_VERSION_ALLOWLIST", DEFAULT_ALLOWED_VERSIONS),
            max_ram_mb=_env_int("MINECRAFT_MAX_RAM_MB", 4096),
            max_disk_mb=_env_int("MINECRAFT_MAX_DISK_MB", 10240),
            port=_env_int("MINECRAFT_PORT", 25565),
            operator_role_id=_env_optional_int("HOSTING_OPERATOR_ROLE_ID"),
            audit_channel_id=_env_int("HOSTING_AUDIT_CHANNEL_ID", 0),
        )


SETTINGS = HostingSettings.from_env()


def unavailable_message() -> str:
    return (
        "호스팅 기능이 아직 구성되지 않았습니다. "
        "`HOSTING_ENABLED=true`, `HOSTING_CONTROL_URL`, `HOSTING_CONTROL_TOKEN`, "
        "마인크래프트 버전 허용 목록과 호스트 에이전트가 필요하며, 이 환경에는 실제 인프라/자격증 검증이 없습니다."
    )


def get_client() -> "HostingClient | None":
    if not SETTINGS.enabled or not SETTINGS.control_url or not SETTINGS.token:
        return None
    return HostingClient(SETTINGS)


def validate_start(server_id: str, version: str, ram_mb: int, disk_mb: int, settings: HostingSettings = SETTINGS) -> None:
    if not SERVER_ID_RE.match(server_id or ""):
        raise HostingValidationError("서버 ID는 영문/숫자/-/_ 조합 1~40자여야 합니다.")
    if version not in settings.allowed_versions:
        raise HostingValidationError(f"허용되지 않은 마인크래프트 버전입니다. 허용: {', '.join(settings.allowed_versions)}")
    if not (MIN_RAM_MB <= int(ram_mb) <= settings.max_ram_mb):
        raise HostingValidationError(f"RAM은 {MIN_RAM_MB}~{settings.max_ram_mb}MB 사이여야 합니다.")
    if not (MIN_DISK_MB <= int(disk_mb) <= settings.max_disk_mb):
        raise HostingValidationError(f"디스크는 {MIN_DISK_MB}~{settings.max_disk_mb}MB 사이여야 합니다.")


class HostingClient:
    """호스트 에이전트에 대한 좁은 범위의 클라이언트. 셸 명령/임의 경로를 받지 않는다."""

    def __init__(self, settings: HostingSettings, timeout: float = 10.0):
        self.settings = settings
        self.timeout = timeout

    def _call(self, action: str, **payload: Any) -> dict:
        body = {"action": action, "request_id": uuid.uuid4().hex, **payload}
        try:
            response = httpx.post(
                f"{self.settings.control_url}/v1/actions",
                headers={
                    "Authorization": f"Bearer {self.settings.token}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=self.timeout,
            )
        except httpx.TimeoutException as err:
            raise HostingAgentError("호스트 에이전트 응답이 시간 초과되었습니다.") from err
        except httpx.HTTPError as err:
            raise HostingAgentError(f"호스트 에이전트에 연결하지 못했습니다: {err.__class__.__name__}") from err

        if response.status_code == 401 or response.status_code == 403:
            raise HostingAgentError("호스트 에이전트 인증/권한이 거부되었습니다.")
        if response.status_code == 404:
            raise HostingAgentError("요청한 호스팅 작업/서버를 찾을 수 없습니다.")
        if response.status_code >= 500:
            raise HostingAgentError("호스트 에이전트에 서버 오류가 발생했습니다.")
        if response.status_code != 200:
            raise HostingAgentError(f"호스트 에이전트가 HTTP {response.status_code}를 반환했습니다.")

        try:
            data = response.json()
        except ValueError as err:
            raise HostingAgentError("호스트 에이전트 응답을 해석할 수 없습니다.") from err
        if not isinstance(data, dict) or not data.get("ok"):
            message = "요청이 거부되었습니다."
            if isinstance(data, dict):
                message = str(data.get("error") or message)
            raise HostingAgentError(message)
        return data

    def status(self, server_id: str) -> dict:
        return self._call("mc.status", server_id=server_id)

    def start(self, server_id: str, version: str, ram_mb: int, disk_mb: int) -> dict:
        validate_start(server_id, version, ram_mb, disk_mb, self.settings)
        return self._call(
            "mc.start",
            server_id=server_id,
            version=version,
            ram_mb=int(ram_mb),
            disk_mb=int(disk_mb),
            port=self.settings.port,
        )

    def stop(self, server_id: str) -> dict:
        return self._call("mc.stop", server_id=server_id)

    def logs(self, server_id: str, lines: int = 50) -> dict:
        lines = max(1, min(200, int(lines)))
        return self._call("mc.logs", server_id=server_id, lines=lines)

    def backup(self, server_id: str) -> dict:
        return self._call("mc.backup", server_id=server_id)