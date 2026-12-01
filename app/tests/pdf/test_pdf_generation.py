"""Generate each PDF document of the application from fixed data.

These tests check that the generation works and that the documents contain
the expected values. They do not check the layout: run them with
PDF_OUTPUT_DIR set to look at the generated documents.
"""

from datetime import date, datetime

from freezegun import freeze_time

from app.helpers.pdf.control_bulletin import generate_control_bulletin_pdf
from app.helpers.pdf.mission_details import generate_mission_details_pdf
from app.helpers.pdf.work_days import generate_work_days_pdf_for
from app.models import Business, Mission
from app.models.activity import ActivityType
from app.models.business import BusinessType
from app.models.controller_control import ControlType, CUSTOM_CHECK_TYPE
from app.seed import CompanyFactory, ControllerUserFactory, UserFactory
from app.seed.factories import ControllerControlFactory
from app.tests import BaseTest
from app.tests.helpers import (
    WorkPeriod,
    _log_activities_in_mission,
    init_businesses_data,
    init_regulation_checks_data,
)
from app.tests.pdf import PdfTestMixin

GENERATION_TIME = "2026-03-10 14:00:00"
COMPANY_NAME = "Transports Martin"


class TestControlBulletinPdf(PdfTestMixin, BaseTest):
    def setUp(self):
        super().setUp()
        init_regulation_checks_data()
        init_businesses_data()
        self.controller = ControllerUserFactory.create(
            first_name="Claire",
            last_name="Durand",
            organizational_unit="DREAL Pays de la Loire",
            greco_id="GRECO-4321",
        )
        self.controlled_user = UserFactory.create(
            first_name="Paul", last_name="Lefebvre"
        )
        shipping = Business.query.filter(
            Business.business_type == BusinessType.SHIPPING
        ).one()
        self.control = ControllerControlFactory.create(
            user_id=self.controlled_user.id,
            controller_id=self.controller.id,
            control_type=ControlType.lic_papier,
            qr_code_generation_time=datetime(2026, 3, 10, 9, 30),
            creation_time=datetime(2026, 3, 10, 9, 30),
            control_time=datetime(2026, 3, 10, 9, 30),
            control_bulletin_update_time=datetime(2026, 3, 10, 10, 15),
            company_name=COMPANY_NAME,
            user_first_name="Paul",
            user_last_name="Lefebvre",
            vehicle_registration_number="AB-123-CD",
            control_bulletin={
                "business_id": shipping.id,
                "location_lieu": "Aire de la Courtine",
                "location_commune": "Nantes (44000)",
                "user_birth_date": "1985-06-21",
                "user_nationality": "Française",
                "siren": "123456789",
                "company_address": "12 rue des Lilas, 44000 Nantes",
                "transport_type": "National",
                "articles_nature": "Palettes de matériaux",
                "license_number": "LIC-2026-0042",
                "license_copy_number": "C-7",
                "vehicle_registration_country": "France",
                "is_vehicle_immobilized": False,
                "mission_address_begin": "Nantes",
                "mission_address_end": "Rennes",
                "observation": "Conducteur coopératif",
                "real_vehicle_weight": 12.5,
            },
            observed_infractions=[
                {
                    "is_reported": True,
                    "check_type": "maximumWorkDayTime",
                    "sanction": "NATINF 11292",
                    "date": "2026-03-05",
                },
                {
                    "is_reported": True,
                    "check_type": "maximumWorkDayTime",
                    "sanction": "NATINF 11292",
                    "date": "2026-03-06",
                },
                {
                    "is_reported": True,
                    "check_type": CUSTOM_CHECK_TYPE,
                    "sanction": "NATINF 99999",
                    "custom_label": "Défaut de carte conducteur",
                    "custom_articles": "ART. TEST 1",
                    "date": "2026-03-04",
                },
                {
                    "is_reported": False,
                    "check_type": "minimumDailyRest",
                    "sanction": "NATINF 20525",
                    "date": "2026-03-03",
                },
            ],
        )

    @freeze_time(GENERATION_TIME)
    def test_control_bulletin(self):
        pdf = generate_control_bulletin_pdf(self.control)

        pages, text = self.read_pdf(pdf, "bulletin_de_controle")

        self.assertGreaterEqual(len(pages), 2)
        self.assert_contains_all(
            text,
            [
                # Part one: the control and the controlled people
                f"N° de bulletin de contrôle : {self.control.id}-2026-GRECO-4321",
                "Date de contrôle : 10/03/2026",
                "Horaire de contrôle : 10:30 - 11:15",
                "Lieu de contrôle : Aire de la Courtine, Nantes (44000)",
                "N° SIREN : 123456789",
                f"Entreprise de rattachement : {COMPANY_NAME}",
                "Adresse de l'entreprise : 12 rue des Lilas, 44000 Nantes",
                "Type d’activité : TRM",
                "N° de la licence : LIC-2026-0042",
                "Provenance : Nantes Destination : Rennes",
                "Marchandise : Palettes de matériaux",
                "Nom : Lefebvre Prénom : Paul",
                "Date de naissance : 21/06/1985",
                "N° d’immatriculation : AB-123-CD",
                "Poids du véhicule : 12,5 tonnes",
                "IMMOBILISATION DU VÉHICULE NON",
                "OBSERVATIONS Conducteur coopératif",
                "Agent de contrôle : GRECO-4321",
                # Part two (annexe): reported infractions only
                "11292 Contravention de 4ème classe 2 05/03/26, 06/03/26",
                "EMPLOI DE SALARIE AU DELA DE LA DUREE QUOTIDIENNE MAXIMALE",
                "99999 Infraction personnalisée 1 04/03/26 "
                "Défaut de carte conducteur ART. TEST 1",
            ],
        )
        self.assertNotIn("20525", text)
        # The templates load the Marianne font from the fonts/ folder
        self.assertTrue(
            {"Marianne-Regular", "Marianne-Bold"}.issubset(
                self.font_names(pages)
            ),
            f"Marianne font not used: {self.font_names(pages)}",
        )


