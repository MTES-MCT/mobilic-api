from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import app, db
from app.models.intelligent_notification import (
    IntelligentNotificationEvent,
    IntelligentNotificationSettings,
)
from app.seed import CompanyFactory, UserFactory
from app.tests import BaseTest, test_post_graphql

from app.domain.intelligent_reminders import (
    build_break_reminder_plan,
    build_service_start_reminder_plan,
    build_service_reminder_plan,
    normalize_config,
)
from app.services.intelligent_notifications import (
    _actions_for_kind,
    _body_for_event,
    _title_for_event,
    schedule_daily_service_start_reminders,
    send_intelligent_notification_task,
)


class TestIntelligentReminders(TestCase):
    def setUp(self):
        self.work_start = datetime(2026, 11, 29, 7, 0)
        self.first_break = datetime(2026, 11, 29, 12, 0)
        self.legal_deadline = datetime(2026, 11, 29, 13, 0)

    def test_default_six_hour_deadline_matches_requested_escalation(self):
        plan = build_break_reminder_plan(
            user_id=42,
            work_start=self.work_start,
            first_reminder_at=self.first_break,
            legal_deadline=self.legal_deadline,
        )
        self.assertEqual(
            [item.kind for item in plan],
            [
                "break_first",
                "break_second",
                "break_final",
                "manager_break_escalation",
                "break_legal_deadline",
            ],
        )
        self.assertEqual(plan[1].due_at, datetime(2026, 11, 29, 12, 30))
        self.assertEqual(plan[2].due_at, datetime(2026, 11, 29, 12, 40))
        self.assertEqual(plan[-1].due_at, self.legal_deadline)

    def test_legal_deadline_is_an_input_not_a_hardcoded_six_hours(self):
        deadline = self.work_start + timedelta(hours=4)
        plan = build_break_reminder_plan(
            user_id=42,
            work_start=self.work_start,
            first_reminder_at=datetime(2026, 11, 29, 10, 0),
            legal_deadline=deadline,
        )
        self.assertEqual(plan[-1].due_at, deadline)
        self.assertLess(plan[-1].due_at, self.work_start + timedelta(hours=6))

    def test_valid_break_cancels_the_previous_plan(self):
        self.assertEqual(
            build_break_reminder_plan(
                user_id=42,
                work_start=self.work_start,
                first_reminder_at=self.first_break,
                legal_deadline=self.legal_deadline,
                has_valid_break=True,
            ),
            [],
        )

    def test_service_end_never_closes_the_service(self):
        plan = build_service_reminder_plan(
            user_id=42,
            work_start=self.work_start,
            expected_end=datetime(2026, 11, 29, 17, 0),
            reminder_intervals_minutes=[10],
        )
        self.assertEqual(
            [item.kind for item in plan],
            ["service_end", "service_end", "manager_service_end_escalation"],
        )
        self.assertTrue(
            all(item.payload["requires_confirmation"] for item in plan)
        )
        self.assertTrue(
            all(
                item.payload["work_start"] == self.work_start.isoformat()
                for item in plan
            )
        )

    def test_service_start_is_a_confirmation_proposal(self):
        plan = build_service_start_reminder_plan(
            user_id=42, scheduled_start=self.work_start
        )
        self.assertEqual(
            [item.kind for item in plan],
            ["service_start", "manager_service_start_escalation"],
        )
        self.assertTrue(plan[0].payload["requires_confirmation"])

    def test_legal_threshold_cannot_be_configured_by_manager(self):
        config = normalize_config({"legal_limit_hours": 3})
        self.assertNotIn("legal_limit_hours", config)

    def test_invalid_timezone_is_rejected(self):
        with self.assertRaises(ValueError):
            normalize_config({"timezone": "UTC"})

    def test_next_local_time_treats_naive_mobilic_timestamp_as_utc(self):
        from app.domain.intelligent_reminders import next_local_time

        result = next_local_time(
            datetime(2026, 3, 29, 6, 30), "09:00", "Europe/Paris"
        )
        self.assertEqual(
            result.astimezone(timezone.utc).isoformat(),
            "2026-03-29T07:00:00+00:00",
        )

    def test_break_notification_exposes_three_icon_actions(self):
        actions = _actions_for_kind("break_first")
        self.assertEqual(len(actions), 3)
        self.assertEqual(
            [item["action"] for item in actions],
            ["start-break", "remind-break", "already-break"],
        )
        self.assertTrue(all(item["icon"].endswith(".svg") for item in actions))
        self.assertEqual(
            _actions_for_kind("manager_break_escalation")[0]["title"],
            "Consulter l’alerte",
        )

    def test_service_start_notification_exposes_three_choices(self):
        actions = _actions_for_kind("service_start")
        self.assertEqual(
            [item["action"] for item in actions],
            ["start-mission", "start-tour", "not-working"],
        )

    def test_manager_notification_omits_worker_name_and_missing_step(self):
        event = SimpleNamespace(
            kind="manager_break_escalation",
            payload={"audience": "manager", "worker_name": "Mohamed B."},
        )
        self.assertNotIn("Mohamed B.", _title_for_event(event))
        self.assertNotIn("Mohamed B.", _body_for_event(event))
        self.assertNotIn("pause", _body_for_event(event))


