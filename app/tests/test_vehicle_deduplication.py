from datetime import datetime

from app import db
from app.commands import _clean_vehicle
from app.domain.vehicle import (
    canonicalize_registration_number,
    find_or_create_vehicle,
    find_vehicle,
    format_registration_number,
)
from app.helpers.errors import InvalidParamsError
from app.models import Vehicle, Mission
from app.models.vehicle import VehicleOutput
from app.seed import CompanyFactory, UserFactory
from app.seed.factories import VehicleFactory, MissionFactory
from app.tests import BaseTest


class TestVehicleDeduplication(BaseTest):
    def vehicle_should_exist(self, vehicle_id):
        self.assertIsNotNone(Vehicle.query.get(vehicle_id))

    def vehicle_should_not_exist(self, vehicle_id):
        self.assertIsNone(Vehicle.query.get(vehicle_id))

    def setUp(self):
        super().setUp()
        self.company_1 = CompanyFactory.create()
        self.company_2 = CompanyFactory.create()
        self.user = UserFactory.create()

    def test_not_terminated_no_info(self):
        vehicle_1_1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="abc123",
        ).id
        vehicle_1_dup1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-B-C 123",
        ).id
        vehicle_1_dup2_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-b-C123",
        ).id
        vehicle_1_2_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-B-D 123",
        ).id

        _clean_vehicle()
        db.session.expire_all()
        self.vehicle_should_not_exist(vehicle_1_1_id)
        self.vehicle_should_not_exist(vehicle_1_dup1_id)
        self.vehicle_should_exist(vehicle_1_dup2_id)
        self.vehicle_should_exist(vehicle_1_2_id)

    def test_keep_other_company(self):
        vehicle_1_1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="abc123",
        ).id
        vehicle_2_1_id = VehicleFactory.create(
            company_id=self.company_2.id,
            registration_number="abc123",
        ).id

        _clean_vehicle()
        self.vehicle_should_exist(vehicle_1_1_id)
        self.vehicle_should_exist(vehicle_2_1_id)

    def test_terminated_no_info(self):
        vehicle_1_1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="abc123",
        ).id
        vehicle_1_dup1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-B-C 123",
        ).id
        vehicle_1_dup2_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-b-C123",
            terminated_at=datetime.now(),
        ).id
        _clean_vehicle()
        db.session.expire_all()
        self.vehicle_should_not_exist(vehicle_1_1_id)
        self.vehicle_should_exist(vehicle_1_dup1_id)
        self.vehicle_should_not_exist(vehicle_1_dup2_id)

    def test_with_alias(self):
        vehicle_1_1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="abc123",
        ).id
        vehicle_1_dup1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-B-C 123",
            alias="ALIAS",
        ).id
        vehicle_1_dup2_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-b-C123",
        ).id
        _clean_vehicle()
        db.session.expire_all()
        self.vehicle_should_not_exist(vehicle_1_1_id)
        self.vehicle_should_exist(vehicle_1_dup1_id)
        self.vehicle_should_not_exist(vehicle_1_dup2_id)

    def test_with_kilometer(self):
        vehicle_1_1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="abc123",
        ).id
        vehicle_1_dup1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-B-C 123",
            last_kilometer_reading=1234,
        ).id
        vehicle_1_dup2_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-b-C123",
        ).id
        _clean_vehicle()
        db.session.expire_all()
        self.vehicle_should_not_exist(vehicle_1_1_id)
        self.vehicle_should_exist(vehicle_1_dup1_id)
        self.vehicle_should_not_exist(vehicle_1_dup2_id)

    def test_mix_terminated_kilometer_kilometer(self):
        vehicle_1_1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="abc123",
        ).id
        vehicle_1_dup1_id = VehicleFactory.create(
            company_id=self.company_1.id,
            registration_number="A-B-C 123",
            last_kilometer_reading=1234,
        ).id
        mission = MissionFactory.create(
            company_id=self.company_1.id,
            vehicle_id=vehicle_1_1_id,
            submitter_id=self.user.id,
            reception_time=datetime.now(),
        )
        _clean_vehicle()
        db.session.expire_all()
        mission = Mission.query.get(mission.id)
        self.assertEqual(vehicle_1_dup1_id, mission.vehicle_id)

        self.vehicle_should_not_exist(vehicle_1_1_id)
        self.vehicle_should_exist(vehicle_1_dup1_id)


