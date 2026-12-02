from unittest.mock import patch

from datetime import datetime, timedelta

from app import app, db
from app.jobs import platform_health_check
from app.jobs.platform_health_check import (
    job_purge_healthcheck_bot_missions,
    job_run_platform_health_checks,
    job_send_platform_health_summary,
)
from app.models import (
    Activity,
    Mission,
    PlatformHealthCheckRun,
    RegulationComputation,
)
from app.seed import UserFactory, CompanyFactory, EmploymentFactory
from app.tests import BaseTest
from app.tests.healthcheck_http import route_bot_http_to_test_client
from app.tests.helpers import init_businesses_data, init_regulation_checks_data


class TestPlatformHealthCheck(BaseTest):
    def setUp(self):
        super().setUp()
        init_businesses_data()
        init_regulation_checks_data()
        self.company = CompanyFactory.create(
            usual_name="Bot Company", siren="123456789"
        )
        self.bot_user = UserFactory.create(
            email=platform_health_check.BOT_USER_EMAIL
        )
        EmploymentFactory.create(
            company=self.company,
            submitter=self.bot_user,
            user=self.bot_user,
            has_admin_rights=True,
        )
        self.employee = UserFactory.create(email="employee@test.com")
        EmploymentFactory.create(
            company=self.company,
            submitter=self.bot_user,
            user=self.employee,
            has_admin_rights=False,
        )
        self.http_patches = route_bot_http_to_test_client()
        self.http_patches.__enter__()
        self.sleep_patch = patch.object(platform_health_check.time, "sleep")
        self.sleep_patch.start()

    def tearDown(self):
        self.sleep_patch.stop()
        self.http_patches.__exit__(None, None, None)
        super().tearDown()

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_no_alert_when_everything_works(self, mock_tchap):
        job_run_platform_health_checks()
        mock_tchap.assert_not_called()

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_alert_when_employees_missing(self, mock_tchap):
        mock_tchap.return_value = True
        with patch.object(platform_health_check, "EXPECTED_EMPLOYEES", 5):
            job_run_platform_health_checks()
        mock_tchap.assert_called_once()
        message = mock_tchap.call_args[0][0]
        self.assertIn("gestionnaire", message)
        self.assertIn("exports", message)
        self.assertNotIn("Enregistrement", message)

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_alert_when_activity_logging_fails(self, mock_tchap):
        mock_tchap.return_value = True
        with patch.object(
            platform_health_check,
            "check_activity_logging",
            side_effect=Exception("boom"),
        ):
            job_run_platform_health_checks()
        mock_tchap.assert_called_once()
        self.assertIn("Enregistrement", mock_tchap.call_args[0][0])

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_alert_when_api_host_missing(self, mock_tchap):
        mock_tchap.return_value = True
        with patch.dict(app.config, {"API_HOST": None}):
            job_run_platform_health_checks()
        mock_tchap.assert_called_once()
        self.assertIn("API_HOST", mock_tchap.call_args[0][0])

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_alert_sent_once_while_failing(self, mock_tchap):
        mock_tchap.return_value = True
        with patch.object(platform_health_check, "EXPECTED_EMPLOYEES", 5):
            job_run_platform_health_checks()
            job_run_platform_health_checks()
        mock_tchap.assert_called_once()
        self.assertEqual(mock_tchap.call_args[0][1], "healthcheck")

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_recovery_message_after_failure(self, mock_tchap):
        mock_tchap.return_value = True
        with patch.object(platform_health_check, "EXPECTED_EMPLOYEES", 5):
            job_run_platform_health_checks()
        job_run_platform_health_checks()
        job_run_platform_health_checks()
        self.assertEqual(mock_tchap.call_count, 2)
        self.assertIn("rétabli", mock_tchap.call_args[0][0])

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_run_recorded_when_alert_delivery_fails(self, mock_tchap):
        mock_tchap.return_value = False
        with patch.object(platform_health_check, "EXPECTED_EMPLOYEES", 5):
            with self.assertRaises(RuntimeError):
                job_run_platform_health_checks()
        run = PlatformHealthCheckRun.query.one()
        self.assertTrue(run.failures)

    def _add_run(self, hours_ago, failures=()):
        db.session.add(
            PlatformHealthCheckRun(
                creation_time=datetime.now() - timedelta(hours=hours_ago),
                failures=[list(failure) for failure in failures],
            )
        )
        db.session.commit()

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_summary_when_everything_works(self, mock_tchap):
        mock_tchap.return_value = True
        for hours_ago in (3, 2, 1):
            self._add_run(hours_ago)
        job_send_platform_health_summary()
        message = mock_tchap.call_args[0][0]
        self.assertIn("✅", message)
        self.assertIn("3/3", message)
        self.assertEqual(mock_tchap.call_args[0][1], "healthcheck")

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_summary_lists_interruptions(self, mock_tchap):
        mock_tchap.return_value = True
        self._add_run(30, [("Ancienne panne", "x")])
        self._add_run(5)
        self._add_run(4, [("Exports KO", "x")])
        self._add_run(3, [("Exports KO", "x"), ("Gestionnaire KO", "y")])
        self._add_run(2)
        self._add_run(1, [("Saisie KO", "z")])
        job_send_platform_health_summary()
        message = mock_tchap.call_args[0][0]
        self.assertIn("2 interruption(s)", message)
        self.assertIn("2/5", message)
        self.assertIn("Exports KO, Gestionnaire KO", message)
        self.assertIn("Saisie KO", message)
        self.assertNotIn("Ancienne panne", message)

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_summary_without_runs(self, mock_tchap):
        mock_tchap.return_value = True
        self._add_run(30)
        job_send_platform_health_summary()
        self.assertIn("aucun passage", mock_tchap.call_args[0][0])

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_old_runs_are_purged(self, mock_tchap):
        self._add_run(24 * 8)
        self._add_run(1)
        job_purge_healthcheck_bot_missions()
        self.assertEqual(PlatformHealthCheckRun.query.count(), 1)

    @patch("app.jobs.platform_health_check.send_tchap_message")
    def test_bot_missions_are_purged(self, mock_tchap):
        job_run_platform_health_checks()
        mock_tchap.assert_not_called()
        bot_missions = Mission.query.filter(
            Mission.name == platform_health_check.BOT_MISSION_NAME
        )
        self.assertEqual(bot_missions.count(), 1)

        job_purge_healthcheck_bot_missions()
        self.assertEqual(bot_missions.count(), 1)

        Mission.query.filter(
            Mission.name == platform_health_check.BOT_MISSION_NAME
        ).update({Mission.reception_time: datetime.now() - timedelta(days=2)})
        RegulationComputation.query.update(
            {
                RegulationComputation.creation_time: datetime.now()
                - timedelta(days=2)
            }
        )
        db.session.commit()
        self.assertGreater(RegulationComputation.query.count(), 0)
        self.assertEqual(job_purge_healthcheck_bot_missions(), 1)
        self.assertEqual(RegulationComputation.query.count(), 0)
        self.assertEqual(bot_missions.count(), 0)
        self.assertEqual(Activity.query.count(), 0)