class TestManagerReminderFlow(BaseTest):
    def test_named_alert_is_visible_only_to_the_manager_after_due_delivery(
        self,
    ):
        with app.app_context():
            company = CompanyFactory.create()
            manager = UserFactory.create(
                post__company=company, post__has_admin_rights=True
            )
            worker = UserFactory.create(
                first_name="Camille",
                last_name="Test",
                post__company=company,
            )
            former_manager = UserFactory.create(
                post__company=company,
                post__has_admin_rights=True,
                post__end_date=date.today() - timedelta(days=1),
            )
            other_manager = UserFactory.create(
                post__company=CompanyFactory.create(),
                post__has_admin_rights=True,
            )
            from zoneinfo import ZoneInfo

            start = datetime.now(ZoneInfo("Europe/Paris")).replace(
                second=0, microsecond=0
            )
            settings = IntelligentNotificationSettings(
                company_id=company.id,
                enabled=True,
                config={
                    "start_time": start.strftime("%H:%M"),
                    "work_days": [start.weekday()],
                },
            )
            db.session.add(settings)
            db.session.commit()

            schedule_daily_service_start_reminders(now=start)
            self.assertEqual(
                IntelligentNotificationEvent.query.filter_by(
                    kind="manager_service_start_escalation"
                ).count(),
                0,
            )
            settings.config = {
                **settings.config,
                "manager_alerts_enabled": True,
            }
            db.session.add(settings)
            db.session.commit()
            schedule_daily_service_start_reminders(now=start)
            schedule_daily_service_start_reminders(
                now=start + timedelta(minutes=1)
            )
            alerts = IntelligentNotificationEvent.query.filter_by(
                kind="manager_service_start_escalation"
            ).all()
            matching = [
                item
                for item in alerts
                if item.payload["worker_user_id"] == worker.id
            ]
            self.assertEqual([item.user_id for item in matching], [manager.id])
            self.assertNotIn(
                former_manager.id, {item.user_id for item in alerts}
            )
            event = matching[0]
            event.scheduled_for = datetime.now(timezone.utc) - timedelta(
                minutes=1
            )
            db.session.commit()

            with patch(
                "app.services.intelligent_notifications.send_push_notification",
                return_value=False,
            ) as push:
                self.assertFalse(send_intelligent_notification_task(event.id))
                self.assertFalse(send_intelligent_notification_task(event.id))
                push.assert_called_once()
                self.assertEqual(push.call_args.kwargs["user_id"], manager.id)
                self.assertNotIn(
                    worker.display_name, push.call_args.kwargs["body"]
                )
                self.assertNotIn(
                    "worker_user_id", push.call_args.kwargs["data"]
                )
                self.assertIn(
                    "tab=preventive-alerts",
                    push.call_args.kwargs["data"]["url"],
                )

            query = """
              query Alerts($id: Int!, $companyIds: [Int]) {
                user(id: $id) {
                  adminedCompanies(companyIds: $companyIds) {
                    preventiveAlerts { id kind status workerName }
                  }
                }
              }
            """
            for user in [manager, worker, other_manager]:
                response = test_post_graphql(
                    query,
                    mock_authentication_with_user=user,
                    variables={"id": user.id, "companyIds": [company.id]},
                )
                self.assertEqual(response.status_code, 200)
                companies = response.json["data"]["user"]["adminedCompanies"]
                if user.id == manager.id:
                    visible = companies[0]["preventiveAlerts"]
                    self.assertEqual(len(visible), 1)
                    self.assertEqual(
                        visible[0]["workerName"], worker.display_name
                    )
                    self.assertEqual(
                        visible[0]["status"], "delivery_unavailable"
                    )
                else:
                    self.assertEqual(companies, [])
