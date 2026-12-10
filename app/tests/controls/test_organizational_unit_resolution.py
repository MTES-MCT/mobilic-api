from datetime import datetime

from app import db
from app.helpers.organizational_unit_matching import (
    find_matching_organizational_unit_contact,
    get_unclaimed_organizational_unit_contacts,
    rank_organizational_unit_contact_candidates,
)
from app.seed import ControllerUserFactory, OrganizationalUnitContactFactory
from app.tests import BaseTest
from app.tests.helpers import ApiRequests, make_authenticated_request


class TestOrganizationalUnitMatchingHelpers(BaseTest):
    def test_colleague_with_same_raw_claim_is_reused(self):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-BASE-UNIT"
        )
        resolved_colleague = ControllerUserFactory.create(
            organizational_unit="TEST-BASE-UNIT/POLE X",
            organizational_unit_contact_id=contact.id,
        )
        new_colleague_claim = resolved_colleague.organizational_unit

        # A brand-new, totally unrelated contact would otherwise be the only
        # fuzzy match if the colleague shortcut did not take priority.
        OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-BASE-UNIT/POLE X"
        )

        match = find_matching_organizational_unit_contact(new_colleague_claim)
        self.assertEqual(match.id, contact.id)

    def test_get_unclaimed_organizational_unit_contacts_excludes_claimed(
        self,
    ):
        claimed = OrganizationalUnitContactFactory.create(
            organizational_unit="CLAIMED UNIT"
        )
        unclaimed = OrganizationalUnitContactFactory.create(
            organizational_unit="UNCLAIMED UNIT"
        )
        ControllerUserFactory.create(
            organizational_unit="CLAIMED UNIT",
            organizational_unit_contact_id=claimed.id,
        )

        remaining_ids = {
            contact.id
            for contact in get_unclaimed_organizational_unit_contacts()
        }
        self.assertNotIn(claimed.id, remaining_ids)
        self.assertIn(unclaimed.id, remaining_ids)

    def test_rank_organizational_unit_contact_candidates_orders_by_score(
        self,
    ):
        close_match = OrganizationalUnitContactFactory.create(
            organizational_unit="TEST-BASE-UNIT"
        )
        far_match = OrganizationalUnitContactFactory.create(
            organizational_unit="ZZZZZZZZZZ"
        )
        ranked = rank_organizational_unit_contact_candidates(
            "TEST-BASE-UNIT/POLE T", [close_match, far_match]
        )
        self.assertEqual(ranked[0][0].id, close_match.id)
        self.assertEqual(ranked[1][0].id, far_match.id)


class TestOrganizationalUnitContactCandidatesQuery(BaseTest):
    def setUp(self):
        super().setUp()
        self.controller = ControllerUserFactory.create(
            organizational_unit="NEVER SEEN UNIT"
        )

    def test_only_unclaimed_contacts_are_returned(self):
        claimed = OrganizationalUnitContactFactory.create(
            organizational_unit="CLAIMED UNIT"
        )
        unclaimed = OrganizationalUnitContactFactory.create(
            organizational_unit="UNCLAIMED UNIT"
        )
        ControllerUserFactory.create(
            organizational_unit="CLAIMED UNIT",
            organizational_unit_contact_id=claimed.id,
        )

        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.controller.id,
            query=ApiRequests.organizational_unit_contact_candidates,
            variables=dict(),
            request_by_controller_user=True,
            unexposed_query=True,
        )
        returned_ids = {
            candidate["id"]
            for candidate in response["data"][
                "organizationalUnitContactCandidates"
            ]
        }
        self.assertNotIn(claimed.id, returned_ids)
        self.assertIn(unclaimed.id, returned_ids)


class TestControllerSelectOrganizationalUnitContact(BaseTest):
    def setUp(self):
        super().setUp()
        self.controller = ControllerUserFactory.create(
            organizational_unit="NEVER SEEN UNIT"
        )
        self.contact = OrganizationalUnitContactFactory.create(
            organizational_unit="SOME UNIT"
        )

    def test_happy_path_assigns_contact(self):
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.controller.id,
            query=ApiRequests.controller_select_organizational_unit_contact,
            variables=dict(organizational_unit_contact_id=self.contact.id),
            request_by_controller_user=True,
            unexposed_query=True,
        )
        self.assertEqual(
            response["data"]["controllerSelectOrganizationalUnitContact"][
                "organizationalUnitContactId"
            ],
            self.contact.id,
        )

    def test_already_claimed_contact_is_rejected(self):
        other_controller = ControllerUserFactory.create(
            organizational_unit="OTHER UNIT",
            organizational_unit_contact_id=self.contact.id,
        )
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.controller.id,
            query=ApiRequests.controller_select_organizational_unit_contact,
            variables=dict(organizational_unit_contact_id=self.contact.id),
            request_by_controller_user=True,
            unexposed_query=True,
            request_should_fail_with={"status": 200},
        )
        self.assertEqual(
            response["errors"][0]["extensions"]["code"],
            "ORGANIZATIONAL_UNIT_CONTACT_ALREADY_CLAIMED",
        )

    def test_same_unit_colleague_can_also_claim_contact(self):
        colleague = ControllerUserFactory.create(
            organizational_unit=self.controller.organizational_unit,
            organizational_unit_contact_id=self.contact.id,
        )
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.controller.id,
            query=ApiRequests.controller_select_organizational_unit_contact,
            variables=dict(organizational_unit_contact_id=self.contact.id),
            request_by_controller_user=True,
            unexposed_query=True,
        )
        self.assertEqual(
            response["data"]["controllerSelectOrganizationalUnitContact"][
                "organizationalUnitContactId"
            ],
            colleague.organizational_unit_contact_id,
        )

    def test_unknown_contact_id_is_rejected(self):
        response = make_authenticated_request(
            time=datetime.now(),
            submitter_id=self.controller.id,
            query=ApiRequests.controller_select_organizational_unit_contact,
            variables=dict(organizational_unit_contact_id=999999999),
            request_by_controller_user=True,
            unexposed_query=True,
            request_should_fail_with={"status": 200},
        )
        self.assertEqual(
            response["errors"][0]["extensions"]["code"], "INVALID_INPUTS"
        )
