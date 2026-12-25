import asyncio
import time
from types import SimpleNamespace

import pytest

from database import database as dbmod
from cogs.moderation import Moderation
from services.moderation import (
    check_moderation_permissions,
    detect_rule_violation,
    repeat_count_in_window,
)


def _member(member_id: int, name: str, positions: list[int], permissions: tuple[str, ...] = ()):
    roles = [SimpleNamespace(name="@everyone", position=0)]
    roles += [SimpleNamespace(name=f"역할{i}", position=p) for i, p in enumerate(positions)]
    perms = {p: True for p in permissions}
    return SimpleNamespace(
        id=member_id,
        display_name=name,
        mention=f"<@{member_id}>",
        guild_permissions=SimpleNamespace(**perms),
        roles=roles,
    )


def test_detects_spam_mentions_links_and_harassment():
    violations = detect_rule_violation(
        "체크 " + " ".join(f"https://x.com/{i}" for i in range(3)),
        link_count=3,
    )
    assert any(v.rule == "spam_links" for v in violations)

    violations = detect_rule_violation("@" * 1, mention_count=6)
    assert any(v.rule == "spam_mentions" for v in violations)

    violations = detect_rule_violation("이 자식아 죽어", repeat_count=1)
    assert any(v.rule == "harassment" and v.severity == "high" for v in violations)

    violations = detect_rule_violation("A" * 30)
    assert any(v.rule == "caps_spam" and v.severity == "low" for v in violations)


def test_detection_never_recommends_automatic_action():
    violations = detect_rule_violation("가만 안 둬", repeat_count=4)
    assert violations
    from services.moderation import default_action

    assert all(default_action(v) == "review" for v in violations)


def test_repeat_count_window_counts_only_recent_identical_messages():
    history = {}
    key = (1, 2)
    assert repeat_count_in_window(history, key, "도배", 100.0) == 1
    assert repeat_count_in_window(history, key, "도배", 110.0) == 2
    assert repeat_count_in_window(history, key, "다른 말", 120.0) == 1
    assert repeat_count_in_window(history, key, "도배", 121.0) == 3
    assert repeat_count_in_window(history, key, "도배", 141.0) == 2  # 100/110은 창 밖
    assert repeat_count_in_window(history, key, "도배", 200.0) == 1


def test_permission_check_allows_only_proper_hierarchy_and_permissions():
    actor = _member(1, "admin", [10], ("moderate_members", "kick_members", "ban_members"))
    bot = _member(2, "bot", [8])
    target = _member(3, "target", [5])

    ok, why = check_moderation_permissions(actor, target, bot, "timeout", guild_owner_id=999)
    assert ok, why

    higher = _member(4, "higher", [12])
    ok, why = check_moderation_permissions(actor, higher, bot, "kick", guild_owner_id=999)
    assert not ok and "역할" in why

    lower_bot = _member(5, "bot", [3])
    ok, why = check_moderation_permissions(actor, target, lower_bot, "kick", guild_owner_id=999)
    assert not ok and "봇" in why

    owner = _member(6, "owner", [50])
    ok, why = check_moderation_permissions(actor, owner, bot, "ban", guild_owner_id=6)
    assert not ok and "소유자" in why

    weak = _member(7, "weak", [10], ("kick_members",))
    ok, why = check_moderation_permissions(weak, target, bot, "timeout", guild_owner_id=999)
    assert not ok and "권한" in why

    ok, why = check_moderation_permissions(actor, target, bot, "removetimeout", guild_owner_id=999)
    assert ok, why
    ok, why = check_moderation_permissions(actor, higher, bot, "removetimeout", guild_owner_id=999)
    assert not ok and "역할" in why
    ok, why = check_moderation_permissions(actor, target, lower_bot, "removetimeout", guild_owner_id=999)
    assert not ok and "봇" in why


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "DATABASE_PATH", tmp_path / "test.db")
    database = dbmod.Database()
    yield database
    database.close_thread_connection()


def test_alarm_update_requires_owner_and_future_time(db):
    alarm_id = db.add_alarm(1, 2, time.time() + 100, "원래", 0)
    assert db.update_alarm(alarm_id, 1, fire_at=time.time() + 300, note="수정", repeat_seconds=86400)
    row = db.get_alarm(alarm_id, 1)
    assert row["note"] == "수정"
    assert row["repeat_seconds"] == 86400
    assert not db.update_alarm(alarm_id, 999, fire_at=time.time() + 400)
    assert not db.update_alarm(alarm_id, 1, fire_at=time.time() - 1)


def test_moderation_audit_and_review_persistence(db):
    action_id = db.record_moderation_action(
        guild_id=10,
        user_id=20,
        action="timeout",
        reason="도배",
        moderator_id=30,
        rule_code="spam_repeat",
        evidence="같은 메시지 3회",
        status="applied",
    )
    row = db.get_moderation_action(action_id)
    assert row["action"] == "timeout"
    assert row["status"] == "applied"
    assert db.list_moderation_actions(10, 10)[0]["id"] == action_id

    review_id = db.add_moderation_review(
        guild_id=10,
        user_id=20,
        rule_code="harassment",
        severity="high",
        excerpt="죽어",
        message_id=100,
        channel_id=200,
    )
    assert len(db.list_moderation_reviews(10, "open", 10)) == 1
    assert db.resolve_moderation_review(review_id, 30, "오탐")
    assert db.list_moderation_reviews(10, "open", 10) == []
    resolved = db.list_moderation_reviews(10, "resolved", 10)[0]
    assert resolved["moderator_id"] == 30
    assert resolved["note"] == "오탐"


def test_cog_uses_guild_member_for_bot_rank():
    actor = _member(1, "mod", [10], ("ban_members", "kick_members", "moderate_members"))
    bot = _member(2, "bot", [8])
    target = _member(3, "target", [5])
    higher = _member(4, "higher", [12])
    cog = Moderation(SimpleNamespace(user=SimpleNamespace(id=999)))
    guild = SimpleNamespace(me=bot, owner_id=999)
    interaction = SimpleNamespace(user=actor, guild=guild)

    ok, why = asyncio.run(cog._check_moderation(interaction, "timeout", target))
    assert ok, why

    guild.me = _member(5, "lowbot", [3])
    ok, why = asyncio.run(cog._check_moderation(interaction, "timeout", target))
    assert not ok and "봇" in why

    ok, why = asyncio.run(cog._check_moderation(interaction, "removetimeout", higher))
    assert not ok and "역할" in why


def test_resolve_review_is_scoped_to_guild(db):
    review_id = db.add_moderation_review(10, 20, "harassment", "high", "죽어", 100, 200)
    other_id = db.add_moderation_review(20, 21, "harassment", "high", "죽어", 101, 201)

    assert db.resolve_moderation_review(other_id, 30, "다른 길드", guild_id=10) is False
    assert db.list_moderation_reviews(20, "open", 10) != []
    assert db.resolve_moderation_review(review_id, 30, "정상", guild_id=10) is True
    assert db.resolve_moderation_review(other_id, 30, "정상", guild_id=20) is True
    assert db.list_moderation_reviews(20, "open", 10) == []