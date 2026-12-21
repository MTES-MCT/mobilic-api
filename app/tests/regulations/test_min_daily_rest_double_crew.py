from datetime import datetime

from freezegun import freeze_time

from app import db
from app.domain.log_activities import log_activity
from app.domain.validation import validate_mission
from app.models import Mission, RegulatoryAlert, User
from app.models.activity import ActivityType
from app.models.regulation_check import RegulationCheck, RegulationCheckType
from app.seed import AuthenticatedUserContext, EmploymentFactory, UserFactory
from app.seed.helpers import get_time
from app.tests.regulations import RegulationsTest, EMPLOYEE_EMAIL


@freeze_time("2026-01-15")
class TestMinDailyRestDoubleCrew(RegulationsTest):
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
            submitter=self.admin,
        )
        db.session.add(mission)
        db.session.commit()
        return mission

    def _log_activity(self, user, mission, start_time, end_time):
        # Logged by the admin (team leader) since a bare employee isn't
        # authorized to write on a mission they didn't submit and have no
        # prior activity on.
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

    def _validate_for_employee(self, mission):
        with AuthenticatedUserContext(user=self.admin):
            validate_mission(
                mission=mission,
                submitter=self.admin,
                for_user=self.employee,
            )
            db.session.commit()

    def _has_minimum_daily_rest_alert(self):
        # Two missions validated separately for the same day can each add
        # their own alert row before the older one is cleaned up, so check
        # existence rather than assuming a single row (.one_or_none()).
        return (
            RegulatoryAlert.query.filter(
                RegulatoryAlert.user.has(User.email == EMPLOYEE_EMAIL),
                RegulatoryAlert.regulation_check.has(
                    RegulationCheck.type
                    == RegulationCheckType.MINIMUM_DAILY_REST
                ),
            ).first()
            is not None
        )

    def test_full_day_double_crew_dem_18h_passes(self):
        self.convert_employee_to_dem_long_distance()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_loti_18h_passes(self):
        self.convert_employee_to_loti()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, LOTI")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_trv_frequent_18h_passes(self):
        self.convert_employee_to_trv()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, TRV frequent")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_trv_infrequent_18h_passes(self):
        self.convert_employee_to_trv_infrequent()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, TRV infrequent")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_taxi_general_18h_passes(self):
        self.convert_employee_to_taxi_general()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, taxi general")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_taxi_regulated_18h_passes(self):
        self.convert_employee_to_taxi_regulated()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, taxi regulated")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_vtc_18h_passes(self):
        self.convert_employee_to_vtc()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, VTC")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_full_day_double_crew_ineligible_business_18h_fails(self):
        # TRM (pure freight) isn't one of the businesses this exception
        # applies to - it keeps the flat 10h requirement regardless of crew.
        self.convert_employee_to_trm_short_distance()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew, TRM")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertTrue(self._has_minimum_daily_rest_alert())

    def test_mixed_solo_then_double_crew_day_still_requires_10h(self):
        self.convert_employee_to_dem_long_distance()
        how_many_days_ago = 3

        solo_mission = self._create_mission("Solo morning")
        self._log_activity(
            self.employee,
            solo_mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago, hour=12),
        )

        duo_mission = self._create_mission("Double crew afternoon")
        self._log_activity(
            self.employee,
            duo_mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=13),
            get_time(how_many_days_ago=how_many_days_ago, hour=22),
        )
        self._log_activity(
            self.co_driver,
            duo_mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=13),
            get_time(how_many_days_ago=how_many_days_ago, hour=22),
        )

        next_mission = self._create_mission("Next day start, after 8h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(solo_mission)
        self._validate_for_employee(duo_mission)
        self._validate_for_employee(next_mission)

        self.assertTrue(self._has_minimum_daily_rest_alert())

    def test_solo_employee_eligible_business_18h_still_fails(self):
        # Being in an eligible business isn't enough on its own - the
        # employee must actually be in double crew that day.
        self.convert_employee_to_dem_long_distance()
        how_many_days_ago = 3

        mission = self._create_mission("Full day, solo")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=10),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertTrue(self._has_minimum_daily_rest_alert())

    def test_double_crew_exactly_6h_rest_passes(self):
        self.convert_employee_to_dem_long_distance()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=0),
        )
        next_mission = self._create_mission("Next day start, after 6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=12),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertFalse(self._has_minimum_daily_rest_alert())

    def test_double_crew_one_minute_short_of_6h_rest_fails(self):
        self.convert_employee_to_dem_long_distance()
        how_many_days_ago = 3

        mission = self._create_mission("Full day double crew")
        self._log_activity(
            self.employee,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(
                how_many_days_ago=how_many_days_ago - 1, hour=0, minute=1
            ),
        )
        self._log_activity(
            self.co_driver,
            mission,
            get_time(how_many_days_ago=how_many_days_ago, hour=6),
            get_time(
                how_many_days_ago=how_many_days_ago - 1, hour=0, minute=1
            ),
        )
        next_mission = self._create_mission("Next day start, after <6h rest")
        self._log_activity(
            self.employee,
            next_mission,
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=6),
            get_time(how_many_days_ago=how_many_days_ago - 1, hour=12),
        )

        self._validate_for_employee(mission)
        self._validate_for_employee(next_mission)

        self.assertTrue(self._has_minimum_daily_rest_alert())
