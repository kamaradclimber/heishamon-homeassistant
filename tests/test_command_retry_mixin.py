"""Tests for the shared optimistic command/retry contract."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.aquarea.retry_mixin import CommandRetryMixin, MQTTCommand


class FakeCommandEntity(CommandRetryMixin):
    """Minimal entity-like host for the mixin."""

    MAX_RETRIES = 1

    def __init__(self):
        super().__init__()
        self.hass = object()
        self.name = "test command"
        self.states_written = 0

    def async_write_ha_state(self):
        self.states_written += 1


@pytest.mark.asyncio
async def test_stale_report_does_not_replace_pending_desired_value():
    entity = FakeCommandEntity()
    entity.verify_command_confirmation("old", "register")
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(
            "new", "register", MQTTCommand("commands/set", "new")
        )
        assert entity.command_state["status"] == "pending"
        assert entity.verify_command_confirmation("old", "register") is False
        assert entity.command_state["stale_reports"] == 1
        assert entity.verify_command_confirmation("new", "register") is True

    assert publish.await_count == 1
    assert entity.command_state["status"] == "confirmed"
    assert entity._pending_command is None


@pytest.mark.asyncio
async def test_same_reported_value_does_not_publish_or_retry():
    entity = FakeCommandEntity()
    entity.verify_command_confirmation(7, "register")
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(7, "register", MQTTCommand("commands/set", 7))

    publish.assert_not_awaited()
    assert entity.command_state["status"] == "confirmed"
    assert entity._retry_task is None


@pytest.mark.asyncio
async def test_missing_readback_is_sent_once_without_retry():
    entity = FakeCommandEntity()
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(
            "desired", "never-seen", MQTTCommand("commands/set", "payload")
        )
        assert entity.command_state["status"] == "optimistic"
        assert entity.verify_command_confirmation("desired", "never-seen")

    publish.assert_awaited_once()
    assert entity.command_state["status"] == "confirmed"
    assert entity._retry_task is None


@pytest.mark.asyncio
async def test_retry_replays_payload_without_calling_entity_setter():
    entity = FakeCommandEntity()
    entity.verify_command_confirmation("old", "register")
    entity._calculate_retry_delay = lambda: 0
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(
            "new", "register", MQTTCommand("commands/set", "exact-payload")
        )
        await asyncio.sleep(0.01)

    assert publish.await_count == 2  # original publish + one direct retry
    assert [call.args[1:3] for call in publish.await_args_list] == [
        ("commands/set", "exact-payload"),
        ("commands/set", "exact-payload"),
    ]
    assert entity.command_state["status"] == "failed"
    assert entity._pending_command is None


@pytest.mark.asyncio
async def test_independent_register_commands_keep_separate_retries():
    entity = FakeCommandEntity()
    entity.verify_command_confirmation("off", "mode")
    entity.verify_command_confirmation(45, "temperature")
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(
            "on", "mode", MQTTCommand("commands/mode", "on")
        )
        await entity.async_send_command(
            50, "temperature", MQTTCommand("commands/temperature", "50")
        )

        assert set(entity._pending_commands) == {"mode", "temperature"}
        assert entity.verify_command_confirmation("on", "mode")
        assert entity.verify_command_confirmation(50, "temperature")

    assert entity._pending_commands == {}
    assert entity.command_state["state_key"] == "temperature"
    assert entity.command_state["status"] == "confirmed"


@pytest.mark.asyncio
async def test_unrelated_report_does_not_confirm_optimistic_command():
    entity = FakeCommandEntity()
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(
            True, "switch-state", MQTTCommand("commands/set", "1")
        )
        entity.verify_command_confirmation(True, "other-register")

    assert entity.command_state["status"] == "optimistic"


@pytest.mark.asyncio
async def test_reverting_while_command_in_flight_still_publishes_revert():
    entity = FakeCommandEntity()
    entity.verify_command_confirmation(31, "register")
    publish = AsyncMock()

    with patch("custom_components.aquarea.retry_mixin.async_publish", publish):
        await entity.async_send_command(
            32, "register", MQTTCommand("commands/set", "32")
        )
        await entity.async_send_command(
            31, "register", MQTTCommand("commands/set", "31")
        )

        assert [call.args[2] for call in publish.await_args_list] == ["32", "31"]
        assert entity.command_state["status"] == "pending"
        assert entity.verify_command_confirmation(32, "register") is False
        assert entity.verify_command_confirmation(31, "register") is True

    assert entity.command_state["status"] == "confirmed"
    assert entity.command_state["desired"] == 31
