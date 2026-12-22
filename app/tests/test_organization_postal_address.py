from unittest.mock import patch

from app.helpers.siren import UnavailableSirenAPIError
from app.jobs.organization_postal_address import (
    job_check_organisation_postal_address,
)
from app.models import OrganizationalUnitContact
from app.seed import OrganizationalUnitContactFactory
from app.tests import BaseTest


def _siren_info_with_address(adresse, adresse2, code_postal):
    return {
        "etablissements": [
            {
                "etablissementSiege": True,
                "adresse": adresse,
                "adresse2": adresse2,
                "codePostal": code_postal,
            }
        ]
    }


class TestOrganizationPostalAddressJob(BaseTest):
    @patch(
        "app.jobs.organization_postal_address.siren_api_client.get_siren_info"
    )
    def test_updates_address_when_siren_differs(self, get_siren_info):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-UNIT",
            address="Old address",
            siren="123456789",
        )
        get_siren_info.return_value = _siren_info_with_address(
            "1 rue de la Paix", None, "75001 Paris"
        )

        job_check_organisation_postal_address()

        self.assertEqual(
            OrganizationalUnitContact.query.get(contact.id).address,
            "1 rue de la Paix, 75001 Paris",
        )

    @patch(
        "app.jobs.organization_postal_address.siren_api_client.get_siren_info"
    )
    def test_does_not_touch_address_when_already_up_to_date(
        self, get_siren_info
    ):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-UNIT",
            address="1 rue de la Paix, 75001 Paris",
            siren="123456789",
        )
        get_siren_info.return_value = _siren_info_with_address(
            "1 rue de la Paix", None, "75001 Paris"
        )

        job_check_organisation_postal_address()

        self.assertEqual(
            OrganizationalUnitContact.query.get(contact.id).address,
            "1 rue de la Paix, 75001 Paris",
        )

    @patch(
        "app.jobs.organization_postal_address.siren_api_client.get_siren_info"
    )
    def test_skips_contacts_without_siren(self, get_siren_info):
        OrganizationalUnitContactFactory.create(
            organizational_unit="NO-SIREN-UNIT",
            address="Old address",
            siren=None,
        )

        job_check_organisation_postal_address()

        get_siren_info.assert_not_called()

    @patch(
        "app.jobs.organization_postal_address.siren_api_client.get_siren_info"
    )
    def test_keeps_previous_address_when_siren_api_unavailable(
        self, get_siren_info
    ):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-UNIT",
            address="Old address",
            siren="123456789",
        )
        get_siren_info.side_effect = UnavailableSirenAPIError("rate limited")

        job_check_organisation_postal_address()

        self.assertEqual(
            OrganizationalUnitContact.query.get(contact.id).address,
            "Old address",
        )

    @patch(
        "app.jobs.organization_postal_address.siren_api_client.get_siren_info"
    )
    def test_requests_retry_on_rate_limit(self, get_siren_info):
        OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-UNIT",
            address="Old address",
            siren="123456789",
        )
        get_siren_info.return_value = _siren_info_with_address(
            "1 rue de la Paix", None, "75001 Paris"
        )

        job_check_organisation_postal_address()

        get_siren_info.assert_called_once_with(
            "123456789",
            get_complement_address=True,
            retry_on_rate_limit=True,
        )
