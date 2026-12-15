from datetime import date, datetime, timedelta
from unittest.mock import patch

from celery.exceptions import Retry
from kombu.exceptions import OperationalError

from app import app, db, mailer
from app.helpers.mail import InvalidEmailAddressError, MailjetError
from app.jobs.emails.detachment_request import send_detachment_email
from app.domain.user import HIDDEN_EMAIL
from app.helpers.errors import (
    AuthorizationError,
    InvalidParamsError,
    ActivityExistAfterEmploymentEndDate,
    EmploymentAlreadyTerminated,
)
from app.models import Employment
from app.tests import BaseTest, test_post_graphql
from app.tests.helpers import (
    make_authenticated_request,
    ApiRequests,
)
from app.seed import UserFactory, CompanyFactory, EmploymentFactory
from app.models.employment import EmploymentRequestValidationStatus
from app.models.activity import ActivityType
from app.seed.factories import ActivityFactory, MissionFactory


class TestEmployment(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()
        self.user_primary_admin = UserFactory.create(
            first_name="Tim",
            last_name="Leader",
            post__company=self.company,
            post__has_admin_rights=True,
        )
        self.primary_admin_employment_id = self.user_primary_admin.employments[
            0
        ].id
        self.user_secondary_admin = UserFactory.create(
            first_name="Tim",
            last_name="Leader",
            post__company=self.company,
            post__has_admin_rights=True,
        )
        self.secondary_admin_employment_id = (
            self.user_secondary_admin.employments[0].id
        )
        self.user_worker = UserFactory.create(
            first_name="Tim",
            last_name="Worker",
            post__company=self.company,
            post__has_admin_rights=False,
        )
        self.worker_employment_id = self.user_worker.employments[0].id

    def get_admined_employments(
        self, admin_id, user_ids=None, latest_per_user=False
    ):
        variables = {"id": admin_id, "latest_per_user": latest_per_user}
        if user_ids is not None:
            variables["user_ids"] = user_ids
        return make_authenticated_request(
            time=datetime.now(),
            submitter_id=admin_id,
            query=ApiRequests.admined_companies_employments,
            unexposed_query=False,
            variables=variables,
        )["data"]["user"]["adminedCompanies"][0]["employments"]

    def test_change_role_to_admin(self, time=datetime(2020, 2, 7, 6)):
        worker_employment = Employment.query.get(self.worker_employment_id)
        self.assertFalse(worker_employment.has_admin_rights)
        make_authenticated_request(
            time=time,
            submitter_id=self.user_primary_admin.id,
            query=ApiRequests.change_employee_role,
            variables={
                "employment_id": self.worker_employment_id,
                "has_admin_rights": True,
            },
        )
        worker_employment = Employment.query.get(self.worker_employment_id)
        self.assertTrue(worker_employment.has_admin_rights)

    def test_change_role_to_worker(self, time=datetime(2020, 2, 7, 6)):
        worker_employment = Employment.query.get(
            self.secondary_admin_employment_id
        )
        self.assertTrue(worker_employment.has_admin_rights)
        make_authenticated_request(
            time=time,
            submitter_id=self.user_primary_admin.id,
            query=ApiRequests.change_employee_role,
            variables={
                "employment_id": self.worker_employment_id,
                "has_admin_rights": False,
            },
        )
        worker_employment = Employment.query.get(self.worker_employment_id)
        self.assertFalse(worker_employment.has_admin_rights)

    def test_change_own_role(self, time=datetime(2020, 2, 7, 6)):
        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_primary_admin.id,
            query=ApiRequests.change_employee_role,
            variables={
                "employment_id": self.primary_admin_employment_id,
                "has_admin_rights": False,
            },
        )
        self.assertEqual(
            response["errors"][0]["extensions"]["code"],
            "USER_SELF_CHANGE_ROLE",
        )

    def test_change_role_with_not_admin(self, time=datetime(2020, 2, 7, 6)):
        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_worker.id,
            query=ApiRequests.change_employee_role,
            variables={
                "employment_id": self.primary_admin_employment_id,
                "has_admin_rights": False,
            },
        )
        self.assertEqual(
            response["errors"][0]["extensions"]["code"], "AUTHORIZATION_ERROR"
        )

    def test_terminate_own_employment(self, time=datetime(2020, 2, 7, 6)):
        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_primary_admin.id,
            query=ApiRequests.terminate_employment,
            variables={
                "employment_id": self.primary_admin_employment_id,
                "end_date": "2020-02-07",
            },
        )
        self.assertEqual(
            response["errors"][0]["extensions"]["code"],
            "USER_SELF_TERMINATE_EMPLOYMENT",
        )

    def test_terminate_employment_for_worker(
        self, time=datetime(2020, 2, 7, 6)
    ):
        worker_employment = Employment.query.get(
            self.secondary_admin_employment_id
        )
        self.assertIsNone(worker_employment.end_date)
        make_authenticated_request(
            time=time,
            submitter_id=self.user_primary_admin.id,
            query=ApiRequests.terminate_employment,
            variables={
                "employment_id": self.worker_employment_id,
                "end_date": "2020-02-07",
            },
        )
        worker_employment = Employment.query.get(self.worker_employment_id)
        self.assertIsNotNone(worker_employment.end_date)

    def test_email_is_visible_if_hide_email_is_false(self):
        worker_employment = Employment.query.get(self.worker_employment_id)
        self.assertFalse(worker_employment.hide_email)

        query_employments = self.get_admined_employments(
            self.user_primary_admin.id
        )
        worker_employment = [
            e
            for e in query_employments
            if e["id"] == self.worker_employment_id
        ][0]

        self.assertEqual(
            worker_employment["user"]["email"], self.user_worker.email
        )

    def test_email_is_hidden_if_hide_email_is_true(
        self, time=datetime(2020, 2, 7, 6)
    ):
        worker_employment = Employment.query.get(self.worker_employment_id)
        worker_employment.hide_email = True
        db.session.commit()

        query_employments = self.get_admined_employments(
            self.user_primary_admin.id
        )
        worker_employment = [
            e
            for e in query_employments
            if e["id"] == self.worker_employment_id
        ][0]

        self.assertEqual(worker_employment["user"]["email"], HIDDEN_EMAIL)

    def test_filter_employments_by_user_ids(self):
        query_employments = self.get_admined_employments(
            self.user_primary_admin.id,
            user_ids=[self.user_worker.id],
            latest_per_user=True,
        )

        self.assertEqual(len(query_employments), 1)
        self.assertEqual(query_employments[0]["id"], self.worker_employment_id)

    def test_filter_employments_by_several_user_ids(self):
        query_employments = self.get_admined_employments(
            self.user_primary_admin.id,
            user_ids=[
                self.user_primary_admin.id,
                self.user_secondary_admin.id,
            ],
            latest_per_user=True,
        )

        self.assertCountEqual(
            [e["id"] for e in query_employments],
            [
                self.primary_admin_employment_id,
                self.secondary_admin_employment_id,
            ],
        )

    def test_no_user_ids_filter_returns_all_employments(self):
        query_employments = self.get_admined_employments(
            self.user_primary_admin.id, latest_per_user=True
        )

        self.assertCountEqual(
            [e["id"] for e in query_employments],
            [
                self.primary_admin_employment_id,
                self.secondary_admin_employment_id,
                self.worker_employment_id,
            ],
        )

    def create_pending_invite_to_existing_user(
        self, invite_email, account_email
    ):
        invitee = UserFactory.create(email=account_email)
        employment = EmploymentFactory.create(
            company=self.company,
            user=invitee,
            submitter=self.user_primary_admin,
            validation_status=EmploymentRequestValidationStatus.PENDING,
            email=invite_email,
            has_admin_rights=False,
        )
        return invitee, employment

    def test_pending_invite_to_existing_user_does_not_break_admin_query(self):
        _, employment = self.create_pending_invite_to_existing_user(
            invite_email="pending.invite@example.test",
            account_email="real.account@example.test",
        )
        employment_id = employment.id

        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.user_primary_admin.id,
            query=ApiRequests.admined_companies_employments,
            unexposed_query=False,
            variables={"id": self.user_primary_admin.id},
        )

        self.assertIsNone(response.get("errors"))
        pending = [
            e
            for e in response["data"]["user"]["adminedCompanies"][0][
                "employments"
            ]
            if e["id"] == employment_id
        ][0]
        self.assertIsNone(pending["user"]["email"])

    def test_employment_email_does_not_leak_account_email_of_pending_invite(
        self,
    ):
        invitee, employment = self.create_pending_invite_to_existing_user(
            invite_email="pending.invite@example.test",
            account_email="real.account@example.test",
        )
        employment_id = employment.id
        account_email = invitee.email

        employments = self.get_admined_employments(self.user_primary_admin.id)
        pending = [e for e in employments if e["id"] == employment_id][0]

        self.assertEqual(pending["email"], "pending.invite@example.test")
        self.assertNotEqual(pending["email"], account_email)


