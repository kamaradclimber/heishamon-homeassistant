"""Optimistic command state and MQTT retry support for HeishaMon entities."""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from homeassistant.components.mqtt.client import async_publish

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class MQTTCommand:
    """A command that can be safely replayed without re-entering an entity setter."""

    topic: str
    payload: Any
    qos: int = 0
    retain: bool = False
    encoding: str = "utf-8"
    delay_after: float = 0.0


@dataclass
class PendingCommand:
    """A command awaiting a state report."""

    expected_value: Any
    state_key: str
    commands: tuple[MQTTCommand, ...]
    sent_at: float
    retry_count: int = 0
    tolerance: Optional[float] = None
    previous_value: Any = None
    received_values: list[Any] = field(default_factory=list)


class CommandRetryMixin:
    """Keep optimistic desired state and retry MQTT commands with readback.

    Entity setters pass the exact MQTT command(s) to :meth:`async_send_command`.
    Retries replay those commands directly instead of calling setters again. Each
    report handler calls :meth:`verify_command_confirmation` *before* replacing
    the displayed value; stale reports can therefore be ignored consistently.
    Pending commands are tracked per report key so independent controls on one
    entity (for example DHW mode and DHW target temperature) do not cancel each
    other's retry state.
    """

    RETRY_TIMEOUT = 10.0
    RETRY_JITTER = 2.0
    MAX_RETRIES = 3

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pending_commands: dict[str, PendingCommand] = {}
        self._retry_tasks: dict[str, asyncio.Task] = {}
        self._reported_command_values: dict[str, Any] = {}
        self._desired_command_values: dict[str, Any] = {}
        self._command_statuses: dict[str, str] = {}
        self._command_errors: dict[str, str] = {}
        self._command_stale_reports: dict[str, int] = {}
        self._latest_command_key: str | None = None
        self._total_retries = 0
        self._failed_commands = 0
        self._last_retry_time: Optional[datetime] = None

    @property
    def _pending_command(self) -> PendingCommand | None:
        """Compatibility view of one pending command, useful to tests/debuggers."""
        if self._latest_command_key in self._pending_commands:
            return self._pending_commands[self._latest_command_key]
        return next(iter(self._pending_commands.values()), None)

    @property
    def _retry_task(self) -> asyncio.Task | None:
        """Compatibility view of one retry task."""
        if self._latest_command_key in self._retry_tasks:
            return self._retry_tasks[self._latest_command_key]
        return next(iter(self._retry_tasks.values()), None)

    async def async_send_command(
        self,
        expected_value: Any,
        state_key: str,
        commands: MQTTCommand | tuple[MQTTCommand, ...] | list[MQTTCommand],
        tolerance: Optional[float] = None,
        *,
        retryable: bool = True,
    ) -> None:
        """Optimistically update and send a command, retrying from its payload.

        ``state_key`` identifies the report stream used to confirm this command.
        Pass the same key to :meth:`verify_command_confirmation`. If no report
        has ever been seen for that stream, the command is sent once and treated
        as optimistic: retrying without evidence of a usable readback only emits
        misleading warnings (e.g. HeishaMon installer topic groups disabled).
        """
        if isinstance(commands, MQTTCommand):
            commands = (commands,)
        else:
            commands = tuple(commands)
        self._latest_command_key = state_key

        if not commands:
            self._cancel_pending_command(state_key)
            self._desired_command_values[state_key] = expected_value
            self._command_statuses[state_key] = "confirmed"
            self._command_errors.pop(state_key, None)
            self.async_write_ha_state()
            return

        previous_value = self._reported_command_values.get(state_key)

        # An in-flight command may still land after the last report.
        if (
            state_key not in self._pending_commands
            and state_key in self._reported_command_values
            and self._values_match(previous_value, expected_value, tolerance)
        ):
            self._cancel_pending_command(state_key)
            self._desired_command_values[state_key] = expected_value
            self._command_statuses[state_key] = "confirmed"
            self._command_errors.pop(state_key, None)
            self.async_write_ha_state()
            return

        self._cancel_pending_command(state_key)
        self._desired_command_values[state_key] = expected_value
        self._command_errors.pop(state_key, None)
        # The subscription may be disabled or have no state topic. Do not retry
        # blindly when no readback has ever reached this entity.
        if not retryable or state_key not in self._reported_command_values:
            self._command_statuses[state_key] = "optimistic"
            await self._publish_commands(commands)
            self.async_write_ha_state()
            return

        self._command_statuses[state_key] = "pending"
        pending = PendingCommand(
            expected_value=expected_value,
            state_key=state_key,
            commands=commands,
            sent_at=asyncio.get_running_loop().time(),
            tolerance=tolerance,
            previous_value=previous_value,
        )
        self._pending_commands[state_key] = pending
        await self._schedule_retry(state_key)
        await self._publish_commands(commands)
        self.async_write_ha_state()

    async def async_send_unconfirmed_command(
        self, commands: MQTTCommand | tuple[MQTTCommand, ...] | list[MQTTCommand]
    ) -> None:
        """Publish a write-only/action command without state tracking or retries."""
        if isinstance(commands, MQTTCommand):
            commands = (commands,)
        await self._publish_commands(tuple(commands))

    async def _publish_commands(self, commands: tuple[MQTTCommand, ...]) -> None:
        for command in commands:
            await async_publish(
                self.hass,
                command.topic,
                command.payload,
                command.qos,
                command.retain,
                command.encoding,
            )
            if command.delay_after:
                await asyncio.sleep(command.delay_after)

    def verify_command_confirmation(
        self, received_value: Any, state_key: str = "default"
    ) -> bool:
        """Record a report and return whether the entity should display it.

        A report equal to the value from before the command is treated as a stale
        echo while the command is pending. Call this before assigning the entity
        attribute. Reports for unrelated state keys never confirm a command.
        """
        self._reported_command_values[state_key] = received_value
        pending = self._pending_commands.get(state_key)
        if pending is None:
            desired = self._desired_command_values.get(state_key)
            status = self._command_statuses.get(state_key)
            matches_desired = self._values_match(received_value, desired, None)
            if status == "failed":
                if not matches_desired:
                    return False
                self._command_statuses[state_key] = "confirmed"
                self._command_errors.pop(state_key, None)
            elif status == "optimistic":
                if matches_desired:
                    self._command_statuses[state_key] = "confirmed"
                    self._command_errors.pop(state_key, None)
                else:
                    self._command_statuses[state_key] = "failed"
                    self._command_errors[state_key] = (
                        f"Expected {desired}; received {received_value}"
                    )
                    self._failed_commands += 1
                    _LOGGER.warning(
                        "%s: Command disagrees with state report (expected: %s, received: %s)",
                        self.name,
                        desired,
                        received_value,
                    )
            elif status == "confirmed" and not matches_desired:
                # The value changed outside this entity after confirmation;
                # adopt the new readback as authoritative.
                self._desired_command_values.pop(state_key, None)
                self._command_statuses[state_key] = "idle"
            return True

        if self._values_match(
            received_value, pending.expected_value, pending.tolerance
        ):
            _LOGGER.debug(
                "%s: Command confirmed (expected: %s, received: %s, retries: %s)",
                self.name,
                pending.expected_value,
                received_value,
                pending.retry_count,
            )
            self._command_statuses[state_key] = "confirmed"
            self._command_errors.pop(state_key, None)
            self._cancel_pending_command(state_key)
            return True

        if self._values_match(
            received_value, pending.previous_value, pending.tolerance
        ):
            self._command_stale_reports[state_key] = (
                self._command_stale_reports.get(state_key, 0) + 1
            )
            self.async_write_ha_state()
            _LOGGER.debug(
                "%s: Ignoring stale state report %s while waiting for %s",
                self.name,
                received_value,
                pending.expected_value,
            )
            return False

        pending.received_values.append(received_value)
        self._command_errors[state_key] = (
            f"Expected {pending.expected_value}; received {received_value}"
        )
        self.async_write_ha_state()
        _LOGGER.debug(
            "%s: Received %s while waiting for %s; retaining the desired value",
            self.name,
            received_value,
            pending.expected_value,
        )
        return False

    def _values_match(
        self, value1: Any, value2: Any, tolerance: Optional[float]
    ) -> bool:
        """Compare values, optionally allowing a numeric tolerance."""
        if (
            tolerance is not None
            and isinstance(value1, (int, float))
            and isinstance(value2, (int, float))
        ):
            return abs(float(value1) - float(value2)) <= tolerance
        return value1 == value2

    async def _schedule_retry(self, state_key: str) -> None:
        current_task = self._retry_tasks.get(state_key)
        if current_task is not None and current_task is not asyncio.current_task():
            current_task.cancel()
        delay = self._calculate_retry_delay()
        self._retry_tasks[state_key] = asyncio.create_task(
            self._execute_retry(state_key, delay)
        )

    def _calculate_retry_delay(self) -> float:
        return self.RETRY_TIMEOUT + random.uniform(
            -self.RETRY_JITTER / 2, self.RETRY_JITTER / 2
        )

    async def _execute_retry(self, state_key: str, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            pending = self._pending_commands.get(state_key)
            if pending is None:
                return

            if pending.retry_count >= self.MAX_RETRIES:
                if pending.received_values:
                    detail = (
                        f"received {len(pending.received_values)} state updates: "
                        f"{pending.received_values}"
                    )
                else:
                    detail = "no matching state update received"
                self._command_statuses[state_key] = "failed"
                self._command_errors[state_key] = detail
                self._failed_commands += 1
                _LOGGER.warning(
                    "%s: Command failed after %s retries (expected: %s, %s)",
                    self.name,
                    self.MAX_RETRIES,
                    pending.expected_value,
                    detail,
                )
                self._cancel_pending_command(state_key, keep_status=True)
                self.async_write_ha_state()
                return

            pending.retry_count += 1
            self._total_retries += 1
            self._last_retry_time = datetime.now()
            _LOGGER.info(
                "%s: Retrying command (attempt %s/%s, expected value: %s)",
                self.name,
                pending.retry_count,
                self.MAX_RETRIES,
                pending.expected_value,
            )
            await self._publish_commands(pending.commands)
            if self._pending_commands.get(state_key) is pending:
                await self._schedule_retry(state_key)
        except asyncio.CancelledError:
            pass
        except Exception as err:
            _LOGGER.exception("%s: Error during command retry", self.name)
            if state_key in self._pending_commands:
                self._command_errors[state_key] = f"Retry publish failed: {err}"
                await self._schedule_retry(state_key)
                self.async_write_ha_state()

    def _cancel_pending_command(
        self, state_key: str | None = None, *, keep_status: bool = False
    ) -> None:
        """Cancel one register's retry or all retries during entity removal."""
        keys = (
            [state_key]
            if state_key is not None
            else list(set(self._pending_commands) | set(self._retry_tasks))
        )
        for key in keys:
            self._pending_commands.pop(key, None)
            task = self._retry_tasks.pop(key, None)
            if task is not None:
                task.cancel()
            if not keep_status and self._command_statuses.get(key) == "pending":
                self._command_statuses[key] = "idle"

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_pending_command()
        await super().async_will_remove_from_hass()

    @property
    def command_state(self) -> dict[str, Any]:
        """Return a safe snapshot of the most recently commanded register."""
        key = self._latest_command_key
        if key is None:
            return {
                "status": "idle",
                "desired": None,
                "pending": False,
                "attempts": 0,
                "last_error": None,
                "stale_reports": 0,
            }
        pending = self._pending_commands.get(key)
        return {
            "state_key": key,
            "status": self._command_statuses.get(key, "idle"),
            "desired": self._desired_command_values.get(key),
            "pending": pending is not None,
            "attempts": pending.retry_count if pending else 0,
            "last_error": self._command_errors.get(key),
            "stale_reports": self._command_stale_reports.get(key, 0),
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose command outcomes without adding more entities."""
        base_attrs = {}
        if hasattr(super(), "extra_state_attributes"):
            parent_attrs = super().extra_state_attributes
            if parent_attrs is not None:
                base_attrs = parent_attrs

        command_state = self.command_state
        register_states = {
            key: {
                "status": status,
                "desired": str(self._desired_command_values.get(key)),
                "pending": key in self._pending_commands,
                "last_error": self._command_errors.get(key),
                "stale_reports": self._command_stale_reports.get(key, 0),
            }
            for key, status in self._command_statuses.items()
        }
        attrs = {
            "command_status": command_state["status"],
            "command_pending": bool(self._pending_commands),
            "command_failed_commands": self._failed_commands,
            "command_total_retries": self._total_retries,
            "command_stale_reports": command_state["stale_reports"],
            "command_registers": register_states,
            "retry_total_retries": self._total_retries,
            "retry_failed_commands": self._failed_commands,
            "retry_pending_command": bool(self._pending_commands),
        }
        if command_state["desired"] is not None:
            attrs["command_desired_value"] = str(command_state["desired"])
        if command_state["last_error"] is not None:
            attrs["command_last_error"] = command_state["last_error"]
        if self._last_retry_time is not None:
            attrs["command_last_retry_time"] = self._last_retry_time.isoformat()
            attrs["retry_last_retry_time"] = self._last_retry_time.isoformat()
        if self._pending_commands:
            key, pending = next(reversed(self._pending_commands.items()))
            attrs["command_pending_attempts"] = pending.retry_count
            attrs["retry_pending_value"] = str(pending.expected_value)
            attrs["retry_pending_attempts"] = pending.retry_count
        return {**base_attrs, **attrs}
