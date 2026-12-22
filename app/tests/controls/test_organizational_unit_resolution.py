from datetime import datetime

from app import app, db
from app.domain.controller import (
    create_controller_user,
    update_controller_user,
)
from app.helpers.organizational_unit_matching import (
    find_matching_organizational_unit_contact,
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

    def test_substring_match_resolves_unambiguous_claim(self):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="RHONE/DDETS"
        )

        match = find_matching_organizational_unit_contact(
            "DDETS DU RHONE/DDETS/POLE TRAVAIL"
        )

        self.assertEqual(match.id, contact.id)

    def test_maximal_match_wins_over_nested_substring(self):
        # Reproduces an ambiguity risk: "RHONE/DDETS" is
        # a substring of "BOUCHES-DU-RHONE/DDETS" without being a genuine
        # ambiguity, since the longer match should take priority.
        short_match = OrganizationalUnitContactFactory.create(
            organizational_unit="RHONE/DDETS"
        )
        long_match = OrganizationalUnitContactFactory.create(
            organizational_unit="BOUCHES-DU-RHONE/DDETS"
        )

        match = find_matching_organizational_unit_contact(
            "BOUCHES-DU-RHONE/DDETS"
        )

        self.assertEqual(match.id, long_match.id)
        self.assertNotEqual(match.id, short_match.id)

    def test_truly_ambiguous_match_returns_none(self):
        # Neither candidate is a substring of the other: this is a real
        # ambiguity and should be left to manual resolution.
        OrganizationalUnitContactFactory.create(organizational_unit="AAA")
        OrganizationalUnitContactFactory.create(organizational_unit="CCC")

        match = find_matching_organizational_unit_contact("AAA-BBB-CCC")

        self.assertIsNone(match)

    def test_known_alias_is_used_to_match_renamed_unit(self):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="DRIEAT IF"
        )

        # "DRIEA" is the old acronym (see ORGANIZATIONAL_UNIT_LABEL_ALIASES)
        # that AgentConnect may still send for what is now "DRIEAT".
        match = find_matching_organizational_unit_contact("DRIEA IF")

        self.assertEqual(match.id, contact.id)


class TestControllerLoginOrganizationalUnitMatching(BaseTest):
    def _ac_info(self, organizational_unit, sub="AC-LOGIN-SUB"):
        return dict(
            sub=sub,
            given_name="Kont",
            usual_name="Roller",
            email=f"{sub.lower()}@test.test",
            organizational_unit=organizational_unit,
            idp_id="allowed-idp",
        )

    def test_create_controller_user_auto_matches_unambiguous_contact(self):
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="LOGIN-UNIT"
        )

        with app.app_context():
            controller = create_controller_user(self._ac_info("LOGIN-UNIT"))

        self.assertEqual(controller.organizational_unit_contact_id, contact.id)

    def test_create_controller_user_leaves_contact_unset_when_no_match(self):
        with app.app_context():
            controller = create_controller_user(
                self._ac_info("UNMATCHED-LOGIN-UNIT")
            )

        self.assertIsNone(controller.organizational_unit_contact_id)

    def test_update_controller_user_fills_in_contact_when_previously_unset(
        self,
    ):
        controller = ControllerUserFactory.create(
            organizational_unit="OLD-UNIT",
            organizational_unit_contact_id=None,
        )
        contact = OrganizationalUnitContactFactory.create(
            organizational_unit="NEW-MATCHING-UNIT"
        )

        with app.app_context():
            update_controller_user(
                controller, dict(organizational_unit="NEW-MATCHING-UNIT")
            )
            db.session.flush()

        self.assertEqual(controller.organizational_unit, "NEW-MATCHING-UNIT")
        self.assertEqual(controller.organizational_unit_contact_id, contact.id)

    def test_update_controller_user_does_not_override_manual_selection(self):
        manually_selected_contact = OrganizationalUnitContactFactory.create(
            organizational_unit="MANUALLY-SELECTED-UNIT"
        )
        OrganizationalUnitContactFactory.create(
            organizational_unit="AUTO-MATCH-UNIT"
        )
        controller = ControllerUserFactory.create(
            organizational_unit="OLD-UNIT",
            organizational_unit_contact_id=manually_selected_contact.id,
        )

        with app.app_context():
            update_controller_user(
                controller, dict(organizational_unit="AUTO-MATCH-UNIT")
            )
            db.session.flush()

        self.assertEqual(controller.organizational_unit, "AUTO-MATCH-UNIT")
        self.assertEqual(
            controller.organizational_unit_contact_id,
            manually_selected_contact.id,
        )


class TestOrganizationalUnitContactCandidatesQuery(BaseTest):
    def setUp(self):
        super().setUp()
        self.controller = ControllerUserFactory.create(
            organizational_unit="NEVER SEEN UNIT"
        )

    def test_already_claimed_contacts_are_still_returned(self):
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
        self.assertIn(claimed.id, returned_ids)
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

    def test_already_claimed_contact_can_also_be_claimed(self):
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
        )
        self.assertEqual(
            response["data"]["controllerSelectOrganizationalUnitContact"][
                "organizationalUnitContactId"
            ],
            other_controller.organizational_unit_contact_id,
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