class TestReattachEmployment(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()
        self.user_admin = UserFactory.create(
            first_name="Admin",
            last_name="User",
            post__company=self.company,
            post__has_admin_rights=True,
        )
        self.user_worker = UserFactory.create(
            first_name="Worker",
            last_name="User",
            post__company=self.company,
            post__has_admin_rights=False,
        )
        self.worker_employment = self.user_worker.employments[0]

    def test_reattach_terminated_employment(
        self, time=datetime(2020, 2, 7, 6)
    ):
        from datetime import date

        # Terminate the employment first
        self.worker_employment.end_date = date(2020, 2, 1)
        db.session.commit()

        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNone(response.get("errors"))
        result = response["data"]["employments"]["reattachEmployment"]
        new_employment = result["employment"]
        self.assertTrue(result["emailSent"])
        self.assertIsNone(new_employment["endDate"])
        self.assertEqual(new_employment["validationStatus"], "approved")
        self.assertFalse(new_employment["hasAdminRights"])

    def test_reattach_preserves_admin_rights(
        self, time=datetime(2020, 2, 7, 6)
    ):
        from datetime import date

        # Give admin rights then terminate
        self.worker_employment.has_admin_rights = True
        self.worker_employment.end_date = date(2020, 2, 1)
        db.session.commit()

        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNone(response.get("errors"))
        new_employment = response["data"]["employments"]["reattachEmployment"][
            "employment"
        ]
        self.assertTrue(new_employment["hasAdminRights"])

    def test_reattach_fails_for_non_admin(self, time=datetime(2020, 2, 7, 6)):
        from datetime import date

        other_worker = UserFactory.create(
            first_name="Other",
            last_name="Worker",
            post__company=self.company,
            post__has_admin_rights=False,
        )
        self.worker_employment.end_date = date(2020, 2, 1)
        db.session.commit()

        response = make_authenticated_request(
            time=time,
            submitter_id=other_worker.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNotNone(response.get("errors"))
        self.assertEqual(
            response["errors"][0]["extensions"]["code"], "AUTHORIZATION_ERROR"
        )

    def test_reattach_fails_when_no_terminated_employment(
        self, time=datetime(2020, 2, 7, 6)
    ):
        # Employment is still active (no end_date)
        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNotNone(response.get("errors"))
        self.assertEqual(
            response["errors"][0]["extensions"]["code"], "INVALID_INPUTS"
        )

    def test_reattach_fails_when_active_employment_exists(
        self, time=datetime(2020, 2, 7, 6)
    ):
        from datetime import date
        from app.models.employment import EmploymentRequestValidationStatus

        # Terminate existing employment, then reattach, then try again
        self.worker_employment.end_date = date(2020, 1, 15)
        db.session.commit()

        # First reattach should work
        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )
        self.assertIsNone(response.get("errors"))

        # Second reattach should fail - active employment now exists
        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNotNone(response.get("errors"))
        self.assertEqual(
            response["errors"][0]["extensions"]["code"], "INVALID_INPUTS"
        )

    def test_reattach_same_day_cancels_termination(
        self, time=datetime(2020, 2, 7, 6)
    ):
        from datetime import date

        # Terminate the employment on the same day as the reattach request
        # The test runs at 2020-02-07, so we set end_date to 2020-02-07
        same_day = date(2020, 2, 7)
        self.worker_employment.end_date = same_day
        original_employment_id = self.worker_employment.id
        db.session.commit()

        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNone(response.get("errors"))
        reattached_employment = response["data"]["employments"][
            "reattachEmployment"
        ]["employment"]

        # Same-day reattach should cancel termination, not create new employment
        self.assertEqual(reattached_employment["id"], original_employment_id)
        self.assertIsNone(reattached_employment["endDate"])
        self.assertEqual(reattached_employment["validationStatus"], "approved")

    def test_reattach_dismissed_employment(self, time=datetime(2020, 2, 7, 6)):
        """Test reattaching a dismissed (not terminated) employment."""
        # Dismiss the employment (not terminate with end_date)
        self.worker_employment.dismissed_at = datetime(2020, 2, 1)
        self.worker_employment.dismiss_author_id = self.user_admin.id
        original_employment_id = self.worker_employment.id
        db.session.commit()

        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNone(response.get("errors"))
        result = response["data"]["employments"]["reattachEmployment"]
        reattached_employment = result["employment"]

        # Dismissed employment should be reactivated, not create new
        self.assertEqual(reattached_employment["id"], original_employment_id)
        self.assertIsNone(reattached_employment["endDate"])
        self.assertEqual(reattached_employment["validationStatus"], "approved")
        self.assertTrue(result["emailSent"])

        # Verify dismissed_at was cleared in DB
        refreshed_employment = Employment.query.get(original_employment_id)
        self.assertIsNone(refreshed_employment.dismissed_at)
        self.assertIsNone(refreshed_employment.dismiss_author_id)

    def test_reattach_preserves_team_id(self, time=datetime(2020, 2, 7, 6)):
        """Test that team_id is preserved when reattaching terminated employment."""
        from datetime import date
        from app.models.team import Team

        # Create a team and assign the worker to it
        team = Team(name="Test Team", company_id=self.company.id)
        db.session.add(team)
        db.session.flush()

        self.worker_employment.team_id = team.id
        self.worker_employment.end_date = date(2020, 2, 1)
        db.session.commit()

        response = make_authenticated_request(
            time=time,
            submitter_id=self.user_admin.id,
            query=ApiRequests.reattach_employment,
            variables={
                "userId": self.user_worker.id,
                "companyId": self.company.id,
            },
        )

        self.assertIsNone(response.get("errors"))
        new_employment = response["data"]["employments"]["reattachEmployment"][
            "employment"
        ]

        # team_id should be preserved from terminated employment
        self.assertEqual(new_employment["teamId"], team.id)


class TestEmploymentStatusProperties(BaseTest):
    """Tests for is_active, is_terminated, is_inactive, and status hybrid properties."""

    def setUp(self):
        super().setUp()
        from datetime import date, timedelta
        from app.models.employment import EmploymentRequestValidationStatus

        self.company = CompanyFactory.create()
        self.user_admin = UserFactory.create(
            first_name="Admin",
            last_name="User",
            post__company=self.company,
            post__has_admin_rights=True,
        )
        self.user_worker = UserFactory.create(
            first_name="Worker",
            last_name="User",
            post__company=self.company,
            post__has_admin_rights=False,
        )
        self.employment = self.user_worker.employments[0]

    def test_active_employment_status(self):
        """An approved employment with no end_date and recent activity should be ACTIVE."""
        self.employment.last_active_at = datetime.now()
        db.session.commit()

        self.assertTrue(self.employment.is_active)
        self.assertFalse(self.employment.is_terminated)
        self.assertFalse(self.employment.is_inactive)
        self.assertEqual(self.employment.status, "ACTIVE")

    def test_employment_never_active_attached_long_ago_is_inactive(self):
        """An employment that never had any activity (last_active_at is
        None) and started more than 3 months ago should be INACTIVE."""
        self.employment.start_date = date.today() - timedelta(days=91)
        db.session.commit()
        self.assertIsNone(self.employment.last_active_at)

        self.assertTrue(self.employment.is_active)
        self.assertTrue(self.employment.is_inactive)
        self.assertEqual(self.employment.status, "INACTIVE")

    def test_employment_never_active_attached_recently_is_active(self):
        self.employment.start_date = date.today() - timedelta(days=89)
        db.session.commit()

        self.assertFalse(self.employment.is_inactive)
        self.assertEqual(self.employment.status, "ACTIVE")

    def test_employment_never_active_invitation_accepted_recently_is_active(
        self,
    ):
        self.employment.start_date = date.today() - timedelta(days=120)
        self.employment.validation_time = datetime.now() - timedelta(days=89)
        db.session.commit()

        self.assertFalse(self.employment.is_inactive)

    def test_admin_employment_never_active_is_not_inactive(self):
        admin_employment = self.user_admin.employments[0]
        self.assertIsNone(admin_employment.last_active_at)

        self.assertFalse(admin_employment.is_inactive)

    def test_terminated_employment_status(self):
        """An employment with end_date in the past should be TERMINATED."""
        from datetime import date, timedelta

        self.employment.end_date = date.today() - timedelta(days=1)
        db.session.commit()

        self.assertFalse(self.employment.is_active)
        self.assertTrue(self.employment.is_terminated)
        self.assertFalse(self.employment.is_inactive)
        self.assertEqual(self.employment.status, "TERMINATED")

    def test_dismissed_employment_status(self):
        """A dismissed employment should have DISMISSED status."""
        self.employment.dismissed_at = datetime.now()
        self.employment.dismiss_author_id = self.user_admin.id
        db.session.commit()

        self.assertFalse(self.employment.is_active)
        self.assertFalse(self.employment.is_terminated)
        self.assertEqual(self.employment.status, "DISMISSED")

    def test_pending_employment_status(self):
        """A pending employment should have PENDING status."""
        from app.models.employment import EmploymentRequestValidationStatus

        self.employment.validation_status = (
            EmploymentRequestValidationStatus.PENDING
        )
        db.session.commit()

        self.assertFalse(self.employment.is_active)
        self.assertEqual(self.employment.status, "PENDING")

    def test_rejected_employment_status(self):
        """A rejected employment should have REJECTED status."""
        from app.models.employment import EmploymentRequestValidationStatus

        self.employment.validation_status = (
            EmploymentRequestValidationStatus.REJECTED
        )
        db.session.commit()

        self.assertFalse(self.employment.is_active)
        self.assertEqual(self.employment.status, "REJECTED")

    def test_inactive_employment_status(self):
        """An employment with no activity for 3+ months should be INACTIVE."""
        from datetime import timedelta

        # Set last_active_at to more than 90 days ago
        self.employment.last_active_at = datetime.now() - timedelta(days=91)
        db.session.commit()

        self.assertTrue(self.employment.is_active)
        self.assertTrue(self.employment.is_inactive)
        self.assertEqual(self.employment.status, "INACTIVE")

    def test_active_with_recent_activity(self):
        """An employment with recent activity should be ACTIVE, not INACTIVE."""
        from datetime import timedelta

        self.employment.last_active_at = datetime.now() - timedelta(days=30)
        db.session.commit()

        self.assertTrue(self.employment.is_active)
        self.assertFalse(self.employment.is_inactive)
        self.assertEqual(self.employment.status, "ACTIVE")

    def test_employment_ending_today_is_still_active(self):
        """An employment with end_date = today should still be active."""
        from datetime import date

        self.employment.end_date = date.today()
        self.employment.last_active_at = datetime.now()
        db.session.commit()

        self.assertTrue(self.employment.is_active)
        self.assertFalse(self.employment.is_terminated)
        self.assertEqual(self.employment.status, "ACTIVE")


class TestRequestDetachment(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()
        admin = UserFactory.create(
            post__company=self.company, post__has_admin_rights=True
        )
        worker = UserFactory.create(post__company=self.company)
        another_worker = UserFactory.create(post__company=self.company)
        self.admin_id = admin.id
        self.worker_id = worker.id
        self.another_worker_id = another_worker.id
        self.worker_employment_id = worker.employments[0].id

    def test_worker_can_request_detachment(self):
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        result = response["data"]["employments"]["requestDetachment"]
        self.assertIsNotNone(result["detachmentRequest"])
        self.assertIn("requestedAt", result["detachmentRequest"])
        self.assertEqual(
            result["detachmentRequest"]["requestedAt"],
            result["detachmentRequest"]["lastSentAt"],
        )
        db_employment = Employment.query.get(self.worker_employment_id)
        self.assertIsNotNone(db_employment.detachment_request)

    def test_another_worker_cannot_request_detachment(self):
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.another_worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        self.assertEqual(
            AuthorizationError.code,
            response["errors"][0]["extensions"]["code"],
        )

    def test_admin_cannot_request_detachment_for_worker(self):
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.admin_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        self.assertEqual(
            AuthorizationError.code,
            response["errors"][0]["extensions"]["code"],
        )

    def test_cooldown_48h_enforced(self):
        make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        self.assertEqual(
            InvalidParamsError.code,
            response["errors"][0]["extensions"]["code"],
        )

    def test_relance_after_cooldown(self):
        past_ts = int((datetime.now() - timedelta(hours=49)).timestamp())
        employment = Employment.query.get(self.worker_employment_id)
        employment.detachment_request = {
            "requested_at": past_ts,
            "last_sent_at": past_ts,
        }
        db.session.commit()

        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        result = response["data"]["employments"]["requestDetachment"]
        self.assertEqual(
            past_ts,
            result["detachmentRequest"]["requestedAt"],
        )
        self.assertGreater(
            result["detachmentRequest"]["lastSentAt"],
            result["detachmentRequest"]["requestedAt"],
        )

    def test_nonexistent_employment_returns_error(self):
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=999999,
            ),
        )
        self.assertEqual(
            InvalidParamsError.code,
            response["errors"][0]["extensions"]["code"],
        )

    def test_terminated_employment_cannot_request_detachment(self):
        employment = Employment.query.get(self.worker_employment_id)
        employment.end_date = date.today() - timedelta(days=1)
        db.session.commit()

        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.worker_id,
            query=ApiRequests.request_detachment,
            variables=dict(
                employment_id=self.worker_employment_id,
            ),
        )
        self.assertEqual(
            InvalidParamsError.code,
            response["errors"][0]["extensions"]["code"],
        )

    def _request_detachment_with_emails_enabled(self, delay_side_effect=None):
        app.config["DISABLE_EMAIL"] = False
        try:
            with patch(
                "app.controllers.employment.send_detachment_email"
            ) as mock_task:
                mock_task.delay.side_effect = delay_side_effect
                response = make_authenticated_request(
                    time=datetime.now(),
                    submitter_id=self.worker_id,
                    query=ApiRequests.request_detachment,
                    variables=dict(employment_id=self.worker_employment_id),
                )
        finally:
            app.config["DISABLE_EMAIL"] = True
        return response, mock_task

    def test_request_enqueues_one_task_per_admin(self):
        second_admin = UserFactory.create(
            post__company=self.company, post__has_admin_rights=True
        )
        response, mock_task = self._request_detachment_with_emails_enabled()

        self.assertNotIn("errors", response)
        sent_at = Employment.query.get(
            self.worker_employment_id
        ).detachment_request["last_sent_at"]
        self.assertCountEqual(
            [c.args for c in mock_task.delay.call_args_list],
            [
                (self.worker_employment_id, self.admin_id, sent_at, None),
                (self.worker_employment_id, second_admin.id, sent_at, None),
            ],
        )

    def test_relance_enqueues_task_with_request_date(self):
        past = datetime.now() - timedelta(hours=49)
        employment = Employment.query.get(self.worker_employment_id)
        employment.detachment_request = {
            "requested_at": int(past.timestamp()),
            "last_sent_at": int(past.timestamp()),
        }
        db.session.commit()

        _, mock_task = self._request_detachment_with_emails_enabled()

        sent_at = Employment.query.get(
            self.worker_employment_id
        ).detachment_request["last_sent_at"]
        mock_task.delay.assert_called_once_with(
            self.worker_employment_id,
            self.admin_id,
            sent_at,
            past.strftime("%d/%m/%Y"),
        )

    def test_request_releases_cooldown_when_enqueue_fails(self):
        response, _ = self._request_detachment_with_emails_enabled(
            delay_side_effect=OperationalError("Redis unavailable")
        )

        self.assertEqual(
            "INTERNAL_SERVER_ERROR",
            response["errors"][0]["extensions"]["code"],
        )
        detachment_request = Employment.query.get(
            self.worker_employment_id
        ).detachment_request
        self.assertIsNotNone(detachment_request["requested_at"])
        self.assertIsNone(detachment_request["last_sent_at"])

    def test_task_sends_to_single_admin(self):
        with (
            patch.object(
                mailer, "send_detachment_request_email"
            ) as mock_request,
            patch.object(
                mailer, "send_detachment_relance_email"
            ) as mock_relance,
        ):
            send_detachment_email(self.worker_employment_id, self.admin_id, 0)
            send_detachment_email(
                self.worker_employment_id, self.admin_id, 0, "01/01/2026"
            )

        mock_request.assert_called_once()
        self.assertEqual(mock_request.call_args.args[1].id, self.admin_id)
        mock_relance.assert_called_once()
        self.assertEqual(mock_relance.call_args.args[2], "01/01/2026")

    def test_task_does_not_retry_on_invalid_address(self):
        with patch.object(
            mailer,
            "send_detachment_request_email",
            side_effect=InvalidEmailAddressError("invalid"),
        ):
            # Must not raise, otherwise Celery would retry
            send_detachment_email(self.worker_employment_id, self.admin_id, 0)

    def _set_detachment_request(self, last_sent_at):
        employment = Employment.query.get(self.worker_employment_id)
        employment.detachment_request = {
            "requested_at": 1000,
            "last_sent_at": last_sent_at,
        }
        db.session.commit()

    def _run_failing_task(self, sent_at, retries):
        with patch.object(
            mailer,
            "send_detachment_request_email",
            side_effect=MailjetError("unavailable"),
        ):
            return send_detachment_email.apply(
                args=(self.worker_employment_id, self.admin_id, sent_at),
                retries=retries,
                throw=False,
            )

    def _detachment_request(self):
        return Employment.query.get(
            self.worker_employment_id
        ).detachment_request

    def test_task_releases_cooldown_after_last_retry(self):
        self._set_detachment_request(last_sent_at=2000)

        result = self._run_failing_task(
            sent_at=2000, retries=send_detachment_email.max_retries
        )

        self.assertTrue(result.failed())
        self.assertEqual(
            self._detachment_request(),
            {"requested_at": 1000, "last_sent_at": None},
        )

    def test_task_keeps_cooldown_before_last_retry(self):
        self._set_detachment_request(last_sent_at=2000)

        with patch.object(send_detachment_email, "retry", side_effect=Retry):
            self._run_failing_task(sent_at=2000, retries=0)

        self.assertEqual(self._detachment_request()["last_sent_at"], 2000)

    def test_task_does_not_release_newer_request(self):
        self._set_detachment_request(last_sent_at=3000)

        self._run_failing_task(
            sent_at=2000, retries=send_detachment_email.max_retries
        )

        self.assertEqual(self._detachment_request()["last_sent_at"], 3000)


