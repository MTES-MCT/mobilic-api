import json
import os
import unittest
from unittest import mock

import app.commands  # noqa: F401  (import runs the @cron_monitor decorators)
from app import app
from app.helpers.cron_monitoring import CRON_MONITORS, cron_monitor

CRON_JSON = os.path.join(os.path.dirname(__file__), "..", "..", "cron.json")


def _scheduled_crons():
    """Map each flask command scheduled in cron.json to its crontab."""
    with open(CRON_JSON) as f:
        jobs = json.load(f)["jobs"]
    scheduled = {}
    for job in jobs:
        tokens = job["command"].split()
        crontab = " ".join(tokens[:5])
        for part in " ".join(tokens[5:]).split("&&"):
            part_tokens = part.split()
            if "flask" in part_tokens:
                command = part_tokens[part_tokens.index("flask") + 1]
                scheduled[command] = crontab
    return scheduled


class TestCronMonitoring(unittest.TestCase):
    def test_every_scheduled_cron_has_a_monitor(self):
        self.assertEqual(set(_scheduled_crons()), set(CRON_MONITORS))

    def test_monitor_schedules_match_cron_json(self):
        for command, crontab in _scheduled_crons().items():
            self.assertEqual(
                CRON_MONITORS[command]["schedule"],
                {"type": "crontab", "value": crontab},
            )

    def test_all_monitors_are_wired_to_a_command(self):
        monitored = {
            getattr(command.callback, "__cron_monitor_command__", None)
            for command in app.cli.commands.values()
        }
        self.assertEqual(monitored - {None}, set(CRON_MONITORS))

    def test_tchap_alert_sent_and_error_reraised_on_failure(self):
        @cron_monitor("send_daily_emails")
        def failing_cron():
            raise ValueError("kaboom")

        with mock.patch(
            "app.helpers.cron_monitoring.send_tchap_message"
        ) as send_tchap:
            with self.assertRaises(ValueError):
                failing_cron()
        send_tchap.assert_called_once()
        self.assertIn("send_daily_emails", send_tchap.call_args[0][0])
        self.assertEqual(send_tchap.call_args[0][1], "crons")

    def test_no_tchap_alert_on_success(self):
        @cron_monitor("send_daily_emails")
        def ok_cron():
            return 42

        with mock.patch(
            "app.helpers.cron_monitoring.send_tchap_message"
        ) as send_tchap:
            self.assertEqual(ok_cron(), 42)
        send_tchap.assert_not_called()

    def test_review_apps_send_no_sentry_check_in(self):
        with (
            mock.patch("app.helpers.cron_monitoring.MOBILIC_ENV", "review"),
            mock.patch(
                "app.helpers.cron_monitoring.monitor"
            ) as sentry_monitor,
        ):

            @cron_monitor("send_daily_emails")
            def ok_cron():
                return 42

            self.assertEqual(ok_cron(), 42)
        sentry_monitor.return_value.assert_not_called()
