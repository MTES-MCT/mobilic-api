from argon2 import PasswordHasher

from app import db
from app.helpers.api_key_authentication import (
    check_api_key,
    API_KEY_HTTP_HEADER_NAME,
)
from app.helpers.authentication import (
    CLIENT_ID_HTTP_HEADER_NAME,
    verify_oauth_token_in_request,
)
from app.helpers.errors import ClientSuspendedError
from app.helpers.oauth import get_or_create_token
from app.helpers.oauth.models import OAuth2Client
from app.seed.factories import (
    ThirdPartyApiKeyFactory,
    UserFactory,
)
from app.tests import BaseTest, app
from app.tests.helpers import ApiRequests, make_protected_request


class TestOAuthClientSuspensionViaApiKey(BaseTest):
    def setUp(self):
        super().setUp()

        oauth2_client = OAuth2Client.create_client(
            name="test_client", redirect_uris="http://localhost:3000"
        )
        self.oauth2_client = oauth2_client
        self.client_id = oauth2_client.get_client_id()

        raw_api_key = (
            "012345678901234567890123456789012345678901234567890123456789"
        )
        ph = PasswordHasher()
        ThirdPartyApiKeyFactory.create(
            client=oauth2_client, api_key=ph.hash(raw_api_key)
        )
        self.api_key_header = "mobilic_live_" + raw_api_key

        make_protected_request(
            query=ApiRequests.software_registration,
            variables=dict(
                client_id=self.client_id,
                usual_name="Test",
                siren="123456789",
                nb_workers=10,
            ),
            headers={
                CLIENT_ID_HTTP_HEADER_NAME: self.client_id,
                API_KEY_HTTP_HEADER_NAME: self.api_key_header,
            },
        )

    def _ctx(self):
        return app.test_request_context(
            "/protected",
            headers={
                CLIENT_ID_HTTP_HEADER_NAME: str(self.client_id),
                API_KEY_HTTP_HEADER_NAME: self.api_key_header,
            },
        )

    def _suspend(self):
        # db.engine.execute uses autocommit, guaranteeing immediate DB visibility
        db.engine.execute(
            f"UPDATE oauth2_client SET suspended_at = NOW() WHERE id = {self.client_id}"
        )

    def _unsuspend(self):
        db.engine.execute(
            f"UPDATE oauth2_client SET suspended_at = NULL WHERE id = {self.client_id}"
        )

    def test_active_client_can_make_api_requests(self):
        with self._ctx():
            self.assertTrue(check_api_key())

    def test_suspended_client_api_key_request_is_blocked(self):
        self._suspend()
        with self._ctx():
            with self.assertRaises(ClientSuspendedError):
                check_api_key()

    def test_unsuspended_client_can_make_api_requests_again(self):
        self._suspend()
        with self._ctx():
            with self.assertRaises(ClientSuspendedError):
                check_api_key()
        self._unsuspend()
        with self._ctx():
            self.assertTrue(check_api_key())


class TestOAuthClientSuspensionViaOAuthToken(BaseTest):
    def setUp(self):
        super().setUp()

        oauth2_client = OAuth2Client.create_client(
            name="test_client_oauth", redirect_uris="http://localhost:3000"
        )
        self.oauth2_client = oauth2_client
        self.user = UserFactory.create()
        token_dict = get_or_create_token(oauth2_client, "", user=self.user)
        self.token_string = token_dict["access_token"]

    def _suspend(self):
        db.engine.execute(
            f"UPDATE oauth2_client SET suspended_at = NOW() WHERE id = {self.oauth2_client.id}"
        )

    def _unsuspend(self):
        db.engine.execute(
            f"UPDATE oauth2_client SET suspended_at = NULL WHERE id = {self.oauth2_client.id}"
        )

    def test_active_client_oauth_token_is_accepted(self):
        with app.test_request_context(
            "/graphql",
            headers={"Authorization": f"Bearer {self.token_string}"},
        ):
            verify_oauth_token_in_request()

    def test_suspended_client_oauth_token_is_blocked(self):
        self._suspend()
        with app.test_request_context(
            "/graphql",
            headers={"Authorization": f"Bearer {self.token_string}"},
        ):
            with self.assertRaises(ClientSuspendedError):
                verify_oauth_token_in_request()

    def test_unsuspended_client_oauth_token_is_accepted_again(self):
        self._suspend()
        with app.test_request_context(
            "/graphql",
            headers={"Authorization": f"Bearer {self.token_string}"},
        ):
            with self.assertRaises(ClientSuspendedError):
                verify_oauth_token_in_request()

        self._unsuspend()
        db.session.expire_all()
        with app.test_request_context(
            "/graphql",
            headers={"Authorization": f"Bearer {self.token_string}"},
        ):
            verify_oauth_token_in_request()