class TestTemporaryEmployment(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create(allow_temporary_employees=True)
        self.admin = UserFactory.create(
            post__company=self.company, post__has_admin_rights=True
        )
        self.worker = UserFactory.create(
            post__company=self.company,
            post__has_admin_rights=False,
        )
        emp = self.worker.employments[0]
        emp.is_temporary = True
        emp.end_date = date.today() + timedelta(days=30)
        db.session.commit()
        self.employment_id = emp.id

    def _detach_worker(self, end_date):
        emp = Employment.query.get(self.employment_id)
        emp.is_temporary = False
        emp.end_date = end_date
        emp.has_admin_rights = True
        db.session.commit()

    def _update_end_date(self, end_date, user=None, employment_id=None):
        return test_post_graphql(
            ApiRequests.update_temporary_end_date,
            mock_authentication_with_user=user or self.admin,
            variables=dict(
                employmentId=employment_id or self.employment_id,
                endDate=str(end_date),
            ),
        )

    def _reattach(self, end_date):
        return test_post_graphql(
            ApiRequests.reattach_employment,
            mock_authentication_with_user=self.admin,
            variables=dict(
                userId=self.worker.id,
                companyId=self.company.id,
                isTemporary=True,
                endDate=str(end_date),
            ),
        )

    def _invite(self, **variables):
        return test_post_graphql(
            ApiRequests.invite,
            mock_authentication_with_user=self.admin,
            variables=dict(companyId=self.company.id, **variables),
        )

    def _assert_error(self, response, code, message=None):
        errors = response.json.get("errors")
        self.assertIsNotNone(errors)
        self.assertEqual(errors[0]["extensions"]["code"], code)
        if message:
            self.assertIn(message, errors[0]["message"].lower())

    def test_terminate_before_planned_date_accepted(self):
        new_end = date.today() + timedelta(days=5)
        response = test_post_graphql(
            ApiRequests.terminate_employment,
            mock_authentication_with_user=self.admin,
            variables=dict(
                employmentId=self.employment_id, endDate=str(new_end)
            ),
        )
        self.assertIsNone(response.json.get("errors"))
        emp = Employment.query.get(self.employment_id)
        self.assertEqual(emp.end_date, new_end)

    def test_terminate_after_planned_date_refused(self):
        new_end = date.today() + timedelta(days=60)
        response = test_post_graphql(
            ApiRequests.terminate_employment,
            mock_authentication_with_user=self.admin,
            variables=dict(
                employmentId=self.employment_id, endDate=str(new_end)
            ),
        )
        self._assert_error(response, InvalidParamsError.code, "extend")

    def test_extend_end_date(self):
        new_end = date.today() + timedelta(days=60)
        response = self._update_end_date(new_end)
        self.assertIsNone(response.json.get("errors"))
        emp = Employment.query.get(self.employment_id)
        self.assertEqual(emp.end_date, new_end)

    def test_shorten_without_activities(self):
        new_end = date.today() + timedelta(days=5)
        response = self._update_end_date(new_end)
        self.assertIsNone(response.json.get("errors"))
        emp = Employment.query.get(self.employment_id)
        self.assertEqual(emp.end_date, new_end)

    def test_shorten_with_activities_after_refused(self):
        emp = Employment.query.get(self.employment_id)
        activity_date = emp.end_date - timedelta(days=1)
        activity_time = datetime.combine(activity_date, datetime.min.time())
        mission = MissionFactory.create(
            company_id=self.company.id,
            submitter_id=self.admin.id,
            reception_time=activity_time,
        )
        ActivityFactory.create(
            mission=mission,
            user=self.worker,
            submitter=self.admin,
            type=ActivityType.DRIVE,
            reception_time=activity_time,
            start_time=activity_time,
            last_update_time=activity_time,
        )
        new_end = activity_date - timedelta(days=1)
        self._assert_error(
            self._update_end_date(new_end),
            ActivityExistAfterEmploymentEndDate.code,
        )

    def test_update_access_refused_for_worker(self):
        new_end = date.today() + timedelta(days=20)
        self._assert_error(
            self._update_end_date(new_end, user=self.worker),
            AuthorizationError.code,
        )

    def test_update_access_refused_for_other_company_admin(self):
        other_company = CompanyFactory.create()
        other_admin = UserFactory.create(
            post__company=other_company, post__has_admin_rights=True
        )
        new_end = date.today() + timedelta(days=20)
        self._assert_error(
            self._update_end_date(new_end, user=other_admin),
            AuthorizationError.code,
        )

    def test_update_past_date_refused(self):
        past = date.today() - timedelta(days=1)
        self._assert_error(
            self._update_end_date(past),
            InvalidParamsError.code,
            "today or later",
        )

    def test_update_non_temporary_refused(self):
        permanent_emp = EmploymentFactory.create(
            company=self.company,
            has_admin_rights=False,
        )
        self._assert_error(
            self._update_end_date(
                date.today() + timedelta(days=10),
                employment_id=permanent_emp.id,
            ),
            InvalidParamsError.code,
            "only temporary",
        )

    def test_pending_invitation_can_be_updated(self):
        pending_emp = EmploymentFactory.create(
            company=self.company,
            is_temporary=True,
            end_date=date.today() + timedelta(days=30),
            has_admin_rights=False,
            email="pending@test.com",
            validation_status=EmploymentRequestValidationStatus.PENDING,
            validation_time=None,
        )
        new_end = date.today() + timedelta(days=60)
        response = self._update_end_date(new_end, employment_id=pending_emp.id)
        self.assertIsNone(response.json.get("errors"))

    def test_already_terminated_refused(self):
        emp = Employment.query.get(self.employment_id)
        emp.end_date = date.today() - timedelta(days=1)
        db.session.commit()
        self._assert_error(
            self._update_end_date(date.today() + timedelta(days=10)),
            EmploymentAlreadyTerminated.code,
        )

    def test_reattach_as_temporary(self):
        self._detach_worker(date.today() - timedelta(days=1))
        future = date.today() + timedelta(days=30)
        response = self._reattach(future)
        self.assertIsNone(response.json.get("errors"))
        data = response.json["data"]["employments"]["reattachEmployment"]
        self.assertTrue(data["employment"]["isTemporary"])
        self.assertEqual(data["employment"]["endDate"], str(future))
        self.assertFalse(data["employment"]["hasAdminRights"])

    def test_reattach_same_day_as_temporary(self):
        self._detach_worker(date.today())
        future = date.today() + timedelta(days=30)
        response = self._reattach(future)
        self.assertIsNone(response.json.get("errors"))
        data = response.json["data"]["employments"]["reattachEmployment"]
        self.assertTrue(data["employment"]["isTemporary"])
        self.assertFalse(data["employment"]["hasAdminRights"])

    def test_reattach_dismissed_as_temporary(self):
        emp = Employment.query.get(self.employment_id)
        emp.is_temporary = False
        emp.end_date = None
        emp.has_admin_rights = True
        emp.dismissed_at = datetime.now()
        emp.dismiss_author_id = self.admin.id
        db.session.commit()
        future = date.today() + timedelta(days=30)
        response = self._reattach(future)
        self.assertIsNone(response.json.get("errors"))
        data = response.json["data"]["employments"]["reattachEmployment"]
        self.assertTrue(data["employment"]["isTemporary"])
        self.assertFalse(data["employment"]["hasAdminRights"])

    def test_reattach_temporary_option_disabled_refused(self):
        self._detach_worker(date.today() - timedelta(days=1))
        self.company.allow_temporary_employees = False
        db.session.commit()
        self._assert_error(
            self._reattach(date.today() + timedelta(days=30)),
            InvalidParamsError.code,
            "not enabled",
        )

    def test_reattach_temporary_past_date_refused(self):
        self._detach_worker(date.today() - timedelta(days=1))
        past = date.today() - timedelta(days=1)
        self._assert_error(
            self._reattach(past),
            InvalidParamsError.code,
            "today or later",
        )

    def test_change_role_to_admin_refused(self):
        response = test_post_graphql(
            ApiRequests.change_employee_role,
            mock_authentication_with_user=self.admin,
            variables=dict(
                employmentId=self.employment_id, hasAdminRights=True
            ),
        )
        self._assert_error(response, InvalidParamsError.code, "admin rights")

    def test_permanent_with_end_date_accepted(self):
        future = date.today() + timedelta(days=30)
        response = self._invite(mail="perm@test.com", endDate=str(future))
        self.assertIsNone(response.json.get("errors"))
        data = response.json["data"]["employments"]["createEmployment"]
        self.assertEqual(data["endDate"], str(future))
        self.assertFalse(data["isTemporary"])

    def test_temporary_missing_end_date_refused(self):
        self._assert_error(
            self._invite(mail="temp@test.com", isTemporary=True),
            InvalidParamsError.code,
            "requires an end date",
        )

    def test_temporary_option_disabled_refused(self):
        self.company.allow_temporary_employees = False
        db.session.commit()
        self._assert_error(
            self._invite(
                mail="temp@test.com",
                isTemporary=True,
                endDate=str(date.today() + timedelta(days=30)),
            ),
            InvalidParamsError.code,
            "not enabled",
        )

    def test_temporary_with_admin_rights_refused(self):
        self._assert_error(
            self._invite(
                mail="temp@test.com",
                isTemporary=True,
                endDate=str(date.today() + timedelta(days=30)),
                hasAdminRights=True,
            ),
            InvalidParamsError.code,
            "admin rights",
        )

    def test_temporary_past_end_date_refused(self):
        past_start = date.today() - timedelta(days=10)
        past_end = date.today() - timedelta(days=1)
        self._assert_error(
            self._invite(
                mail="temp@test.com",
                isTemporary=True,
                startDate=str(past_start),
                endDate=str(past_end),
            ),
            InvalidParamsError.code,
            "today or later",
        )

    def test_temporary_end_date_before_start_date_refused(self):
        self._assert_error(
            self._invite(
                mail="temp@test.com",
                isTemporary=True,
                startDate=str(date.today() + timedelta(days=10)),
                endDate=str(date.today() + timedelta(days=5)),
            ),
            InvalidParamsError.code,
            "on or after the start date",
        )

    def test_temporary_valid_invitation_succeeds(self):
        future = date.today() + timedelta(days=30)
        response = self._invite(
            mail="temp@test.com",
            isTemporary=True,
            endDate=str(future),
        )
        self.assertIsNone(response.json.get("errors"))
        data = response.json["data"]["employments"]["createEmployment"]
        self.assertTrue(data["isTemporary"])
        self.assertEqual(data["endDate"], str(future))
