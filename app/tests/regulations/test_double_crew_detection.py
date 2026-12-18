from datetime import datetime

from app import db
from app.domain.log_activities import log_activity
from app.domain.regulations_per_day import _activity_ids_with_double_crew
from app.models import Mission
from app.models.activity import ActivityType
from app.seed import AuthenticatedUserContext, EmploymentFactory, UserFactory
from app.tests.regulations import RegulationsTest


class TestDoubleCrewDetection(RegulationsTest):
    def setUp(self):
        super().setUp()
        self.co_driver = UserFactory.create(
            email="co-driver@email.com", password="password"
        )
        EmploymentFactory.create(
            company=self.company,
            submitter=self.admin,
            user=self.co_driver,
            has_admin_rights=False,
        )

    def _create_mission(self, name):
        mission = Mission(
            name=name,
            company=self.company,
            reception_time=datetime.now(),
            submitter=self.employee,
        )
        db.session.add(mission)
        db.session.commit()
        return mission

    def _log_activity(self, user, mission, start_time, end_time):
        # Logged by the admin (acting as team leader / "team_mode"
        # submitter) since a bare employee isn't authorized to write on a
        # mission they didn't submit and have no prior activity on.
        with AuthenticatedUserContext(user=self.admin):
            activity = log_activity(
                submitter=self.admin,
                user=user,
                mission=mission,
                type=ActivityType.DRIVE,
                switch_mode=False,
                reception_time=end_time,
                start_time=start_time,
                end_time=end_time,
            )
            db.session.commit()
            return activity

    def test_full_overlap_is_double_crew(self):
        mission = self._create_mission("Double crew mission")
        start, end = datetime(2026, 1, 15, 6), datetime(2026, 1, 15, 12)
        activity = self._log_activity(self.employee, mission, start, end)
        self._log_activity(self.co_driver, mission, start, end)

        double_crew_ids = _activity_ids_with_double_crew(
            [activity], self.employee
        )
        self.assertEqual({activity.id}, double_crew_ids)

    def test_no_other_user_is_not_double_crew(self):
        mission = self._create_mission("Solo mission")
        start, end = datetime(2026, 1, 15, 6), datetime(2026, 1, 15, 12)
        activity = self._log_activity(self.employee, mission, start, end)

        double_crew_ids = _activity_ids_with_double_crew(
            [activity], self.employee
        )
        self.assertEqual(set(), double_crew_ids)

    def test_different_mission_is_not_double_crew(self):
        mission1 = self._create_mission("Mission 1")
        mission2 = self._create_mission("Mission 2")
        start, end = datetime(2026, 1, 15, 6), datetime(2026, 1, 15, 12)
        activity = self._log_activity(self.employee, mission1, start, end)
        self._log_activity(self.co_driver, mission2, start, end)

        double_crew_ids = _activity_ids_with_double_crew(
            [activity], self.employee
        )
        self.assertEqual(set(), double_crew_ids)

    def test_partial_time_overlap_is_double_crew(self):
        mission = self._create_mission("Partial overlap mission")
        activity = self._log_activity(
            self.employee,
            mission,
            datetime(2026, 1, 15, 6),
            datetime(2026, 1, 15, 22),
        )
        self._log_activity(
            self.co_driver,
            mission,
            datetime(2026, 1, 15, 6),
            datetime(2026, 1, 15, 12),
        )

        double_crew_ids = _activity_ids_with_double_crew(
            [activity], self.employee
        )
        self.assertEqual({activity.id}, double_crew_ids)

    def test_non_overlapping_time_on_same_mission_is_not_double_crew(self):
        mission = self._create_mission("Sequential solo legs mission")
        activity = self._log_activity(
            self.employee,
            mission,
            datetime(2026, 1, 15, 13),
            datetime(2026, 1, 15, 22),
        )
        self._log_activity(
            self.co_driver,
            mission,
            datetime(2026, 1, 15, 6),
            datetime(2026, 1, 15, 12),
        )

        double_crew_ids = _activity_ids_with_double_crew(
            [activity], self.employee
        )
        self.assertEqual(set(), double_crew_ids)

    def test_dismissed_co_driver_activity_is_ignored(self):
        mission = self._create_mission("Dismissed co-driver mission")
        start, end = datetime(2026, 1, 15, 6), datetime(2026, 1, 15, 12)
        activity = self._log_activity(self.employee, mission, start, end)
        co_driver_activity = self._log_activity(
            self.co_driver, mission, start, end
        )
        with AuthenticatedUserContext(user=self.co_driver):
            co_driver_activity.dismiss()
            db.session.commit()

        double_crew_ids = _activity_ids_with_double_crew(
            [activity], self.employee
        )
        self.assertEqual(set(), double_crew_ids)

    def test_mixed_missions_in_one_day_only_shared_mission_is_double_crew(
        self,
    ):
        shared_mission = self._create_mission("Shared mission")
        solo_mission = self._create_mission("Solo mission")

        shared_activity = self._log_activity(
            self.employee,
            shared_mission,
            datetime(2026, 1, 15, 6),
            datetime(2026, 1, 15, 12),
        )
        self._log_activity(
            self.co_driver,
            shared_mission,
            datetime(2026, 1, 15, 6),
            datetime(2026, 1, 15, 12),
        )
        solo_activity = self._log_activity(
            self.employee,
            solo_mission,
            datetime(2026, 1, 15, 13),
            datetime(2026, 1, 15, 22),
        )

        double_crew_ids = _activity_ids_with_double_crew(
            [shared_activity, solo_activity], self.employee
        )
        self.assertEqual({shared_activity.id}, double_crew_ids)