class TestVehicleRegistrationNumber(BaseTest):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory.create()

    def test_canonicalize_strips_separators_and_uppercases(self):
        self.assertEqual(
            canonicalize_registration_number("ab-123-cd"), "AB123CD"
        )
        self.assertEqual(
            canonicalize_registration_number("6184 0001"), "61840001"
        )

    def test_create_stores_canonical_form(self):
        vehicle = find_or_create_vehicle(
            company_id=self.company.id,
            vehicle_registration_number="ab-123-cd",
        )
        db.session.flush()
        self.assertEqual(vehicle.registration_number, "AB123CD")

    def test_military_plate_is_stored_without_space(self):
        vehicle = find_or_create_vehicle(
            company_id=self.company.id,
            vehicle_registration_number="6184 0001",
        )
        db.session.flush()
        self.assertEqual(vehicle.registration_number, "61840001")

    def test_matches_legacy_vehicle_stored_with_separators(self):
        legacy = VehicleFactory.create(
            company_id=self.company.id,
            registration_number="AB-123-CD",
        )
        found = find_vehicle("ab 123 cd", self.company.id)
        self.assertEqual([v.id for v in found], [legacy.id])

    def test_same_plate_different_format_is_not_duplicated(self):
        first = find_or_create_vehicle(
            company_id=self.company.id,
            vehicle_registration_number="AB-123-CD",
        )
        db.session.flush()
        second = find_or_create_vehicle(
            company_id=self.company.id,
            vehicle_registration_number="ab 123 cd",
        )
        db.session.flush()
        self.assertEqual(first.id, second.id)
        self.assertEqual(second.registration_number, "AB123CD")
        self.assertEqual(
            Vehicle.query.filter(
                Vehicle.company_id == self.company.id
            ).count(),
            1,
        )

    def test_registration_number_with_only_separators_is_rejected(self):
        for value in ["", "   ", "---", " - - "]:
            with self.assertRaises(InvalidParamsError):
                find_or_create_vehicle(
                    company_id=self.company.id,
                    vehicle_registration_number=value,
                )
        self.assertEqual(
            Vehicle.query.filter(
                Vehicle.company_id == self.company.id
            ).count(),
            0,
        )

    def test_like_wildcards_do_not_match_other_vehicles(self):
        find_or_create_vehicle(
            company_id=self.company.id,
            vehicle_registration_number="AB-123-CD",
        )
        db.session.flush()
        self.assertEqual(
            find_vehicle("A%23CD", self.company.id),
            [],
        )
        self.assertEqual(
            find_vehicle("A_123CD", self.company.id),
            [],
        )
        self.assertEqual(
            len(find_vehicle("ab 123 cd", self.company.id)),
            1,
        )

    def test_format_siv_adds_dashes(self):
        self.assertEqual(format_registration_number("ab123cd"), "AB-123-CD")
        self.assertEqual(format_registration_number("AB-123-CD"), "AB-123-CD")

    def test_format_military_groups_with_space(self):
        self.assertEqual(format_registration_number("61840001"), "6184 0001")
        self.assertEqual(format_registration_number("618400"), "618 400")

    def test_format_empty_returns_original(self):
        self.assertEqual(format_registration_number(None), "")
        self.assertEqual(format_registration_number(""), "")
        self.assertEqual(format_registration_number("---"), "---")

    def test_format_foreign_or_fni_stays_canonical(self):
        self.assertEqual(format_registration_number("1234ab56"), "1234AB56")
        self.assertEqual(format_registration_number("b-1234-xy"), "B1234XY")

    def test_format_is_idempotent(self):
        for value in ["ab123cd", "61840001", "1234ab56", ""]:
            once = format_registration_number(value)
            self.assertEqual(format_registration_number(once), once)

    def test_output_formats_registration_number_through_schema(self):
        import graphene

        vehicle = VehicleFactory.create(
            company_id=self.company.id,
            registration_number="AB123CD",
        )

        class Query(graphene.ObjectType):
            vehicle = graphene.Field(VehicleOutput)

            def resolve_vehicle(root, info):
                return vehicle

        result = graphene.Schema(query=Query).execute(
            "{ vehicle { registrationNumber } }"
        )
        self.assertIsNone(result.errors)
        self.assertEqual(
            result.data["vehicle"]["registrationNumber"], "AB-123-CD"
        )
