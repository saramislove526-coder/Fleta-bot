import socket
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services import media


def _user(**kwargs):
    base = dict(
        display_name="테스트유저",
        username="tester",
        created_at=datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        avatar=SimpleNamespace(url="https://cdn.discordapp.com/avatars/1/abc.png"),
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _member(**kwargs):
    base = dict(
        joined_at=datetime(2024, 3, 4, 5, 6, 7, tzinfo=timezone.utc),
        roles=[
            SimpleNamespace(name="@everyone", position=0),
            SimpleNamespace(name="Member", position=2),
            SimpleNamespace(name="Admin", position=10),
        ],
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_private_and_metadata_hosts_are_blocked():
    assert media._is_public_host("93.184.216.34") is True
    for host in (
        "127.0.0.1",
        "10.0.0.5",
        "169.254.169.254",
        "::1",
        "localhost",
        "printer.local",
        "metadata.google.internal",
    ):
        assert media._is_public_host(host) is False


def test_dns_result_must_be_global():
    with patch.object(
        socket,
        "getaddrinfo",
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0))],
    ):
        assert media._is_public_host("rebind.example.com") is False

    with patch.object(
        socket,
        "getaddrinfo",
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    ):
        assert media._is_public_host("cdn.example.com") is True


def test_download_image_rejects_private_url_without_network():
    with pytest.raises(media.ImageError) as exc:
        media.download_image("https://127.0.0.1/secret.png")
    assert exc.value.reason == "private_network"


def test_load_images_converts_to_data_url_and_reports_failures():
    with patch.object(
        media,
        "download_image",
        side_effect=[ (b"\x89PNG\r\n", "image/png"), media.ImageError("너무 큼", "too_large") ],
    ):
        loaded, failures = media.load_images(
            ["https://cdn.discordapp.com/a.png", "https://cdn.discordapp.com/b.png"]
        )
    assert len(loaded) == 1
    assert loaded[0].data_url.startswith("data:image/png;base64,")
    assert loaded[0].size == 6
    assert failures[0][1] == "너무 큼"
    assert "일부 이미지" in media.images_note(failures)


def test_profile_text_only_uses_accessible_fields():
    text = media.profile_text(_user(), _member(), SimpleNamespace(name="테스트 서버"))
    assert "표시 이름: 테스트유저" in text
    assert "사용자 이름: @tester" in text
    assert "서버 가입일" in text
    assert "Admin" in text
    assert "Member" in text
    assert "@everyone" not in text
    assert "자기소개(bio)" in text
    assert "현재 상태/활동" in text


def test_profile_text_does_not_claim_private_bio_or_status():
    text = media.profile_text(_user(), None, None)
    assert "자기소개(bio)" in text
    assert "봇 API로 제공되지 않아" in text
    assert "역할" not in text or "조회하지 못해" in text