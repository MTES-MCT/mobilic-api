"""Sentry Crons instrumentation for the scheduled flask commands.

Each entry maps a command scheduled in cron.json to its Sentry monitor
config. ``schedule`` mirrors the crontab in cron.json (kept in sync by
test_cron_monitoring); ``max_runtime`` and ``checkin_margin`` (minutes)
are operational knobs tuned to each cron's cadence and dyno size.

Commands chained after another with ``&&`` in cron.json do not start at
their crontab time but once the predecessor finishes, so their
``checkin_margin`` is widened to absorb the predecessor's ``max_runtime``
and avoid a nightly false "missed check-in".
"""

import functools

from sentry_sdk.crons import monitor

from app.helpers.tchap import send_tchap_message

_EVERY_HOUR = "0 * * * *"
_DAILY_AT_0330 = "30 3 * * *"

CRON_MONITORS = {
    "run_certificate": {
        "schedule": {"type": "crontab", "value": "0 4 1 * *"},
        "max_runtime": 180,
        "checkin_margin": 60,
    },
    "send_daily_emails": {
        "schedule": {"type": "crontab", "value": "0 3 * * *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "delete_old_notifications": {
        "schedule": {"type": "crontab", "value": "0 4 * * *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "load_company_stats": {
        "schedule": {"type": "crontab", "value": "0 5 * * *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "purge_support_action_logs": {
        "schedule": {"type": "crontab", "value": "0 5 * * *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "sync_brevo_funnel": {
        "schedule": {"type": "crontab", "value": "0 2 * * *"},
        "max_runtime": 60,
        "checkin_margin": 30,
    },
    "link_brevo_deals": {
        "schedule": {"type": "crontab", "value": "30 2 * * *"},
        "max_runtime": 60,
        "checkin_margin": 30,
    },
    "update_ceased_activity_status": {
        "schedule": {"type": "crontab", "value": "30 1 * * *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "process_auto_validations": {
        "schedule": {"type": "crontab", "value": _EVERY_HOUR},
        "max_runtime": 15,
        "checkin_margin": 10,
    },
    # chained after process_auto_validations (max_runtime 15)
    "refresh_webinars_cache": {
        "schedule": {"type": "crontab", "value": _EVERY_HOUR},
        "max_runtime": 15,
        "checkin_margin": 20,
    },
    "anonymize_users": {
        "schedule": {"type": "crontab", "value": _DAILY_AT_0330},
        "max_runtime": 120,
        "checkin_margin": 30,
    },
    # chained after anonymize_users (max_runtime 120)
    "migrate_anonymize_data": {
        "schedule": {"type": "crontab", "value": _DAILY_AT_0330},
        "max_runtime": 120,
        "checkin_margin": 150,
    },
    "compute_software_compliance_snapshot": {
        "schedule": {"type": "crontab", "value": _DAILY_AT_0330},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "delete_expired_refresh_tokens": {
        "schedule": {"type": "crontab", "value": "45 4 * * *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
    "purge_downloaded_exports": {
        "schedule": {"type": "crontab", "value": _EVERY_HOUR},
        "max_runtime": 15,
        "checkin_margin": 10,
    },
    # chained after purge_downloaded_exports (max_runtime 15)
    "alert_stuck_exports": {
        "schedule": {"type": "crontab", "value": _EVERY_HOUR},
        "max_runtime": 15,
        "checkin_margin": 20,
    },
    "run_platform_health_checks": {
        "schedule": {"type": "crontab", "value": "*/10 * * * *"},
        "max_runtime": 8,
        "checkin_margin": 5,
    },
    "send_platform_health_summary": {
        "schedule": {"type": "crontab", "value": "0 7 * * *"},
        "max_runtime": 5,
        "checkin_margin": 30,
    },
    "purge_healthcheck_bot_missions": {
        "schedule": {"type": "crontab", "value": "30 4 * * *"},
        "max_runtime": 15,
        "checkin_margin": 30,
    },
    "check_organisation_postal_address": {
        "schedule": {"type": "crontab", "value": "0 3 2 1 *"},
        "max_runtime": 30,
        "checkin_margin": 30,
    },
}

_DEFAULT_TIMEZONE = "Etc/UTC"


def cron_monitor(command_name):
    config = {"timezone": _DEFAULT_TIMEZONE, **CRON_MONITORS[command_name]}
    sentry_decorator = monitor(
        monitor_slug=command_name.replace("_", "-"), monitor_config=config
    )

    def decorator(func):
        monitored = sentry_decorator(func)

        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            try:
                return monitored(*args, **kwargs)
            except Exception as e:
                send_tchap_message(
                    f"🚨 Cron en échec : {command_name}\n{type(e).__name__}: {e}",
                    "crons",
                )
                raise

        wrapped.__cron_monitor_command__ = command_name
        return wrapped

    return decorator
