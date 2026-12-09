"""Opt-in delivery adapter for the intelligent reminder prototype."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app import app, db
from app.domain.intelligent_reminders import (
    build_break_reminder_plan,
    build_service_start_reminder_plan,
    build_service_reminder_plan,
    normalize_config,
)
from app.domain.push_notification import send_push_notification
from app.helpers.celery import celery
from app.models.company import Company
from app.models.employment import Employment, EmploymentRequestValidationStatus
from app.models.activity import Activity, ActivityType
from app.models.mission import Mission
from app.models.user import User
from app.models.user import UserAccountStatus
from app.models.intelligent_notification import (
    IntelligentNotificationEvent,
    IntelligentNotificationSettings,
)
from app.models.regulation_check import RegulationCheck, RegulationCheckType
from app.domain.regulations_helper import resolve_variables
from app.domain.regulations import get_default_business
from sqlalchemy import desc, or_
from sqlalchemy.dialects.postgresql import insert

REMINDER_RETENTION_DAYS = 7


def get_intelligent_settings(company_id):
    # This function is called from inside activity transactions. Reading the
    # opt-in flag must not flush a newly-created Activity before the caller's
    # existing transaction reaches its normal flush/commit point.
    with db.session.no_autoflush:
        settings = IntelligentNotificationSettings.query.filter_by(
            company_id=company_id
        ).one_or_none()
    if settings is None:
        return False, normalize_config(None)
    return settings.enabled, normalize_config(settings.config)


def schedule_break_reminders(
    company_id,
    user_id,
    work_start,
    first_reminder_at,
    legal_deadline,
    has_valid_break=False,
):
    """Persist and enqueue a plan; never creates or edits a Mobilic activity."""

    enabled, _ = get_intelligent_settings(company_id)
    if not enabled:
        return []

    decisions = build_break_reminder_plan(
        user_id=user_id,
        work_start=work_start,
        first_reminder_at=first_reminder_at,
        legal_deadline=legal_deadline,
        has_valid_break=has_valid_break,
    )
    _cancel_stale_plans(company_id, user_id, work_start)
    _persist_decisions(company_id, user_id, decisions)
    return decisions


def schedule_service_start_reminder(
    company_id, user_id, scheduled_start, manager_escalation_delay_minutes=30
):
    """Persist a start-of-day reminder; it never starts a mission itself."""

    enabled, _ = get_intelligent_settings(company_id)
    if not enabled:
        return []
    decisions = build_service_start_reminder_plan(
        user_id,
        scheduled_start,
        manager_escalation_delay_minutes=manager_escalation_delay_minutes,
    )
    _persist_decisions(company_id, user_id, decisions)
    return decisions


@celery.task()
def schedule_daily_service_start_reminders(now=None):
    """Queue today's configurable start reminder for active employees.

    The task is safe to run repeatedly because event idempotency prevents
    duplicate worker or manager notifications.
    """

    with app.app_context():
        now_utc = now or datetime.now(timezone.utc)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        queued = 0
        for settings in IntelligentNotificationSettings.query.filter_by(
            enabled=True
        ).all():
            config = normalize_config(settings.config)
            local_now = now_utc.astimezone(ZoneInfo(config["timezone"]))
            if (
                not config["start_time"]
                or local_now.weekday() not in config["work_days"]
            ):
                continue
            scheduled_start = datetime.combine(
                local_now.date(),
                time.fromisoformat(config["start_time"]),
                tzinfo=local_now.tzinfo,
            )
            if (
                not scheduled_start
                <= local_now
                < scheduled_start + timedelta(minutes=15)
            ):
                continue
            employments = Employment.query.filter(
                Employment.company_id == settings.company_id,
                Employment.user_id.isnot(None),
                Employment.start_date <= local_now.date(),
                Employment.dismissed_at.is_(None),
                Employment.has_admin_rights.is_(False),
                or_(
                    Employment.end_date.is_(None),
                    Employment.end_date >= local_now.date(),
                ),
                Employment.validation_status
                == EmploymentRequestValidationStatus.APPROVED,
            ).all()
            seen_users = set()
            for employment in employments:
                if employment.user_id in seen_users:
                    continue
                seen_users.add(employment.user_id)
                decisions = schedule_service_start_reminder(
                    settings.company_id,
                    employment.user_id,
                    scheduled_start,
                    config["manager_escalation_delay_minutes"],
                )
                queued += len(decisions)
        db.session.commit()
        return queued


def schedule_intelligent_reminders_for_activity(activity):
    """Bridge an actual Mobilic work activity to the opt-in planner.

    The regulation deadline is read from Mobilic's current regulation data;
    if it cannot be resolved, this experimental path does nothing and the
    existing production break-alert path remains untouched.
    """

    if activity.end_time:
        return []

    from app.jobs.break_alert import WORK_ACTIVITY_TYPES

    if activity.type not in WORK_ACTIVITY_TYPES:
        return []

    company_id = activity.mission.company_id
    enabled, config = get_intelligent_settings(company_id)
    if not enabled:
        return []

    with db.session.begin_nested():
        return _schedule_activity_reminders(activity, config)


def _schedule_activity_reminders(activity, config):
    from app.jobs.break_alert import get_uninterrupted_work_start

    company_id = activity.mission.company_id
    work_start = get_uninterrupted_work_start(
        activity.user, activity.mission, activity.start_time
    )
    legal_deadline = _legal_deadline_for_activity(activity, work_start)
    decisions = []
    if legal_deadline is not None:
        first_reminder_at = (
            _configured_break_time(
                work_start, config["break_reminder_time"], config["timezone"]
            )
            if config["break_reminder_time"]
            else legal_deadline - timedelta(minutes=60)
        )
        decisions = schedule_break_reminders(
            company_id=company_id,
            user_id=activity.user_id,
            work_start=work_start,
            first_reminder_at=first_reminder_at,
            legal_deadline=legal_deadline,
        )
    if not config["end_time"]:
        return decisions

    service_start = activity.mission.activities_for(activity.user)[
        0
    ].start_time
    expected_end = _configured_service_end(
        service_start, config["end_time"], config["timezone"]
    )
    if expected_end is None:
        return decisions
    end_decisions = build_service_reminder_plan(
        user_id=activity.user_id,
        work_start=service_start,
        expected_end=expected_end,
        reminder_intervals_minutes=config["reminder_intervals_minutes"],
        manager_escalation_delay_minutes=config[
            "manager_escalation_delay_minutes"
        ],
    )
    _persist_decisions(
        company_id, activity.user_id, end_decisions, activity.mission_id
    )
    return decisions + end_decisions


def _persist_decisions(company_id, user_id, decisions, mission_id=None):
    _, config = get_intelligent_settings(company_id)
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    for decision in decisions:
        due_at = decision.due_at
        if due_at.tzinfo is None:
            due_at = due_at.replace(tzinfo=timezone.utc)
        if due_at < cutoff:
            continue
        if (
            decision.payload.get("audience") == "manager"
            and not config["manager_alerts_enabled"]
        ):
            continue
        recipient_ids = _recipient_ids_for_decision(
            company_id, user_id, decision
        )
        for recipient_id in recipient_ids:
            payload = dict(decision.payload or {})
            payload["worker_user_id"] = user_id
            if mission_id is not None:
                payload["mission_id"] = mission_id
            key = f"{decision.idempotency_key}:company:{company_id}:recipient:{recipient_id}"
            statement = (
                insert(IntelligentNotificationEvent)
                .values(
                    company_id=company_id,
                    user_id=recipient_id,
                    kind=decision.kind,
                    status="scheduled",
                    idempotency_key=key,
                    scheduled_for=decision.due_at,
                    payload=payload,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        IntelligentNotificationEvent.idempotency_key
                    ]
                )
            )
            db.session.execute(statement)


def _recipient_ids_for_decision(company_id, worker_id, decision):
    if (decision.payload or {}).get("audience") != "manager":
        return [worker_id]
    company = Company.query.get(company_id)
    if company is None:
        return []
    today = date.today()
    return [
        manager.id
        for manager in company.get_admins(today, today)
        if manager.has_activated_email
        and manager.status == UserAccountStatus.ACTIVE
    ]


def _cancel_stale_plans(company_id, user_id, work_start):
    for event in IntelligentNotificationEvent.query.filter_by(
        company_id=company_id, status="scheduled"
    ).all():
        event_worker_id = (event.payload or {}).get(
            "worker_user_id", event.user_id
        )
        if event_worker_id != user_id:
            continue
        if event.kind in {"service_start", "manager_service_start_escalation"}:
            event.status = "cancelled"
            continue
        if event.kind in {"service_end", "manager_service_end_escalation"}:
            continue
        previous_work_start = (event.payload or {}).get("work_start")
        if (
            previous_work_start
            and previous_work_start != work_start.isoformat()
        ):
            event.status = "cancelled"


def _legal_deadline_for_activity(activity, work_start):
    employment = (
        Employment.query.filter_by(
            user_id=activity.user_id, company_id=activity.mission.company_id
        )
        .order_by(desc(Employment.creation_time))
        .first()
    )
    company = Company.query.get(activity.mission.company_id)
    business = (
        employment.business
        if employment and employment.business
        else company.business
    )
    if business is None:
        business = get_default_business()
    if business is None:
        return None
    local_day = (
        work_start.replace(tzinfo=work_start.tzinfo or timezone.utc)
        .astimezone(ZoneInfo("Europe/Paris"))
        .date()
    )
    checks = RegulationCheck.query.filter(
        RegulationCheck.type.in_(
            [
                RegulationCheckType.ENOUGH_BREAK,
                RegulationCheckType.MAXIMUM_UNINTERRUPTED_WORK_TIME,
            ]
        ),
        RegulationCheck.date_application_start <= local_day,
        or_(
            RegulationCheck.date_application_end.is_(None),
            RegulationCheck.date_application_end >= local_day,
        ),
    ).all()
    limits = [
        resolve_variables(check.variables, business).get(
            "MAXIMUM_DURATION_OF_UNINTERRUPTED_WORK_IN_HOURS"
        )
        for check in checks
        if check.variables
    ]
    hours = [
        float(limit)
        for limit in limits
        if limit is not None and float(limit) > 0
    ]
    return work_start + timedelta(hours=min(hours)) if hours else None


def _configured_break_time(work_start, configured_time, timezone_name):
    return _configured_local_time(
        work_start, configured_time, timezone_name, 5
    )


def _configured_service_end(work_start, configured_time, timezone_name):
    return _configured_local_time(
        work_start, configured_time, timezone_name, None
    )


def _configured_local_time(
    work_start, configured_time, timezone_name, fallback_hours
):
    tz = ZoneInfo(timezone_name)
    aware_start = (
        work_start.replace(tzinfo=timezone.utc)
        if work_start.tzinfo is None
        else work_start
    )
    local_start = aware_start.astimezone(tz)
    hour, minute = (int(part) for part in configured_time.split(":", 1))
    candidate = datetime.combine(
        local_start.date(), time(hour=hour, minute=minute), tzinfo=tz
    )
    if candidate <= local_start:
        if fallback_hours is None:
            return None
        candidate = aware_start + timedelta(hours=fallback_hours)
    if work_start.tzinfo is None:
        return candidate.astimezone(timezone.utc).replace(tzinfo=None)
    return candidate


@celery.task()
def deliver_due_intelligent_reminders():
    """Deliver committed events; overlapping runs skip rows already claimed."""
    with app.app_context():
        now = datetime.now(timezone.utc)
        IntelligentNotificationEvent.query.filter(
            IntelligentNotificationEvent.scheduled_for
            < now - timedelta(days=REMINDER_RETENTION_DAYS)
        ).delete(synchronize_session=False)
        db.session.commit()
        ids = [
            event_id
            for (event_id,) in db.session.query(
                IntelligentNotificationEvent.id
            )
            .filter_by(status="scheduled")
            .filter(IntelligentNotificationEvent.scheduled_for <= now)
            .order_by(IntelligentNotificationEvent.scheduled_for)
            .limit(200)
            .all()
        ]
        db.session.rollback()
        for event_id in ids:
            send_intelligent_notification_task(event_id)
        return len(ids)


@celery.task()
def send_intelligent_notification_task(event_id):
    """Send only a proposal; a click must use the original Mobilic flow."""

    with app.app_context():
        event = (
            IntelligentNotificationEvent.query.filter_by(
                id=event_id, status="scheduled"
            )
            .filter(
                IntelligentNotificationEvent.scheduled_for
                <= datetime.now(timezone.utc)
            )
            .with_for_update(skip_locked=True)
            .one_or_none()
        )
        if event is None:
            return False

        enabled, config = get_intelligent_settings(event.company_id)
        is_manager_alert = (event.payload or {}).get("audience") == "manager"
        due_at = event.scheduled_for.replace(
            tzinfo=event.scheduled_for.tzinfo or timezone.utc
        )
        if (
            not enabled
            or (is_manager_alert and not config["manager_alerts_enabled"])
            or due_at < datetime.now(timezone.utc) - timedelta(minutes=15)
        ):
            event.status = "cancelled"
            db.session.commit()
            return False

        if not _event_is_still_relevant(
            event
        ) or not _recipient_is_still_authorized(event):
            event.status = "cancelled"
            db.session.commit()
            return False
        sent = send_push_notification(
            user_id=event.user_id,
            title=_title_for_event(event),
            body=_body_for_event(event),
            commit_expired_subscriptions=False,
            data=_notification_data_for_event(event, due_at, is_manager_alert),
        )
        event.status = "sent" if sent else "delivery_unavailable"
        event.sent_at = datetime.now() if sent else None
        if not sent:
            event.failure_reason = (
                "No configured or reachable Push subscription"
            )
        db.session.commit()
        return sent


def _notification_data_for_event(event, due_at, is_manager_alert):
    actions = _actions_for_kind(
        event.kind,
        event.id,
        {**(event.payload or {}), "company_id": event.company_id},
    )
    if is_manager_alert:
        notification_url = _manager_alert_url(event.id, event.company_id)
    else:
        valid_until = int((due_at + timedelta(minutes=30)).timestamp())
        valid_query = (
            f"&reminderCompany={event.company_id}&reminderUntil={valid_until}"
        )
        notification_url = _worker_reminder_url(event.kind) + valid_query
        for action in actions:
            action["url"] += valid_query
    return {
        "preventiveReminder": True,
        "url": notification_url,
        "actions": actions,
    }


def _manager_alert_url(event_id, company_id):
    return f"/admin/company?tab=preventive-alerts&company={company_id}&event={event_id}"


def _worker_reminder_url(kind):
    mode = {
        "service_start": "service-start",
        "service_end": "service-end",
        "break_resume": "break-resume",
    }.get(kind, "break")
    return f"/app?intelligentReminder={mode}"


def _recipient_is_still_authorized(event):
    recipient = User.query.get(event.user_id)
    if (
        not recipient
        or not recipient.has_activated_email
        or recipient.status != UserAccountStatus.ACTIVE
    ):
        return False
    is_manager_alert = (event.payload or {}).get("audience") == "manager"
    return any(
        employment.company_id == event.company_id
        and (not is_manager_alert or employment.has_admin_rights)
        for employment in recipient.active_employments_at(date.today())
    )


def mark_intelligent_notification_responded(event_id):
    """Audit acknowledgement; it never writes an activity."""

    event = IntelligentNotificationEvent.query.get(event_id)
    if event is None:
        return False
    event.status = "responded"
    event.responded_at = datetime.now()
    db.session.commit()
    return True


def _event_is_still_relevant(event):
    """Avoid sending stale worker/manager alerts after the worker acts."""

    payload = event.payload or {}
    worker_id = payload.get("worker_user_id")
    if not worker_id:
        return True
    work_activities = Activity.query.join(Activity.mission).filter(
        Mission.company_id == event.company_id,
        Activity.user_id == worker_id,
        Activity.dismissed_at.is_(None),
        Activity.type.in_(
            [
                ActivityType.DRIVE,
                ActivityType.WORK,
                ActivityType.SUPPORT,
                ActivityType.TRANSFER,
            ]
        ),
    )
    if event.kind in {"service_start", "manager_service_start_escalation"}:
        _, config = get_intelligent_settings(event.company_id)
        tz = ZoneInfo(config["timezone"])
        target = (
            datetime.fromisoformat(payload["scheduled_start"])
            if payload.get("scheduled_start")
            else event.scheduled_for
        )
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        local_day = target.astimezone(tz).date()
        start_of_day = datetime.combine(local_day, time.min, tzinfo=tz)
        end_of_day = datetime.combine(
            local_day + timedelta(days=1), time.min, tzinfo=tz
        )
        work_exists = (
            work_activities.filter(
                Activity.start_time >= start_of_day,
                Activity.start_time < end_of_day,
            ).first()
            is not None
        )
        if work_exists:
            return False
        return (
            Activity.query.join(Activity.mission)
            .filter(
                Mission.company_id == event.company_id,
                Activity.user_id == worker_id,
                Activity.type == ActivityType.OFF,
                Activity.dismissed_at.is_(None),
                Activity.start_time < end_of_day,
                Activity.end_time > start_of_day,
            )
            .first()
            is None
        )
    open_activities = work_activities.filter(Activity.end_time.is_(None)).all()
    if event.kind in {
        "break_first",
        "break_second",
        "break_final",
        "manager_break_escalation",
        "break_legal_deadline",
    }:
        if not open_activities:
            return False
        from app.jobs.break_alert import get_uninterrupted_work_start

        expected_work_start = payload.get("work_start")
        return any(
            get_uninterrupted_work_start(
                activity.user, activity.mission, activity.start_time
            ).isoformat()
            == expected_work_start
            for activity in open_activities
        )
    if event.kind in {"service_end", "manager_service_end_escalation"}:
        activity = work_activities.filter(
            Activity.mission_id == payload.get("mission_id")
        ).first()
        return activity is not None and not activity.mission.ended_for(
            activity.user
        )
    return True


def _title_for_kind(kind):
    return {
        "service_start": "Rappel de début de service",
        "manager_service_start_escalation": "Alerte de début de service",
        "break_first": "Rappel de pause",
        "break_second": "Pause à enregistrer",
        "break_final": "Dernier rappel de pause",
        "manager_break_escalation": "Alerte préventive : pause non enregistrée",
        "break_legal_deadline": "Alerte réglementaire à vérifier",
        "manager_service_end_escalation": "Alerte de fin de service",
        "service_end": "Rappel de fin de service",
    }.get(kind, "Rappel Mobilic")


def _body_for_kind(kind):
    return {
        "service_start": "Il est temps de commencer votre service.",
        "manager_service_start_escalation": "Le salarié n’a pas confirmé le début du service.",
        "break_first": "Il est temps de prendre votre pause.",
        "break_second": "Votre temps de travail continu approche du seuil applicable.",
        "break_final": "Dernier rappel : vérifiez votre pause dès que vous pouvez vous arrêter en sécurité.",
        "manager_break_escalation": "Un salarié n’a pas enregistré de pause ; vérifiez la situation dans Mobilic.",
        "break_legal_deadline": "Le seuil réglementaire est atteint : vérifiez la situation réelle dans Mobilic.",
        "manager_service_end_escalation": "Le salarié n’a pas confirmé la fin du service.",
    }.get(kind, "Vérifiez votre situation dans Mobilic.")


def _title_for_event(event):
    if (event.payload or {}).get("audience") == "manager":
        return "Mobilic — Alerte préventive"
    return _title_for_kind(event.kind)


def _body_for_event(event):
    if (event.payload or {}).get("audience") == "manager":
        return "Une alerte est disponible dans votre espace sécurisé."
    return f"{_body_for_kind(event.kind)} Ne manipulez pas votre téléphone en conduisant."


def _actions_for_kind(kind, event_id=None, payload=None):
    payload = payload or {}
    if kind in {
        "manager_service_start_escalation",
        "manager_break_escalation",
        "manager_service_end_escalation",
    }:
        return [
            {
                "action": "view-worker",
                "title": "Consulter l’alerte",
                "icon": "/notifications/manager-view.svg",
                "url": (
                    _manager_alert_url(event_id, payload["company_id"])
                    if event_id and payload.get("company_id")
                    else "/admin/company?tab=preventive-alerts"
                ),
            }
        ]
    if kind == "service_start":
        return [
            {
                "action": "start-mission",
                "title": "Commencer une mission",
                "icon": "/notifications/service-start.svg",
                "url": "/app?intelligentReminder=service-start&action=mission",
            },
            {
                "action": "start-tour",
                "title": "Démarrer une tournée",
                "icon": "/notifications/service-tour.svg",
                "url": "/app?intelligentReminder=service-start&action=tour",
            },
            {
                "action": "not-working",
                "title": "Je ne travaille pas aujourd’hui",
                "icon": "/notifications/service-off.svg",
                "url": "/app?intelligentReminder=service-start&action=off",
            },
        ]
    if kind in {
        "break_first",
        "break_second",
        "break_final",
        "break_legal_deadline",
    }:
        return [
            {
                "action": "start-break",
                "title": "Commencer ma pause",
                "icon": "/notifications/pause-start.svg",
                "url": "/app?intelligentReminder=break&action=start",
            },
            {
                "action": "remind-break",
                "title": "Me rappeler plus tard",
                "icon": "/notifications/pause-later.svg",
                "url": "/app?intelligentReminder=break&action=remind",
            },
            {
                "action": "already-break",
                "title": "J’ai déjà pris ma pause",
                "icon": "/notifications/pause-done.svg",
                "url": "/app?intelligentReminder=break&action=already",
            },
        ]
    if kind == "service_end":
        return [
            {
                "action": "end-service",
                "title": "Terminer mon service",
                "icon": "/notifications/service-end.svg",
                "url": "/app?intelligentReminder=service-end&action=end",
            },
            {
                "action": "continue-service",
                "title": "Je travaille encore",
                "icon": "/notifications/service-continue.svg",
                "url": "/app?intelligentReminder=service-end&action=continue",
            },
            {
                "action": "remind-service",
                "title": "Me rappeler dans 10 min",
                "icon": "/notifications/service-later.svg",
                "url": "/app?intelligentReminder=service-end&action=remind",
            },
        ]
    return []