@patch.dict(app.config, {"HEALTHCHECK_TOKEN": "s3cret"})
@patch("app.controllers.misc._consumed_queues")
@patch("app.controllers.misc.get_redis_client")
class TestHealthEndpoint(BaseTest):
    def _get(self, token="s3cret"):
        headers = {"X-Health-Token": token} if token else {}
        return app.test_client().get("/health", headers=headers)

    def test_all_services_up(self, mock_redis, mock_queues):
        mock_queues.return_value = {"celery", "exports"}
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json, {"postgres": "ok", "redis": "ok", "celery": "ok"}
        )

    def test_redis_down_skips_celery_and_hides_error(
        self, mock_redis, mock_queues
    ):
        mock_redis.return_value.ping.side_effect = ConnectionError(
            "redis.internal:6379 refused"
        )
        response = self._get()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json, {"postgres": "ok", "redis": "ko", "celery": "ko"}
        )
        self.assertNotIn(b"redis.internal", response.data)
        mock_queues.assert_not_called()

    def test_queue_without_worker_returns_503(self, mock_redis, mock_queues):
        mock_queues.return_value = {"celery"}
        response = self._get()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["celery"], "ko")

    def test_postgres_down_returns_503(self, mock_redis, mock_queues):
        mock_queues.return_value = {"celery", "exports"}
        with patch(
            "app.controllers.misc.db.session.execute",
            side_effect=Exception("db down"),
        ):
            response = self._get()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json, {"postgres": "ko", "redis": "ok", "celery": "ok"}
        )

    def test_rejects_missing_or_wrong_token_before_checks(
        self, mock_redis, mock_queues
    ):
        for token in (None, "wrong"):
            response = self._get(token)
            self.assertEqual(response.status_code, 401)
        mock_queues.assert_not_called()
        mock_redis.assert_not_called()

    def test_rejects_when_token_not_configured(self, mock_redis, mock_queues):
        with patch.dict(app.config, {"HEALTHCHECK_TOKEN": None}):
            response = self._get("")
            self.assertEqual(response.status_code, 401)
            response = self._get("None")
            self.assertEqual(response.status_code, 401)
        mock_queues.assert_not_called()


