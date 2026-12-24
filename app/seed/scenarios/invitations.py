from uuid import uuid4

from app.models.employment import EmploymentRequestValidationStatus
from app.seed import (
    CompanyFactory,
    UserFactory,
    EmploymentFactory,
)
from app.seed.helpers import DEFAULT_PASSWORD

ADMIN_EMAIL = "invitations.admin@test.com"
EMPLOYEE_EMAIL = "invitations.employee@test.com"
PENDING_EMPLOYEE_EMAIL = "invitations.pending@test.com"


def run_scenario_invitations():
    company = CompanyFactory.create(
        usual_name="Invitations Corp", siren="1122335", number_workers=1
    )

    admin = UserFactory.create(
        email=ADMIN_EMAIL,
        password=DEFAULT_PASSWORD,
        first_name="Invitations",
        last_name="Admin",
    )
    EmploymentFactory.create(
        company=company, submitter=admin, user=admin, has_admin_rights=True
    )

    UserFactory.create(
        email=EMPLOYEE_EMAIL,
        password=DEFAULT_PASSWORD,
    )

    EmploymentFactory.create(
        company=company,
        submitter=admin,
        user=None,
        email=PENDING_EMPLOYEE_EMAIL,
        invite_token=uuid4().hex,
        validation_status=EmploymentRequestValidationStatus.PENDING,
        validation_time=None,
    )
