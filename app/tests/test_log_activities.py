from datetime import datetime, timedelta

from freezegun import freeze_time

from app.domain.log_activities import past_registration_requires_motif
from app.helpers.errors import OverlappingMissionsError
from app.helpers.time import to_timestamp
from app.models import Mission, ActivityVersion
from app.models.activity import (
    ActivityType,
    Activity,
)
from app.seed import UserFactory, CompanyFactory
from app.seed.helpers import get_time
from app.tests import BaseTest, test_post_graphql
from app.tests.helpers import (
    DBEntryUpdate,
    ForeignKey,
    test_db_changes,
    make_authenticated_request,
    ApiRequests,
    _log_activities_in_mission,
    WorkPeriod,
)


class TestLogActivities(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()
        self.team_leader = UserFactory.create(
            first_name="Tim", last_name="Leader", post__company=self.company
        )
        self.team_mates = [
            UserFactory.create(
                post__company=self.company, first_name="Tim", last_name="Mate"
            )
            for i in range(0, 3)
        ]
        self.team = [self.team_leader] + self.team_mates
        self.team_ids = [u.id for u in self.team]

    def begin_mission(self, time, submit_time=None, should_fail=None):
        expected_db_changes = dict(
            mission=DBEntryUpdate(
                model=Mission,
                before=None,
                after=dict(
                    reception_time=submit_time or time,
                    submitter_id=self.team_leader.id,
                ),
            ),
            **{
                "activity"
                + str(i): DBEntryUpdate(
                    model=Activity,
                    before=None,
                    after=dict(
                        reception_time=time,
                        start_time=time,
                        submitter_id=self.team_leader.id,
                        user_id=team_mate_id,
                        type=ActivityType.WORK,
                        mission_id=ForeignKey("mission"),
                    ),
                )
                for i, team_mate_id in enumerate(self.team_ids)
            },
        )
        with test_db_changes(
            (
                expected_db_changes
                if not should_fail
                else {"mission": expected_db_changes["mission"]}
            ),
            watch_models=[Activity, Mission],
        ):
            create_mission_response = make_authenticated_request(
                time=submit_time or time,
                submitter_id=self.team_leader.id,
                query=ApiRequests.create_mission,
                variables={"company_id": self.company.id},
            )
            mission_id = create_mission_response["data"]["activities"][
                "createMission"
            ]["id"]
            for team_mate_id in self.team_ids:
                make_authenticated_request(
                    time=submit_time or time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.log_activity,
                    variables=dict(
                        start_time=time,
                        mission_id=mission_id,
                        type=ActivityType.WORK,
                        user_id=team_mate_id,
                        switch=True,
                    ),
                    request_should_fail_with=should_fail,
                )

        if not should_fail:
            return mission_id

    def test_log_simple_activity(self, time=datetime(2020, 2, 7, 6)):
        """Logging one simple activity for everybody"""
        self.begin_mission(time)

    def test_cannot_log_in_advance(self):
        reception_time = datetime(2020, 2, 7, 6)
        self.begin_mission(
            reception_time,
            submit_time=datetime(2020, 2, 7, 5),
            should_fail=True,
        )

    def test_can_only_log_valid_activity_types(self):
        time = datetime(2020, 2, 7, 6)
        mission_id = self.begin_mission(time)
        with test_db_changes({}, watch_models=[Activity, Mission]):
            make_authenticated_request(
                time=datetime(2020, 2, 7, 8),
                submitter_id=self.team_leader.id,
                query=ApiRequests.log_activity,
                variables=dict(
                    type="invalid_value",
                    start_time=datetime(2020, 2, 7, 8),
                    mission_id=mission_id,
                ),
                request_should_fail_with={"status": 400},
            )

    def test_log_linear_activity_list(self, day=datetime(2020, 2, 7)):
        """Logging a list of activities for the team,

        with long durations and valid activity switches
        """
        time = datetime(day.year, day.month, day.day, 6)
        mission_id = self.begin_mission(time)

        second_event_time = datetime(day.year, day.month, day.day, 7)
        third_event_time = datetime(day.year, day.month, day.day, 9, 30)
        third_event_type = ActivityType.WORK
        break_event_time = datetime(day.year, day.month, day.day, 12, 13)
        fifth_event_time = datetime(day.year, day.month, day.day, 12, 53)
        fifth_event_type = ActivityType.WORK

        expected_changes = []
        for team_mate_id in self.team_ids:
            expected_changes.extend(
                [
                    DBEntryUpdate(
                        model=Activity,
                        before=None,
                        after=dict(
                            type=(
                                ActivityType.DRIVE
                                if team_mate_id == self.team_leader.id
                                else ActivityType.SUPPORT
                            ),
                            reception_time=second_event_time,
                            start_time=second_event_time,
                            end_time=third_event_time,
                            user_id=team_mate_id,
                            submitter_id=self.team_leader.id,
                            mission_id=mission_id,
                        ),
                    ),
                    DBEntryUpdate(
                        model=Activity,
                        before=dict(
                            user_id=team_mate_id,
                            mission_id=mission_id,
                            start_time=time,
                            end_time=None,
                        ),
                        after=dict(
                            user_id=team_mate_id,
                            mission_id=mission_id,
                            start_time=time,
                            end_time=second_event_time,
                        ),
                    ),
                ]
            )
            expected_changes.append(
                DBEntryUpdate(
                    model=Activity,
                    before=None,
                    after=dict(
                        type=third_event_type,
                        reception_time=third_event_time,
                        start_time=third_event_time,
                        end_time=break_event_time,
                        user_id=team_mate_id,
                        submitter_id=self.team_leader.id,
                        mission_id=mission_id,
                    ),
                )
            )
            expected_changes.append(
                DBEntryUpdate(
                    model=Activity,
                    before=None,
                    after=dict(
                        type=fifth_event_type,
                        reception_time=fifth_event_time,
                        start_time=fifth_event_time,
                        end_time=None,
                        user_id=team_mate_id,
                        submitter_id=self.team_leader.id,
                        mission_id=mission_id,
                    ),
                )
            )

        with test_db_changes(
            expected_changes, watch_models=[Activity, Mission]
        ):
            for team_mate_id in self.team_ids:
                make_authenticated_request(
                    time=second_event_time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.log_activity,
                    variables=dict(
                        type=(
                            ActivityType.DRIVE
                            if team_mate_id == self.team_leader.id
                            else ActivityType.SUPPORT
                        ),
                        start_time=second_event_time,
                        mission_id=mission_id,
                        user_id=team_mate_id,
                    ),
                )
                response = make_authenticated_request(
                    time=third_event_time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.log_activity,
                    variables=dict(
                        type=third_event_type,
                        start_time=third_event_time,
                        mission_id=mission_id,
                        user_id=team_mate_id,
                    ),
                )
                activity_to_stop_id = response["data"]["activities"][
                    "logActivity"
                ]["id"]
                make_authenticated_request(
                    time=break_event_time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.edit_activity,
                    variables=dict(
                        activity_id=activity_to_stop_id,
                        end_time=break_event_time,
                    ),
                )
                make_authenticated_request(
                    time=fifth_event_time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.log_activity,
                    variables=dict(
                        type=fifth_event_type,
                        start_time=fifth_event_time,
                        mission_id=mission_id,
                        user_id=team_mate_id,
                    ),
                )

        return mission_id

    def test_log_activity_list_with_activity_duplicates(self):
        """Logging activities for the team,

        with two subsequent activities having the same type (no switch)
        """
        mission_id = self.test_log_linear_activity_list()

        sixth_event_time = datetime(2020, 2, 7, 14)

        sixth_event_type = ActivityType.WORK

        with test_db_changes([], watch_models=[Activity, Mission]):
            for team_mate_id in self.team_ids:
                make_authenticated_request(
                    time=sixth_event_time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.log_activity,
                    variables=dict(
                        type=sixth_event_type,
                        start_time=sixth_event_time,
                        mission_id=mission_id,
                        user_id=team_mate_id,
                    ),
                )

    def test_log_standard_mission(self, day=datetime(2020, 2, 7)):
        mission_id = self.test_log_linear_activity_list(day)

        fifth_event_time = datetime(day.year, day.month, day.day, 12, 53)
        mission_end_time = datetime(day.year, day.month, day.day, 16)

        expected_changes = []
        for team_mate_id in self.team_ids:
            expected_changes.append(
                DBEntryUpdate(
                    model=Activity,
                    before=dict(
                        user_id=team_mate_id,
                        mission_id=mission_id,
                        start_time=fifth_event_time,
                        end_time=None,
                    ),
                    after=dict(
                        user_id=team_mate_id,
                        mission_id=mission_id,
                        start_time=fifth_event_time,
                        end_time=mission_end_time,
                    ),
                )
            )

        with test_db_changes(
            expected_changes, watch_models=[Activity, Mission]
        ):
            for team_mate_id in self.team_ids:
                make_authenticated_request(
                    time=mission_end_time,
                    submitter_id=self.team_leader.id,
                    query=ApiRequests.end_mission,
                    variables=dict(
                        end_time=mission_end_time,
                        mission_id=mission_id,
                        user_id=team_mate_id,
                    ),
                )
        return mission_id

    def test_should_not_log_activity_twice(self):
        self.begin_mission(datetime(2020, 2, 7, 6))
        self.begin_mission(datetime(2020, 2, 7, 6), should_fail=True)

    def test_can_not_log_mission_inside_mission_break(self):
        # A mission with a break inside
        _log_activities_in_mission(
            submitter=self.team_leader,
            company=self.company,
            user=self.team_leader,
            work_periods=[
                WorkPeriod(
                    start_time=get_time(2, 8), end_time=get_time(2, 10)
                ),
                WorkPeriod(
                    start_time=get_time(2, 15), end_time=get_time(2, 16)
                ),
            ],
        )

        # Can't log a holiday inside the break
        response = make_authenticated_request(
            time=get_time(how_many_days_ago=2, hour=21),
            submitter_id=self.team_leader.id,
            query=ApiRequests.log_holiday,
            variables=dict(
                companyId=self.company.id,
                userId=self.team_leader.id,
                startTime=get_time(how_many_days_ago=2, hour=11),
                endTime=get_time(how_many_days_ago=2, hour=13),
                title="Accident du travail",
            ),
        )
        errors = response.get("errors")
        self.assertEqual(
            errors[0]["extensions"]["code"], OverlappingMissionsError.code
        )

    def test_can_not_log_mission_inside_mission_break_edge_case(self):
        # A mission with a break inside
        _log_activities_in_mission(
            submitter=self.team_leader,
            company=self.company,
            user=self.team_leader,
            work_periods=[
                WorkPeriod(
                    start_time=get_time(2, 8), end_time=get_time(2, 10)
                ),
                WorkPeriod(
                    start_time=get_time(2, 15), end_time=get_time(2, 16)
                ),
            ],
        )

        # Can't log a holiday inside the break even if end time is same as start of PM work time
        response = make_authenticated_request(
            time=get_time(how_many_days_ago=2, hour=21),
            submitter_id=self.team_leader.id,
            query=ApiRequests.log_holiday,
            variables=dict(
                companyId=self.company.id,
                userId=self.team_leader.id,
                startTime=get_time(how_many_days_ago=2, hour=11),
                endTime=get_time(how_many_days_ago=2, hour=15),
                title="Accident du travail",
            ),
        )
        errors = response.get("errors")
        self.assertEqual(
            errors[0]["extensions"]["code"], OverlappingMissionsError.code
        )


class TestPastRegistrationMotif(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()
        self.worker = UserFactory.create(post__company=self.company)

    def _create_mission(self, time, past_registration_justification=None):
        variables = {"company_id": self.company.id}
        if past_registration_justification is not None:
            variables["past_registration_justification"] = (
                past_registration_justification
            )
        response = make_authenticated_request(
            time=time,
            submitter_id=self.worker.id,
            query=ApiRequests.create_mission,
            variables=variables,
        )
        return response["data"]["activities"]["createMission"]["id"]

    def _log_own_activity(self, now, start_time, mission_id, context=None):
        return make_authenticated_request(
            time=now,
            submitter_id=self.worker.id,
            query=ApiRequests.log_activity,
            variables=dict(
                start_time=start_time,
                mission_id=mission_id,
                type=ActivityType.WORK,
                switch=True,
                context=context,
            ),
        )

    def _assert_error_code(self, response, code):
        errors = response.get("errors")
        self.assertTrue(errors)
        self.assertEqual(errors[0]["extensions"]["code"], code)

    def test_motif_required_in_window_without_motif_is_rejected(self):
        now = datetime(2020, 2, 7, 10)
        mission_id = self._create_mission(now)
        response = self._log_own_activity(
            now, start_time=datetime(2020, 2, 7, 9), mission_id=mission_id
        )
        self._assert_error_code(response, "MISSING_PAST_REGISTRATION_MOTIF")

    def test_motif_valid_in_window_is_accepted_and_stored(self):
        now = datetime(2020, 2, 7, 10)
        mission_id = self._create_mission(now)
        with test_db_changes(
            {
                "version": DBEntryUpdate(
                    model=ActivityVersion,
                    before=None,
                    after=dict(context={"comment": "oubli"}),
                )
            },
            watch_models=[ActivityVersion],
        ):
            response = self._log_own_activity(
                now,
                start_time=datetime(2020, 2, 7, 9),
                mission_id=mission_id,
                context={"comment": "oubli"},
            )
        self.assertIsNone(response.get("errors"))

    def test_motif_outside_enum_is_rejected(self):
        now = datetime(2020, 2, 7, 10)
        mission_id = self._create_mission(now)
        response = self._log_own_activity(
            now,
            start_time=datetime(2020, 2, 7, 9),
            mission_id=mission_id,
            context={"comment": "not_a_motif"},
        )
        self._assert_error_code(response, "INVALID_PAST_REGISTRATION_MOTIF")

    def test_client_id_header_alone_does_not_bypass_motif(self):
        now = datetime(2020, 2, 7, 10)
        mission_id = self._create_mission(now)
        with freeze_time(now):
            response = test_post_graphql(
                query=ApiRequests.log_activity,
                mock_authentication_with_user=self.worker,
                variables={
                    "startTime": to_timestamp(datetime(2020, 2, 7, 9)),
                    "missionId": mission_id,
                    "type": ActivityType.WORK,
                    "switch": True,
                    "context": {"comment": "not_a_motif"},
                },
                headers={"X-CLIENT-ID": "1"},
            )
        self._assert_error_code(
            response.json, "INVALID_PAST_REGISTRATION_MOTIF"
        )

    def test_no_motif_required_beyond_24h(self):
        now = datetime(2020, 2, 7, 10)
        mission_id = self._create_mission(now)
        response = self._log_own_activity(
            now, start_time=datetime(2020, 2, 6, 3), mission_id=mission_id
        )
        self.assertIsNone(response.get("errors"))

    def test_window_boundaries(self):
        ref = datetime(2020, 2, 7, 10)
        self.assertFalse(
            past_registration_requires_motif(ref, ref - timedelta(minutes=3))
        )
        self.assertFalse(
            past_registration_requires_motif(ref, ref - timedelta(minutes=5))
        )
        self.assertTrue(
            past_registration_requires_motif(
                ref, ref - timedelta(minutes=5, seconds=1)
            )
        )
        self.assertTrue(
            past_registration_requires_motif(ref, ref - timedelta(hours=1))
        )
        self.assertTrue(
            past_registration_requires_motif(ref, ref - timedelta(hours=24))
        )
        self.assertFalse(
            past_registration_requires_motif(
                ref, ref - timedelta(hours=24, seconds=1)
            )
        )
        self.assertFalse(past_registration_requires_motif(ref, None))

    def _log_with_creation_time(self, received_at, start_time, creation_time):
        mission_id = self._create_mission(start_time)
        return make_authenticated_request(
            time=received_at,
            submitter_id=self.worker.id,
            query=ApiRequests.log_activity,
            variables=dict(
                start_time=start_time,
                creation_time=creation_time,
                mission_id=mission_id,
                type=ActivityType.WORK,
                switch=True,
            ),
        )

    def test_offline_replay_uses_client_creation_time(self):
        tapped_at = datetime(2020, 2, 7, 9)

        response = self._log_with_creation_time(
            datetime(2020, 2, 7, 9, 30), tapped_at, tapped_at
        )

        self.assertIsNone(response.get("errors"))

    def test_creation_time_after_reception_is_ignored(self):
        response = self._log_with_creation_time(
            datetime(2020, 2, 7, 9, 30),
            datetime(2020, 2, 7, 9),
            datetime(2020, 2, 8, 10),
        )

        self._assert_error_code(response, "MISSING_PAST_REGISTRATION_MOTIF")

    def test_no_motif_required_when_mission_already_justified(self):
        now = datetime(2020, 2, 7, 10)
        mission_id = self._create_mission(
            now, past_registration_justification="oubli"
        )
        response = self._log_own_activity(
            now, start_time=datetime(2020, 2, 7, 9), mission_id=mission_id
        )
        self.assertIsNone(response.get("errors"))