@patch.dict(app.config, {"UPDOWN_WEBHOOK_TOKEN": "hook-s3cret"})
@patch("app.controllers.misc.send_tchap_message")
class TestUpdownWebhook(BaseTest):
    def _post(self, payload, token="hook-s3cret"):
        query = f"?token={token}" if token is not None else ""
        return app.test_client().post(f"/webhooks/updown{query}", json=payload)

    def test_down_event_alerts_healthcheck_channel(self, mock_tchap):
        mock_tchap.return_value = True
        response = self._post(
            [
                {
                    "event": "check.down",
                    "description": "DOWN since 10:00 (Timeout)",
                    "check": {
                        "alias": "API prod",
                        "url": "https://api/health",
                    },
                }
            ]
        )
        self.assertEqual(response.status_code, 204)
        mock_tchap.assert_called_once()
        message = mock_tchap.call_args[0][0]
        self.assertEqual(mock_tchap.call_args[0][1], "healthcheck")
        self.assertIn("API prod", message)
        self.assertIn("DOWN since 10:00", message)
        self.assertIn("🔴", message)

    def test_up_event_uses_green_marker(self, mock_tchap):
        mock_tchap.return_value = True
        self._post(
            [
                {
                    "event": "check.up",
                    "description": "UP again",
                    "check": {"alias": "API prod"},
                }
            ]
        )
        self.assertIn("🟢", mock_tchap.call_args[0][0])

    def test_each_event_is_forwarded(self, mock_tchap):
        mock_tchap.return_value = True
        self._post(
            [
                {"event": "check.down", "description": "d", "check": {}},
                {"event": "check.up", "description": "u", "check": {}},
            ]
        )
        self.assertEqual(mock_tchap.call_count, 2)

    def test_unknown_event_still_forwarded(self, mock_tchap):
        mock_tchap.return_value = True
        self._post(
            [
                {
                    "event": "check.ssl_expiration",
                    "description": "SSL expires in 7 days",
                    "check": {"url": "https://api/health"},
                }
            ]
        )
        mock_tchap.assert_called_once()
        message = mock_tchap.call_args[0][0]
        self.assertIn("https://api/health", message)
        self.assertIn("SSL expires in 7 days", message)

    def test_rejects_wrong_or_missing_token_before_tchap(self, mock_tchap):
        for token in (None, "wrong"):
            response = self._post([{"event": "check.down"}], token=token)
            self.assertEqual(response.status_code, 401)
        mock_tchap.assert_not_called()

    def test_rejects_when_token_not_configured(self, mock_tchap):
        with patch.dict(app.config, {"UPDOWN_WEBHOOK_TOKEN": None}):
            response = self._post([{"event": "check.down"}], token="")
            self.assertEqual(response.status_code, 401)
        mock_tchap.assert_not_called()

    def test_empty_body_is_accepted_without_alert(self, mock_tchap):
        response = self._post([])
        self.assertEqual(response.status_code, 204)
        mock_tchap.assert_not_called()

    def test_non_list_body_is_rejected_not_crashed(self, mock_tchap):
        response = self._post({"event": "check.down"})
        self.assertEqual(response.status_code, 400)
        mock_tchap.assert_not_called()

    def test_non_dict_events_are_skipped(self, mock_tchap):
        mock_tchap.return_value = True
        self._post(
            ["garbage", {"event": "check.up", "description": "u", "check": {}}]
        )
        mock_tchap.assert_called_once()