class TestSuspendOAuthClientCommands(BaseTest):
    def setUp(self):
        super().setUp()
        self.client_a = OAuth2Client.create_client(
            name="client_a", redirect_uris="http://localhost:3000"
        )
        self.client_b = OAuth2Client.create_client(
            name="client_b", redirect_uris="http://localhost:3000"
        )

    def _refresh(self, client):
        return OAuth2Client.query.get(client.id)

    def test_suspend_oauth_client_with_single_id(self):
        result = app.test_cli_runner().invoke(
            args=["suspend_oauth_client", str(self.client_a.id)]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(self._refresh(self.client_a).is_suspended)

    def test_suspend_oauth_client_with_multiple_ids(self):
        result = app.test_cli_runner().invoke(
            args=[
                "suspend_oauth_client",
                str(self.client_a.id),
                str(self.client_b.id),
            ]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(self._refresh(self.client_a).is_suspended)
        self.assertTrue(self._refresh(self.client_b).is_suspended)

    def test_suspend_oauth_client_with_unknown_id_in_the_middle(self):
        unknown_id = 999999999
        result = app.test_cli_runner().invoke(
            args=[
                "suspend_oauth_client",
                str(self.client_a.id),
                str(unknown_id),
                str(self.client_b.id),
            ]
        )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(f"Unknown client ids: [{unknown_id}]", result.output)
        self.assertTrue(self._refresh(self.client_a).is_suspended)
        self.assertTrue(self._refresh(self.client_b).is_suspended)

    def test_unsuspend_oauth_client_with_single_id(self):
        app.test_cli_runner().invoke(
            args=["suspend_oauth_client", str(self.client_a.id)]
        )

        result = app.test_cli_runner().invoke(
            args=["unsuspend_oauth_client", str(self.client_a.id)]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(self._refresh(self.client_a).is_suspended)

    def test_unsuspend_oauth_client_with_multiple_ids(self):
        app.test_cli_runner().invoke(
            args=[
                "suspend_oauth_client",
                str(self.client_a.id),
                str(self.client_b.id),
            ]
        )

        result = app.test_cli_runner().invoke(
            args=[
                "unsuspend_oauth_client",
                str(self.client_a.id),
                str(self.client_b.id),
            ]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(self._refresh(self.client_a).is_suspended)
        self.assertFalse(self._refresh(self.client_b).is_suspended)

    def test_unsuspend_oauth_client_with_unknown_id_in_the_middle(self):
        app.test_cli_runner().invoke(
            args=[
                "suspend_oauth_client",
                str(self.client_a.id),
                str(self.client_b.id),
            ]
        )

        unknown_id = 999999999
        result = app.test_cli_runner().invoke(
            args=[
                "unsuspend_oauth_client",
                str(self.client_a.id),
                str(unknown_id),
                str(self.client_b.id),
            ]
        )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(f"Unknown client ids: [{unknown_id}]", result.output)
        self.assertFalse(self._refresh(self.client_a).is_suspended)
        self.assertFalse(self._refresh(self.client_b).is_suspended)
