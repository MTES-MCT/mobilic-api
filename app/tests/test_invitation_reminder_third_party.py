from datetime import date, datetime, timedelta
from unittest.mock import patch

from app import app, db, mailer
from app.helpers.mail_type import EmailType
from app.helpers.oauth.models import ThirdPartyClientEmployment
from app.models.employment import Employment, EmploymentRequestValidationStatus
from app.models.user import UserAccountStatus
from app.seed import CompanyFactory, EmploymentFactory, UserFactory
from app.seed.factories import (
    OAuth2ClientFactory,
    ThirdPartyClientEmploymentFactory,
)
from app.tests import BaseTest
from app.tests.helpers import ApiRequests, make_authenticated_request


class TestInvitationReminderThirdParty(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()
        self.admin = UserFactory.create(
            post__company=self.company, post__has_admin_rights=True
        )
        self.client = OAuth2ClientFactory.create(
            name="Software", secret="secret"
        )

    def _create_pending_employment(self, status, invite_token=None):
        employee = UserFactory.create(status=status)
        employment = EmploymentFactory.create(
            company=self.company,
            submitter=employee,
            user=employee,
            email=employee.email,
            invite_token=invite_token,
            start_date=date.today(),
            validation_status=EmploymentRequestValidationStatus.PENDING,
            validation_time=None,
        )
        return employment.id

    def _create_link(self, employment_id, created_at=None):
        return ThirdPartyClientEmploymentFactory.create(
            employment_id=employment_id,
            client_id=self.client.id,
            invitation_token=f"token-{employment_id}",
            invitation_token_creation_time=created_at or datetime.now(),
        ).id

    def _remind(self, *employment_ids):
        with patch.object(mailer, "_send_single") as send_mock:
            response = make_authenticated_request(
                time=datetime.now(),
                submitter_id=self.admin.id,
                query=ApiRequests.send_invite_reminder,
                variables={"employment_ids": list(employment_ids)},
            )
        self.assertNotIn("errors", response)
        sent_ids = response["data"]["employments"]["sendInvitationsReminders"][
            "sentToEmploymentIds"
        ]
        return sent_ids, [call.args[0] for call in send_mock.call_args_list]

    def test_reminds_account_creation(self):
        employment_id = self._create_pending_employment(
            UserAccountStatus.THIRD_PARTY_PENDING_APPROVAL
        )
        self._create_link(employment_id)

        sent_ids, messages = self._remind(employment_id)

        self.assertEqual(sent_ids, [employment_id])
        self.assertEqual(
            messages[0].email_type, EmailType.THIRD_PARTY_ACCOUNT_CREATION
        )
        self.assertIn(f"token=token-{employment_id}", messages[0].html)
        self.assertEqual(messages[0].employment.id, employment_id)
        self.assertIsNone(Employment.query.get(employment_id).invite_token)

    def test_reminds_employment_creation_for_active_account(self):
        employment_id = self._create_pending_employment(
            UserAccountStatus.ACTIVE
        )
        self._create_link(employment_id)

        sent_ids, messages = self._remind(employment_id)

        self.assertEqual(sent_ids, [employment_id])
        self.assertEqual(
            messages[0].email_type, EmailType.THIRD_PARTY_EMPLOYMENT_CREATION
        )

    def test_renews_expired_link(self):
        employment_id = self._create_pending_employment(
            UserAccountStatus.THIRD_PARTY_PENDING_APPROVAL
        )
        link_id = self._create_link(
            employment_id,
            created_at=datetime.now()
            - app.config["EMAIL_ACTIVATION_TOKEN_EXPIRATION"]
            - timedelta(days=1),
        )

        _, messages = self._remind(employment_id)

        db.session.expire_all()
        link = ThirdPartyClientEmployment.query.get(link_id)
        self.assertFalse(link.is_expired)
        self.assertNotEqual(link.invitation_token, f"token-{employment_id}")
        self.assertIn(f"token={link.invitation_token}", messages[0].html)

    def test_extends_link_about_to_expire(self):
        validity = app.config["EMAIL_ACTIVATION_TOKEN_EXPIRATION"]
        employment_id = self._create_pending_employment(
            UserAccountStatus.THIRD_PARTY_PENDING_APPROVAL
        )
        link_id = self._create_link(
            employment_id,
            created_at=datetime.now() - validity + timedelta(minutes=5),
        )

        self._remind(employment_id)

        db.session.expire_all()
        link = ThirdPartyClientEmployment.query.get(link_id)
        self.assertEqual(link.invitation_token, f"token-{employment_id}")
        self.assertGreater(
            link.invitation_token_creation_time,
            datetime.now() - timedelta(minutes=1),
        )

    def test_does_not_remind_accepted_or_cancelled_invitation(self):
        accepted_id = self._create_pending_employment(UserAccountStatus.ACTIVE)
        cancelled_id = self._create_pending_employment(
            UserAccountStatus.ACTIVE, invite_token="cancelled-token"
        )
        Employment.query.get(accepted_id).validation_status = (
            EmploymentRequestValidationStatus.APPROVED
        )
        cancelled = Employment.query.get(cancelled_id)
        cancelled.dismissed_at = datetime.now()
        cancelled.dismiss_author_id = self.admin.id
        db.session.commit()

        sent_ids, messages = self._remind(accepted_id, cancelled_id)

        self.assertEqual(sent_ids, [])
        self.assertEqual(messages, [])

    def test_sends_standard_invite_without_link(self):
        employment_id = self._create_pending_employment(
            UserAccountStatus.ACTIVE
        )

        sent_ids, messages = self._remind(employment_id)

        self.assertEqual(sent_ids, [employment_id])
        self.assertEqual(messages[0].email_type, EmailType.INVITATION)
        db.session.expire_all()
        invite_token = Employment.query.get(employment_id).invite_token
        self.assertIsNotNone(invite_token)
        self.assertIn(f"token={invite_token}", messages[0].html)

    def test_unremindable_employment_does_not_block_others(self):
        blocked_id = self._create_pending_employment(
            UserAccountStatus.THIRD_PARTY_PENDING_APPROVAL
        )
        invited_id = self._create_pending_employment(
            UserAccountStatus.ACTIVE, invite_token="standard-token"
        )

        sent_ids, messages = self._remind(blocked_id, invited_id)

        self.assertEqual(sent_ids, [invited_id])
        self.assertEqual(len(messages), 1)
        self.assertIsNone(Employment.query.get(blocked_id).invite_token)
