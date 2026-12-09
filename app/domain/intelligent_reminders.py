"""Deterministic scheduling primitives for the experimental reminders.

This module is intentionally independent from SQLAlchemy and Celery. It can
therefore be tested with a virtual clock and cannot write an activity by
itself. Regulatory deadlines are inputs supplied by Mobilic's existing
regulation engine; this module never invents or overrides them.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone as dt_timezone
from hashlib import sha256
from typing import Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo


DEFAULT_CONFIG = {
    "timezone": "Europe/Paris",
    "start_time": None,
    "end_time": None,
    "break_reminder_time": None,
    "break_duration_minutes": 60,
    "reminder_intervals_minutes": [5, 10],
    "manager_escalation_delay_minutes": 30,
    "work_days": [],
    "manager_alerts_enabled": False,
}

REMINDER_KINDS = {
    "service_start",
    "manager_service_start_escalation",
    "break_first",
    "break_second",
    "break_final",
    "manager_break_escalation",
    "break_legal_deadline",
    "break_resume",
    "service_end",
    "manager_service_end_escalation",
}


@dataclass(frozen=True)
class ReminderDecision:
    kind: str
    due_at: datetime
    idempotency_key: str
    payload: Dict[str, object]


def normalize_config(config: Optional[dict]) -> dict:
    """Validate user-editable settings without accepting legal thresholds."""

    value = dict(DEFAULT_CONFIG)
    if config is not None:
        if not isinstance(config, dict):
            raise ValueError("Reminder settings must be an object")
        value.update(
            {key: config[key] for key in DEFAULT_CONFIG if key in config}
        )

    if value["timezone"] != "Europe/Paris":
        raise ValueError("Only Europe/Paris is supported by this experiment")

    for field in ("start_time", "end_time", "break_reminder_time"):
        if value[field] not in (None, ""):
            value[field] = _parse_time(value[field], field).isoformat(
                timespec="minutes"
            )
        else:
            value[field] = None

    value["break_duration_minutes"] = int(value["break_duration_minutes"])
    if not 1 <= value["break_duration_minutes"] <= 240:
        raise ValueError("break_duration_minutes must be between 1 and 240")

    intervals = sorted(
        {int(item) for item in value["reminder_intervals_minutes"]}
    )
    if any(item < 1 or item > 120 for item in intervals):
        raise ValueError(
            "reminder intervals must be between 1 and 120 minutes"
        )
    value["reminder_intervals_minutes"] = intervals

    escalation = int(value["manager_escalation_delay_minutes"])
    if escalation < 1 or escalation > 240:
        raise ValueError("manager escalation delay is out of range")
    value["manager_escalation_delay_minutes"] = escalation

    work_days = sorted({int(day) for day in value["work_days"]})
    if any(day < 0 or day > 6 for day in work_days):
        raise ValueError("work_days must contain ISO weekday indexes 0..6")
    value["work_days"] = work_days

    if not isinstance(value["manager_alerts_enabled"], bool):
        raise ValueError("manager_alerts_enabled must be a boolean")
    return value


def next_local_time(
    after: datetime, configured_time: str, timezone: str
) -> datetime:
    """Return the next occurrence of a local wall-clock time."""

    tz = ZoneInfo(timezone)
    if after.tzinfo is None:
        after = after.replace(tzinfo=dt_timezone.utc)
    local_after = after.astimezone(tz)
    target = datetime.combine(
        local_after.date(),
        _parse_time(configured_time, "configured_time"),
        tzinfo=tz,
    )
    if target <= local_after:
        target += timedelta(days=1)
    return target


def build_idempotency_key(
    user_id: int, source_time: datetime, kind: str
) -> str:
    if kind not in REMINDER_KINDS:
        raise ValueError(f"Unknown reminder kind: {kind}")
    source = f"{user_id}:{source_time.isoformat()}:{kind}".encode("utf-8")
    return "intelligent-reminder:" + sha256(source).hexdigest()


def build_break_reminder_plan(
    user_id: int,
    work_start: datetime,
    first_reminder_at: datetime,
    legal_deadline: datetime,
    has_valid_break: bool = False,
) -> List[ReminderDecision]:
    """Build worker/manager reminders from actual work and legal timestamps.

    The default offsets reproduce the requested 5h/5h30/5h40 pattern when
    the existing regulation engine supplies a six-hour deadline. For a
    different legal deadline, the same safety ordering is retained.
    """

    if has_valid_break or legal_deadline <= work_start:
        return []

    candidates = [
        (
            "break_first",
            min(first_reminder_at, legal_deadline - timedelta(minutes=31)),
            "worker",
        ),
        ("break_second", legal_deadline - timedelta(minutes=30), "worker"),
        ("break_final", legal_deadline - timedelta(minutes=20), "worker"),
        (
            "manager_break_escalation",
            legal_deadline - timedelta(minutes=20),
            "manager",
        ),
        ("break_legal_deadline", legal_deadline, "worker"),
    ]

    decisions = []
    seen = set()
    for kind, due_at, audience in sorted(candidates, key=lambda item: item[1]):
        # Two audiences may legitimately receive distinct events at the same
        # instant (for example the worker's final reminder and the manager's
        # escalation). Deduplicate only an identical kind/time pair.
        candidate_key = (kind, due_at)
        if due_at < work_start or candidate_key in seen:
            continue
        seen.add(candidate_key)
        decisions.append(
            ReminderDecision(
                kind=kind,
                due_at=due_at,
                idempotency_key=build_idempotency_key(
                    user_id, work_start, kind
                ),
                payload={
                    "audience": audience,
                    "work_start": work_start.isoformat(),
                    "legal_deadline": legal_deadline.isoformat(),
                    "requires_confirmation": True,
                    "driver_safety": "Ne manipulez pas votre téléphone en conduisant.",
                },
            )
        )
    return decisions


def build_service_start_reminder_plan(
    user_id: int,
    scheduled_start: datetime,
    manager_escalation_delay_minutes: int = 30,
) -> List[ReminderDecision]:
    """Build worker and manager start proposals without starting a mission."""

    decisions = [
        ReminderDecision(
            kind="service_start",
            due_at=scheduled_start,
            idempotency_key=build_idempotency_key(
                user_id, scheduled_start, "service_start"
            ),
            payload={
                "requires_confirmation": True,
                "action": "open_start_service_flow",
                "scheduled_start": scheduled_start.isoformat(),
                "driver_safety": "Ne manipulez pas votre téléphone en conduisant.",
                "audience": "worker",
            },
        )
    ]
    manager_due_at = scheduled_start + timedelta(
        minutes=int(manager_escalation_delay_minutes)
    )
    decisions.append(
        ReminderDecision(
            kind="manager_service_start_escalation",
            due_at=manager_due_at,
            idempotency_key=build_idempotency_key(
                user_id, scheduled_start, "manager_service_start_escalation"
            ),
            payload={
                "requires_confirmation": True,
                "audience": "manager",
                "scheduled_start": scheduled_start.isoformat(),
                "driver_safety": "Ne manipulez pas votre téléphone en conduisant.",
            },
        )
    )
    return decisions


def build_service_reminder_plan(
    user_id: int,
    work_start: datetime,
    expected_end: datetime,
    reminder_intervals_minutes: Iterable[int],
    manager_escalation_delay_minutes: int = 30,
) -> List[ReminderDecision]:
    """Build end-of-service reminders without closing a mission automatically."""

    decisions = [
        ReminderDecision(
            kind="service_end",
            due_at=expected_end,
            idempotency_key=build_idempotency_key(
                user_id, work_start, "service_end"
            ),
            payload={
                "requires_confirmation": True,
                "action": "open_end_service_flow",
                "audience": "worker",
                "work_start": work_start.isoformat(),
                "driver_safety": "Ne manipulez pas votre téléphone en conduisant.",
            },
        )
    ]
    for minutes in reminder_intervals_minutes:
        due_at = expected_end + timedelta(minutes=int(minutes))
        decisions.append(
            ReminderDecision(
                kind="service_end",
                due_at=due_at,
                idempotency_key=build_idempotency_key(
                    user_id,
                    work_start + timedelta(minutes=int(minutes)),
                    "service_end",
                ),
                payload={
                    "requires_confirmation": True,
                    "action": "open_end_service_flow",
                    "audience": "worker",
                    "work_start": work_start.isoformat(),
                    "driver_safety": "Ne manipulez pas votre téléphone en conduisant.",
                },
            )
        )
    manager_due_at = expected_end + timedelta(
        minutes=int(manager_escalation_delay_minutes)
    )
    decisions.append(
        ReminderDecision(
            kind="manager_service_end_escalation",
            due_at=manager_due_at,
            idempotency_key=build_idempotency_key(
                user_id, work_start, "manager_service_end_escalation"
            ),
            payload={
                "requires_confirmation": True,
                "audience": "manager",
                "expected_end": expected_end.isoformat(),
                "work_start": work_start.isoformat(),
                "driver_safety": "Ne manipulez pas votre téléphone en conduisant.",
            },
        )
    )
    return decisions


def _parse_time(value: str, field: str) -> time:
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
        return time(hour=hour, minute=minute)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError(f"{field} must use HH:MM format") from exc
