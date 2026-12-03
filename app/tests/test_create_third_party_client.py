import re

from argon2 import PasswordHasher

from app import app
from app.helpers.oauth.models import OAuth2Client, ThirdPartyApiKey
from app.tests import BaseTest


class TestCreateThirdPartyClient(BaseTest):
    def _parse_output(self, output, label):
        match = re.search(rf"^{label}\s*:\s*(\S+)$", output, re.MULTILINE)
        self.assertIsNotNone(match, f"'{label}' not found in output")
        return match.group(1)

    def test_create_third_party_client(self):
        result = app.test_cli_runner().invoke(
            args=["create_third_party_client", "acme"]
        )
        self.assertEqual(result.exit_code, 0, result.output)

        client = OAuth2Client.query.filter_by(name="acme").one()

        self.assertEqual(
            int(self._parse_output(result.output, "Client ID")), client.id
        )
        self.assertEqual(
            self._parse_output(result.output, "Client secret"), client.secret
        )

        prefixed_key = self._parse_output(result.output, "API key")
        prefix = app.config["API_KEY_PREFIX"]
        self.assertTrue(prefixed_key.startswith(prefix))
        raw_key = prefixed_key[len(prefix) :]

        api_keys = ThirdPartyApiKey.query.filter_by(client_id=client.id).all()
        self.assertEqual(len(api_keys), 1)
        self.assertNotEqual(api_keys[0].api_key, raw_key)
        self.assertTrue(PasswordHasher().verify(api_keys[0].api_key, raw_key))