class EmployeeActivityPdfTest(PdfTestMixin, BaseTest):
    """An employee who worked on Thursday 5 and Friday 6 March 2026."""

    def setUp(self):
        super().setUp()
        init_regulation_checks_data()
        init_businesses_data()
        self.company = CompanyFactory.create(
            usual_name=COMPANY_NAME, siren="123456789"
        )
        self.employee = UserFactory.create(
            first_name="Paul",
            last_name="Lefebvre",
            post__company=self.company,
        )
        # Times are UTC: the employee is in Europe/Paris (UTC+1 in March)
        self.first_mission_id = self._log_day(
            date(2026, 3, 5),
            [
                (6, 0, 9, 30, ActivityType.DRIVE),
                (9, 30, 11, 0, ActivityType.WORK),
                (12, 0, 15, 45, ActivityType.DRIVE),
            ],
        )
        self._log_day(
            date(2026, 3, 6),
            [
                (5, 30, 10, 0, ActivityType.DRIVE),
                (10, 30, 13, 0, ActivityType.SUPPORT),
            ],
        )

    def _log_day(self, day, periods):
        def at(hour, minute):
            return datetime(day.year, day.month, day.day, hour, minute)

        return _log_activities_in_mission(
            submitter=self.employee,
            company=self.company,
            user=self.employee,
            work_periods=[
                WorkPeriod(
                    start_time=at(start_h, start_m),
                    end_time=at(end_h, end_m),
                    activity_type=activity_type,
                )
                for start_h, start_m, end_h, end_m, activity_type in periods
            ],
            submission_time=at(18, 0),
        )


class TestMissionDetailsPdf(EmployeeActivityPdfTest):
    @freeze_time(GENERATION_TIME)
    def test_mission_details(self):
        mission = Mission.query.get(self.first_mission_id)

        pdf = generate_mission_details_pdf(mission, self.employee)

        _, text = self.read_pdf(pdf, "details_mission")
        self.assert_contains_all(
            text,
            [
                "Mission du 05/03/2026",
                "Paul Lefebvre",
                f"Entreprise : {COMPANY_NAME}",
                # Activities, in the employee's timezone (Europe/Paris)
                "Conduite 07:00 10:30 3h30",
                "Autre tâche 10:30 12:00 1h30",
                "Pause 12:00 13:00 1h00",
                "Conduite 13:00 16:45 3h45",
                # Input history
                "a ajouté l'activité Conduite du 05/03 à 07:00 au 05/03 à 10:30",
            ],
        )


class TestWorkDaysPdf(EmployeeActivityPdfTest):
    @freeze_time(GENERATION_TIME)
    def test_work_days(self):
        pdf = generate_work_days_pdf_for(
            self.employee,
            date(2026, 3, 2),
            date(2026, 3, 8),
            include_support_activity=True,
        )

        _, text = self.read_pdf(pdf, "releve_jours_travailles")
        self.assert_contains_all(
            text,
            [
                "Extrait le 10/03/2026",
                "Nom Paul Lefebvre",
                "Période du 02/03/2026 au 08/03/2026",
                # Month and week summaries: days, drive, work, support, total
                "Mars 2026 2 0 11h45 1h30 2h30 15h45",
                "Du 02/03 au 08/03 2 0 11h45 1h30 2h30 15h45 0h00",
                # Daily details, in the employee's timezone (Europe/Paris):
                # start, end, span, drive, work, support, break, total
                "Jeudi 05/03 * 07:00 16:45 9h45 7h15 1h30 0h00 1h00 8h45",
                "Vendredi 06/03 * 06:30 14:00 7h30 4h30 0h00 2h30 0h30 7h00",
            ],
        )
