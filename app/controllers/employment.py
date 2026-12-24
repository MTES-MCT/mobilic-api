from datetime import datetime, date, timedelta
from uuid import uuid4

import graphene
from flask import after_this_request
from sqlalchemy import func, or_
from sqlalchemy.orm import selectinload

from app import app, db, mailer
from app.controllers.user import TIMEZONE_DESC
from app.controllers.utils import atomic_transaction, Void
from app.data_access.company import CompanyOutput
from app.data_access.employment import EmploymentOutput
from app.domain.dashboard_summary import invalidate_pending_validations_cache
from app.domain.employment import (
    create_employment_by_third_party_if_needed,
    get_already_invited_emails,
)
from app.domain.permissions import (
    company_admin,
    only_self_employment,
    companies_admin,
)
from app.domain.team import remove_admin_from_teams
from app.domain.third_party_employment import (
    create_third_party_employment_link_if_needed,
    get_pending_third_party_employment_link,
)
from app.domain.user import create_user_by_third_party_if_needed
from app.jobs.emails.detachment_request import (
    release_detachment_cooldown,
    send_detachment_email,
)
from app.jobs.emails.third_party_sync import send_third_party_sync_emails
from app.helpers.api_key_authentication import (
    check_protected_client_id_company_id,
    request_client_id,
)
from app.helpers.authentication import (
    current_user,
    set_auth_cookies,
    create_access_tokens_for,
    AuthenticatedMutation,
    require_auth_with_write_access,
)
from app.helpers.authorization import (
    with_authorization_policy,
    active,
    AuthorizationError,
    with_protected_authorization_policy,
)
from app.helpers.errors import (
    InvalidParamsError,
    InvalidTokenError,
    InvalidResourceError,
    TokenExpiredError,
    UserSelfChangeRoleError,
    UserSelfTerminateEmploymentError,
    ActivityExistAfterEmploymentEndDate,
    EmploymentAlreadyTerminated,
    OverlappingEmploymentsError,
    InternalError,
)
from app.helpers.graphene_types import Email
from app.helpers.mail import MailjetError
from app.helpers.oauth import OAuth2Client
from app.helpers.oauth.models import ThirdPartyClientEmployment
from app.models import Company, User, Team, Business
from app.models.business import BusinessType, TransportType
from app.models.employment import (
    Employment,
    EmploymentRequestValidationStatus,
    _bind_users_to_team,
    _bind_employment_to_team,
)
from app.models.queries import query_activities
from app.models.user import UserAccountStatus

MAX_SIZE_OF_INVITATION_BATCH = 100
MAILJET_BATCH_SEND_LIMIT = 50


class ThirdPartyEmployee(graphene.InputObjectType):
    email = graphene.Field(Email, required=True, description="Adresse email")
    first_name = graphene.String(required=True, description="Prénom")
    last_name = graphene.String(required=True, description="Nom")
    has_admin_rights = graphene.Argument(
        graphene.Boolean,
        required=False,
        description="Précise si le salarié à rattacher est gestionnaire de l'entreprise, et s'il pourra donc avoir les droits de consultation et d'administration associés. Par défaut, si l'argument n'est pas présent le salarié n'aura pas les droits.",
        default_value=False,
    )
    timezone_name = graphene.Argument(
        graphene.String,
        required=False,
        description=TIMEZONE_DESC,
        default_value="Europe/Paris",
    )


class SyncThirdPartyEmployees(graphene.Mutation):
    """
    Permet qu'un logiciel tiers puisse synchroniser sa base salarié avec les employment dans Mobilic.
    Les salariés vont recevoir plusieurs mails :
     - pour potentiellement la création de compte le cas échéant
     - pour la demande d'accès de leurs données par le logiciel tiers.
    """

    class Arguments:
        company_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant de l'entreprise de rattachement",
        )
        employees = graphene.List(
            ThirdPartyEmployee,
            required=True,
            description="Liste des employés à rattacher à l'entreprise",
        )

    Output = graphene.List(EmploymentOutput)

    @classmethod
    @with_protected_authorization_policy(
        authorization_rule=check_protected_client_id_company_id,
        get_target_from_args=lambda *args, **kwargs: kwargs["company_id"],
        error_message="You do not have access to the provided company id",
    )
    def mutate(cls, _, info, company_id, employees):
        email_entries = []
        with atomic_transaction(commit_at_end=True):
            client = OAuth2Client.query.get(request_client_id())
            client_id = client.id
            for employee in employees:
                (
                    user,
                    newly_created_user,
                ) = create_user_by_third_party_if_needed(
                    employee.email,
                    employee.first_name,
                    employee.last_name,
                    employee.timezone_name,
                )

                (
                    employment,
                    newly_created_employment,
                ) = create_employment_by_third_party_if_needed(
                    user.id,
                    company_id,
                    employee.email,
                    employee.has_admin_rights,
                )

                (
                    _,
                    newly_created_link,
                ) = create_third_party_employment_link_if_needed(
                    employment.id, client_id=client_id
                )

                if newly_created_user:
                    kind = "account_creation"
                elif newly_created_employment:
                    kind = "employment_creation"
                elif newly_created_link:
                    kind = "employment_access"
                else:
                    kind = None

                if kind:
                    email_entries.append(
                        {"employment_id": employment.id, "kind": kind}
                    )

        if email_entries and not app.config["DISABLE_EMAIL"]:
            send_third_party_sync_emails.delay(client_id, email_entries)

        info.context.force_show_email = True

        list_to_return = (
            Employment.query.filter(
                Employment.company_id == company_id, ~Employment.is_dismissed
            )
            .join(
                ThirdPartyClientEmployment,
                ThirdPartyClientEmployment.employment_id == Employment.id,
            )
            .all()
        )
        return list_to_return


def _has_activities_after(employment, end_date):
    return (
        query_activities(
            user_id=employment.user_id,
            start_time=end_date + timedelta(days=1),
            company_ids=[employment.company_id],
        ).count()
        > 0
    )


def _check_temporary_employment(
    company, end_date, has_admin_rights=False, start_date=None
):
    if not company.allow_temporary_employees:
        raise InvalidParamsError(
            "Temporary employees are not enabled for this company."
        )
    if not end_date:
        raise InvalidParamsError(
            "A temporary employment requires an end date."
        )
    if end_date < date.today():
        raise InvalidParamsError("End date must be today or later.")
    if start_date and end_date < start_date:
        raise InvalidParamsError(
            "End date must be on or after the start date."
        )
    if has_admin_rights:
        raise InvalidParamsError(
            "A temporary employee cannot have admin rights."
        )


def _check_employment_end_date(
    company, is_temporary, end_date, has_admin_rights=False
):
    if is_temporary:
        _check_temporary_employment(company, end_date, has_admin_rights)
    elif end_date:
        raise InvalidParamsError(
            "End date is only allowed for temporary employments."
        )


def _build_invite_entries(mails, user_ids, entries):
    defaults = {"has_admin_rights": False, "is_temporary": False}
    all_entries = [{"mail": mail.lower(), **defaults} for mail in mails or []]
    all_entries += [
        {"user_id": uid, **defaults} for uid in dict.fromkeys(user_ids or [])
    ]
    all_entries += [
        {
            "mail": entry.get("mail") and entry["mail"].lower(),
            "user_id": entry.get("user_id"),
            "has_admin_rights": entry.get("has_admin_rights", False),
            "is_temporary": entry.get("is_temporary", False),
            "end_date": entry.get("end_date"),
        }
        for entry in entries or []
    ]
    return all_entries


def _check_invite_entry(company, entry):
    if (entry.get("mail") is None) == (entry.get("user_id") is None):
        raise InvalidParamsError(
            "Exactly one of userId or mail should be provided."
        )
    _check_employment_end_date(
        company,
        entry.get("is_temporary"),
        entry.get("end_date"),
        entry.get("has_admin_rights"),
    )


def _find_invited_users(entries):
    user_ids = {e["user_id"] for e in entries if e.get("user_id")}
    if not user_ids:
        return {}
    return {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}


def _dedupe_invite_entries(entries):
    seen = {}
    for e in entries:
        key = e.get("mail") or f"uid:{e.get('user_id')}"
        prev = seen.get(key)
        if prev is None:
            seen[key] = e
        elif any(
            prev.get(option) != e.get(option)
            for option in ("has_admin_rights", "is_temporary", "end_date")
        ):
            raise InvalidParamsError(
                f"Duplicate entry for {key} with conflicting options."
            )
    return list(seen.values())


class CreateEmployment(AuthenticatedMutation):
    """
    Invitation de rattachement d'un travailleur mobile à une entreprise. L'invitation doit être approuvée par le salarié pour être effective.

    Retourne le rattachement.
    """

    class Arguments:
        company_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant de l'entreprise de rattachement",
        )
        user_id = graphene.Argument(
            graphene.Int,
            required=False,
            description="Identifiant du travailleur à rattacher. Optionnel, soit un identifiant soit un email doit être transmis.",
        )
        mail = graphene.Argument(
            Email,
            required=False,
            description="Email du travailleur pour invitation. Optionnel, soit un identifiant soit un email doit être transmis.",
        )
        start_date = graphene.Argument(
            graphene.Date,
            required=False,
            description="Date de début du rattachement. Si non précisée, la date du jour sera utilisée.",
        )
        end_date = graphene.Argument(
            graphene.Date,
            required=False,
            description="Date de fin du rattachement. Optionnelle.",
        )
        has_admin_rights = graphene.Argument(
            graphene.Boolean,
            required=False,
            description="Précise si le salarié rattaché est gestionnaire de l'entreprise, et s'il pourra donc avoir les droits de consultation et d'administration associés. Par défaut, si l'argument n'est pas présent le salarié n'aura pas les droits.",
        )
        team_id = graphene.Int(
            required=False,
            description="Identifiant de l'équipe à laquelle le salarié sera rattaché.",
        )
        is_temporary = graphene.Boolean(
            required=False,
            description="Indique si le rattachement est temporaire. Si vrai, une date de fin est obligatoire et les droits gestionnaire sont désactivés.",
        )

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: kwargs["company_id"],
    )
    def mutate(cls, _, info, **employment_input):
        with atomic_transaction(commit_at_end=True):
            reception_time = datetime.now()
            company = Company.query.get(employment_input["company_id"])
            user_id = employment_input.get("user_id")
            user_email = employment_input.get("mail")
            team_id = employment_input.get("team_id")
            if team_id:
                team = Team.query.get(team_id)
                if team.company_id != company.id:
                    team_id = None

            if (user_id is None) == (user_email is None):
                raise InvalidParamsError(
                    "Exactly one of userId or mail should be provided."
                )

            user = None
            invite_token = uuid4().hex
            if user_id:
                user = User.query.options(selectinload(User.employments)).get(
                    employment_input["user_id"]
                )
                if not user:
                    raise InvalidResourceError(
                        "Invalid user id", should_alert_team=False
                    )
            if user_email:
                user_email = user_email.lower()
                user = (
                    User.query.options(selectinload(User.employments))
                    .filter(func.lower(User.email) == user_email)
                    .one_or_none()
                )
            if user:
                user_id = user.id
                if team_id:
                    _bind_users_to_team(
                        user_ids=[user_id],
                        team_id=team_id,
                        company_id=company.id,
                    )

            if user_email:
                blocking_status = get_already_invited_emails(
                    company.id, [user_email]
                ).get(user_email)
                if (
                    blocking_status
                    == EmploymentRequestValidationStatus.APPROVED
                ):
                    raise OverlappingEmploymentsError(
                        "The employee is already attached to the company",
                        overlap_type="company",
                        should_alert_team=False,
                    )
                if blocking_status is not None:
                    raise OverlappingEmploymentsError(
                        "An invitation has already been sent to this email address",
                        overlap_type="pending_invite",
                        should_alert_team=False,
                    )

            start_date = employment_input.get("start_date", date.today())
            is_temporary = employment_input.get("is_temporary", False)

            end_date = employment_input.get("end_date")
            if is_temporary:
                _check_temporary_employment(
                    company,
                    end_date,
                    employment_input.get("has_admin_rights"),
                    start_date,
                )

            employment = Employment(
                reception_time=reception_time,
                submitter=current_user,
                validation_status=EmploymentRequestValidationStatus.PENDING,
                start_date=start_date,
                end_date=end_date,
                is_temporary=is_temporary,
                company=company,
                has_admin_rights=employment_input.get("has_admin_rights"),
                user=user,
                user_id=user_id,
                invite_token=invite_token,
                email=user_email,
                team_id=team_id,
                hide_email=user_email is None,
                business=company.business,
            )
            db.session.add(employment)

            try:
                mailer.send_employee_invite(employment)
            except MailjetError as e:
                if not user:
                    raise e
                app.logger.exception(e)

        return employment


def _send_batch_invites_and_cleanup(employments):
    unsent = []
    for cursor in range(0, len(employments), MAILJET_BATCH_SEND_LIMIT):
        batch = employments[cursor : cursor + MAILJET_BATCH_SEND_LIMIT]
        messages = mailer.batch_send_employee_invites(batch)
        for index, message in enumerate(messages):
            if isinstance(message.response, MailjetError):
                unsent.append(batch[index])
                db.session.delete(batch[index])
    return [e for e in employments if e not in unsent]


class EmploymentInviteInput(graphene.InputObjectType):
    mail = graphene.Argument(
        Email,
        required=False,
        description="Adresse e-mail du salarié à inviter. Incompatible avec userId.",
    )
    user_id = graphene.Int(
        required=False,
        description="Identifiant Mobilic du salarié à inviter. Incompatible avec mail.",
    )
    has_admin_rights = graphene.Boolean(
        required=False,
        default_value=False,
        description="Accorde les droits de gestion au salarié. Incompatible avec isTemporary.",
    )
    is_temporary = graphene.Boolean(
        required=False,
        default_value=False,
        description="Indique un rattachement temporaire. Requiert endDate.",
    )
    end_date = graphene.Date(
        required=False,
        description="Date de fin de rattachement. Obligatoire si isTemporary, interdite sinon.",
    )


class CreateWorkerEmploymentsFromEmails(AuthenticatedMutation):
    """
    Invitation d'un groupe de travailleurs mobile à une entreprise. Les invitations doivent être approuvées par les salariés pour être effectives.

    Accepte une liste d'emails et/ou une liste d'identifiants utilisateur, ou une liste structurée d'entrées (entries) avec options individuelles.

    Retourne la liste des rattachements.
    """

    class Arguments:
        company_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant de l'entreprise de rattachement",
        )
        mails = graphene.Argument(
            graphene.List(Email),
            required=False,
            description="Liste d'emails à rattacher.",
            default_value=[],
        )
        user_ids = graphene.Argument(
            graphene.List(graphene.Int),
            required=False,
            description="Liste d'identifiants utilisateur Mobilic à rattacher.",
            default_value=[],
        )
        entries = graphene.Argument(
            graphene.List(EmploymentInviteInput),
            required=False,
            description="Liste structurée d'invitations avec options par salarié.",
            default_value=[],
        )

    Output = graphene.List(EmploymentOutput)

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: kwargs["company_id"],
    )
    def mutate(
        cls, _, info, company_id, mails=None, user_ids=None, entries=None
    ):
        all_entries = _build_invite_entries(mails, user_ids, entries)

        if len(all_entries) == 0:
            raise InvalidParamsError(
                "At least one email or user id must be provided"
            )

        if len(all_entries) > MAX_SIZE_OF_INVITATION_BATCH:
            raise InvalidParamsError(
                f"Total invitations cannot exceed {MAX_SIZE_OF_INVITATION_BATCH}"
            )

        with atomic_transaction(commit_at_end=True):
            reception_time = datetime.now()
            company = Company.query.get(company_id)
            today = reception_time.date()

            deduped_entries = _dedupe_invite_entries(all_entries)

            users_by_id = _find_invited_users(deduped_entries)
            id_emails = {
                u.email.lower() for u in users_by_id.values() if u.email
            }
            invited_emails = get_already_invited_emails(
                company.id, [e["mail"] for e in deduped_entries if e.get("mail")]
            )
            skipped_emails = id_emails | invited_emails.keys()
            deduped_entries = [
                e
                for e in deduped_entries
                if not (e.get("mail") and e["mail"] in skipped_emails)
            ]

            for e in deduped_entries:
                _check_invite_entry(company, e)

            employments = []
            for e in deduped_entries:
                mail = e.get("mail")
                user = users_by_id.get(e.get("user_id"))
                if e.get("user_id") and not user:
                    continue

                emp = Employment(
                    reception_time=reception_time,
                    submitter=current_user,
                    validation_status=EmploymentRequestValidationStatus.PENDING,
                    start_date=today,
                    end_date=e.get("end_date"),
                    is_temporary=e.get("is_temporary", False),
                    company=company,
                    has_admin_rights=e.get("has_admin_rights", False),
                    user=user,
                    user_id=user.id if user else None,
                    invite_token=uuid4().hex,
                    email=mail if not user else None,
                    hide_email=mail is None,
                    business=company.business,
                )
                db.session.add(emp)
                employments.append(emp)

            db.session.flush()
            return _send_batch_invites_and_cleanup(employments)


def review_employment(employment_id, reject):
    with atomic_transaction(commit_at_end=True):
        employment = Employment.query.get(employment_id)

        if not employment:
            raise AuthorizationError(
                "Actor is not authorized to review the employment"
            )

        employment.validate_by(current_user, reject=reject)

    return employment


class ValidateEmployment(AuthenticatedMutation):
    """
    Validation d'une invitation de rattachement par le salarié.

    Retourne le rattachement validé.
    """

    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement à valider",
        )

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(active)
    def mutate(cls, _, info, employment_id):
        employment = review_employment(employment_id, reject=False)

        try:
            mailer.send_employment_validation_email(employment)
        except Exception as e:
            app.logger.exception(e)

        return employment


class RejectEmployment(AuthenticatedMutation):
    """
    Refus d'une invitation de rattachement par le salarié.

    Retourne le rattachement rejeté.
    """

    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement à refuser",
        )

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(active)
    def mutate(cls, _, info, employment_id):
        return review_employment(employment_id, reject=True)


def _get_employment_by_token(token):
    employment = Employment.query.filter(
        Employment.invite_token == token
    ).one_or_none()

    if (
        not employment
        or employment.validation_status
        != EmploymentRequestValidationStatus.PENDING
        or employment.is_dismissed
    ):
        raise InvalidTokenError("Token does not match a valid employment")

    if employment.is_temporary and employment.is_terminated:
        raise TokenExpiredError("This invitation has expired")

    return employment


class GetInvitation(graphene.ObjectType):
    employment = graphene.Field(
        EmploymentOutput, token=graphene.String(required=True)
    )

    def resolve_employment(self, info, token):
        return _get_employment_by_token(token)


class RedeemInvitation(graphene.Mutation):
    class Arguments:
        token = graphene.Argument(graphene.String, required=True)

    Output = EmploymentOutput

    @classmethod
    def mutate(cls, _, info, token):
        user_to_auth = None
        with atomic_transaction(commit_at_end=True):
            employment = _get_employment_by_token(token)

            if employment.user:
                user_to_auth = employment.user
                employment.validate_by(user=user_to_auth)

            else:

                @require_auth_with_write_access
                def bind_and_redeem():
                    employment.bind(current_user)
                    employment.validate_by(user=current_user)

                bind_and_redeem()

        if user_to_auth:

            @after_this_request
            def set_cookies(response):
                set_auth_cookies(
                    response,
                    **create_access_tokens_for(user_to_auth),
                    user_id=user_to_auth.id,
                )
                return response

        return employment


def _terminate_single_employment(employment_id, end_date=None):
    """
    Helper function to terminate a single employment.
    Returns (employment, error_message) tuple.
    """
    employment_end_date = end_date or date.today()
    employment = Employment.query.get(employment_id)

    if not employment:
        return None, "Employment not found"

    if current_user.id == employment.user_id:
        return None, "Cannot terminate your own employment"

    if not employment.is_acknowledged:
        return None, "Employment is inactive or already terminated"

    if employment.end_date:
        if not employment.is_temporary or employment.is_terminated:
            return None, "Employment is inactive or already terminated"
        if employment_end_date >= employment.end_date:
            return None, (
                "New end date must be before the current planned end date. "
                "Use updateTemporaryEndDate to extend."
            )

    if employment.start_date > employment_end_date:
        return None, "End date is before the employment start date"

    if _has_activities_after(employment, employment_end_date):
        return None, "User has logged activities after this end date"

    employment.end_date = employment_end_date
    db.session.add(employment)

    try:
        mailer.send_employment_terminated_email(employment)
    except Exception as e:
        app.logger.exception(e)

    return employment, None


class TerminateEmployment(AuthenticatedMutation):
    """
    Fin du rattachement d'un salarié.

    Retourne le rattachement.
    """

    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement à terminer",
        )
        end_date = graphene.Argument(
            graphene.Date,
            required=False,
            description="Date de fin du rattachement. Si non précisée, la date du jour sera utilisée.",
        )

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: Employment.query.get(
            kwargs["employment_id"]
        ).company_id,
        error_message="Actor is not authorized to terminate the employment",
    )
    def mutate(cls, _, info, employment_id, end_date=None):
        with atomic_transaction(commit_at_end=True):
            employment, error = _terminate_single_employment(
                employment_id, end_date
            )
            if error:
                if "Cannot terminate your own" in error:
                    raise UserSelfTerminateEmploymentError
                if "inactive or already terminated" in error:
                    raise EmploymentAlreadyTerminated(error)
                if "before the employment start date" in error:
                    raise InvalidParamsError(error)
                if "activities after" in error:
                    raise ActivityExistAfterEmploymentEndDate(error)
                if "before the current planned end date" in error:
                    raise InvalidParamsError(error)
                raise InvalidResourceError(error)

        return employment


class TerminateEmploymentInput(graphene.InputObjectType):
    employment_id = graphene.Int(
        required=True, description="Identifiant du rattachement à terminer"
    )
    end_date = graphene.Date(
        required=False,
        description="Date de fin du rattachement. Si non précisée, la date du jour sera utilisée.",
    )


class TerminateEmploymentResult(graphene.ObjectType):
    employment_id = graphene.Int()
    success = graphene.Boolean()
    error = graphene.String()


class BatchTerminateEmployments(AuthenticatedMutation):
    """
    Fin du rattachement de plusieurs salariés en une seule opération.

    Retourne la liste des résultats pour chaque rattachement.
    """

    class Arguments:
        employments = graphene.List(
            TerminateEmploymentInput,
            required=True,
            description="Liste des rattachements à terminer avec leurs dates de fin",
        )

    Output = graphene.List(TerminateEmploymentResult)

    @classmethod
    @with_authorization_policy(
        companies_admin,
        get_target_from_args=lambda *args, **kwargs: list(
            set(
                e.company_id
                for e in Employment.query.filter(
                    Employment.id.in_(
                        [emp["employment_id"] for emp in kwargs["employments"]]
                    )
                ).all()
            )
        ),
        error_message="Actor is not authorized to terminate at least one of these employments",
    )
    def mutate(cls, _, info, employments):
        results = []
        with atomic_transaction(commit_at_end=True):
            for emp_input in employments:
                employment, error = _terminate_single_employment(
                    emp_input["employment_id"],
                    emp_input.get("end_date"),
                )
                results.append(
                    TerminateEmploymentResult(
                        employment_id=emp_input["employment_id"],
                        success=error is None,
                        error=error,
                    )
                )

        return results


class UpdateTemporaryEndDate(AuthenticatedMutation):
    """
    Modification de la date de fin de rattachement d'un salarié temporaire.

    Retourne le rattachement modifié.
    """

    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement temporaire à modifier.",
        )
        end_date = graphene.Argument(
            graphene.Date,
            required=True,
            description="Nouvelle date de fin de rattachement.",
        )

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: Employment.query.get(
            kwargs["employment_id"]
        ).company_id,
        error_message="Actor is not authorized to update this employment",
    )
    def mutate(cls, _, info, employment_id, end_date):
        with atomic_transaction(commit_at_end=True):
            employment = Employment.query.get(employment_id)
            if not employment.is_temporary:
                raise InvalidParamsError(
                    "Only temporary employments can have their end date updated."
                )
            if employment.is_dismissed:
                raise InvalidParamsError(
                    "Cannot update a dismissed employment."
                )
            if (
                employment.validation_status
                == EmploymentRequestValidationStatus.REJECTED
            ):
                raise InvalidParamsError(
                    "Cannot update a rejected employment."
                )
            if employment.is_terminated:
                raise EmploymentAlreadyTerminated(
                    "This employment is already terminated. Use reattachment instead."
                )
            if end_date < employment.start_date:
                raise InvalidParamsError(
                    "End date must be on or after the start date."
                )
            if end_date < date.today():
                raise InvalidParamsError("End date must be today or later.")
            if (
                employment.end_date
                and end_date < employment.end_date
                and employment.user_id
                and _has_activities_after(employment, end_date)
            ):
                raise ActivityExistAfterEmploymentEndDate()
            employment.end_date = end_date
            db.session.add(employment)
        return employment


class CancelEmployment(AuthenticatedMutation):
    """
    Annulation du rattachement d'un salarié. Supprime le rattachement qu'il soit actif ou non.

    Retourne le rattachement
    """

    Output = Void

    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement à terminer",
        )

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: Employment.query.get(
            kwargs["employment_id"]
        ).company_id,
        error_message="Actor is not authorized to cancel the employment",
    )
    def mutate(self, _, info, employment_id):
        with atomic_transaction(commit_at_end=True):
            employment = Employment.query.get(employment_id)

            if employment.is_dismissed:
                raise InvalidResourceError(
                    f"Could not find valid employment with id {employment_id}"
                )

            employment.dismiss()

        return Void(success=True)


def _send_invitation_reminder(employment):
    """Returns False if there is no way to invite the employee again."""
    if not employment.invite_token:
        # Employments created by a third party software have no invite token:
        # the employee must go through the software validation link.
        link = get_pending_third_party_employment_link(employment.id)
        if link:
            mailer.send_third_party_employee_invite(link, employment)
            return True

        # Redeeming a standard invite logs the user in, which must not bypass
        # the activation of an account created by a third party software.
        if (
            employment.user
            and employment.user.status
            == UserAccountStatus.THIRD_PARTY_PENDING_APPROVAL
        ):
            app.logger.warning(
                f"Cannot remind {employment}: no pending third party link"
            )
            return False

        employment.invite_token = uuid4().hex

    mailer.send_employee_invite(employment, reminder=True)
    return True


class SendInvitationsReminders(AuthenticatedMutation):
    class Arguments:
        employment_ids = graphene.List(
            graphene.Int,
            description="Identifiants des rattachements pour lequels relancer un email d'invitation",
            required=True,
        )

    success = graphene.Boolean()
    sent_to_employment_ids = graphene.List(graphene.Int)

    @classmethod
    @with_authorization_policy(
        companies_admin,
        get_target_from_args=lambda *args, **kwargs: [
            e.company_id
            for e in Employment.query.filter(
                Employment.id.in_(kwargs["employment_ids"])
            ).all()
        ],
        error_message="Actor is not authorized to send invitation email for at least one of these employments",
    )
    def mutate(cls, _, info, employment_ids):
        min_time_between_emails = app.config[
            "MIN_DELAY_BETWEEN_INVITATION_EMAILS"
        ]
        sent_to_employment_ids = []
        for employment_id in employment_ids:
            employment = Employment.query.get(employment_id)
            if (
                employment.validation_status
                != EmploymentRequestValidationStatus.PENDING
                or employment.is_dismissed
            ):
                continue
            if employment.is_temporary and employment.is_terminated:
                continue
            last_sent = (
                employment.latest_invite_email_time
                or employment.reception_time
            )
            if datetime.now() - last_sent < min_time_between_emails:
                continue
            if _send_invitation_reminder(employment):
                db.session.commit()
                sent_to_employment_ids.append(employment_id)

        return SendInvitationsReminders(
            success=True, sent_to_employment_ids=sent_to_employment_ids
        )


class ChangeEmployeeRole(AuthenticatedMutation):
    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement pour lequel le rôle doit être changé",
        )
        has_admin_rights = graphene.Argument(
            graphene.Boolean,
            required=True,
            description="Précise si le salarié rattaché est gestionnaire de l'entreprise, et s'il pourra donc avoir les droits de consultation et d'administration associés.",
        )

    Output = CompanyOutput

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: Employment.query.get(
            kwargs["employment_id"]
        ).company_id,
        error_message="Actor is not authorized to change employee role",
    )
    def mutate(cls, _, info, employment_id, has_admin_rights):
        employment = Employment.query.get(employment_id)
        if current_user.id == employment.user_id:
            raise UserSelfChangeRoleError
        if has_admin_rights and employment.is_temporary:
            raise InvalidParamsError(
                "A temporary employee cannot have admin rights."
            )
        employment.has_admin_rights = has_admin_rights
        if not has_admin_rights:
            remove_admin_from_teams(employment.user_id, employment.company_id)
        db.session.commit()

        return Company.query.get(employment.company_id)


class ChangeEmployeeBusinessType(AuthenticatedMutation):
    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement pour lequel le rôle doit être changé",
        )
        business_type = graphene.Argument(
            graphene.String,
            required=True,
            description="Nouveau type d'activité de transport effectué par l'employé pour l'entreprise",
        )
        transport_type = graphene.Argument(
            graphene.String,
            required=True,
            description="Nouveau type de transport effectué par l'employé pour l'entreprise",
        )

    Output = CompanyOutput

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: Employment.query.get(
            kwargs["employment_id"]
        ).company_id,
        error_message="Actor is not authorized to change employee business type",
    )
    def mutate(cls, _, info, employment_id, business_type, transport_type):
        employment = Employment.query.get(employment_id)
        business = Business.query.filter(
            Business.business_type == BusinessType[business_type].value,
            Business.transport_type == TransportType[transport_type].value,
        ).one_or_none()

        if not business:
            raise InvalidParamsError(
                f"Business type {business_type} not found"
            )

        if business.id != employment.business_id:
            employment.business = business
            db.session.commit()

        return Company.query.get(employment.company_id)


class ChangeEmployeeTeam(AuthenticatedMutation):
    class Arguments:
        company_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant de l'entreprise pour laquelle l'équipe du salarié doit être changée.",
        )
        user_id = graphene.Argument(
            graphene.Int,
            required=False,
            description="Identifiant du salarié pour lequel l'équipe est modifiée.",
        )
        employment_id = graphene.Argument(
            graphene.Int,
            required=False,
            description="Identifiant de l'employment pour lequel l'équipe doit être modifiée.",
        )
        team_id = graphene.Int(
            required=False,
            description="Identifiant de la nouvelle équipe du salarié dans l'entreprise . Si ce paramètre est absent, le salarié ne sera plus rattaché à une équipe.",
        )

    Output = CompanyOutput

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: kwargs["company_id"],
        error_message="Actor is not authorized to change employee team",
    )
    def mutate(
        cls,
        _,
        info,
        company_id,
        user_id=None,
        employment_id=None,
        team_id=None,
    ):
        with atomic_transaction(commit_at_end=True):
            if (
                team_id is None
                or Team.query.get(team_id).company_id == company_id
            ):
                if user_id:
                    _bind_users_to_team(
                        user_ids=[user_id],
                        team_id=team_id,
                        company_id=company_id,
                    )
                elif employment_id:
                    _bind_employment_to_team(
                        employment_id=employment_id, team_id=team_id
                    )

        invalidate_pending_validations_cache(company_id)
        return Company.query.get(company_id)


class UpdateHideEmail(AuthenticatedMutation):
    class Arguments:
        employment_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du rattachement pour lequel l'option de visibilité de l'email doit être modifiée.",
        )
        hide_email = graphene.Argument(
            graphene.Boolean,
            required=True,
            description="Indique si l'email doit être caché ou non.",
        )

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(
        only_self_employment,
        get_target_from_args=lambda *args, **kwargs: kwargs["employment_id"],
        error_message="Forbidden access",
    )
    def mutate(
        cls,
        _,
        info,
        employment_id,
        hide_email,
    ):
        with atomic_transaction(commit_at_end=True):
            employment = Employment.query.get(employment_id)
            employment.hide_email = hide_email

        return employment


class SnoozeNbWorkerInfo(AuthenticatedMutation):
    class Arguments:
        employment_id = graphene.Int(
            required=True, description="Identifiant du rattachement"
        )

    Output = Void

    @classmethod
    @with_authorization_policy(
        only_self_employment,
        get_target_from_args=lambda *args, **kwargs: kwargs["employment_id"],
        error_message="Forbidden access",
    )
    def mutate(cls, _, info, employment_id):
        employment = Employment.query.get(employment_id)

        with atomic_transaction(commit_at_end=True):
            employment.nb_worker_info_snooze_date = date.today()

        return Void(success=True)


def _set_reattached_contract(employment, is_temporary, end_date):
    employment.is_temporary = is_temporary
    employment.end_date = end_date if is_temporary else None
    if is_temporary:
        employment.has_admin_rights = False


def _send_reattachment_email(employment):
    try:
        mailer.send_employment_reattachment_email(employment)
    except Exception as e:
        app.logger.exception(e)
        return False
    return True


class ReattachEmployment(AuthenticatedMutation):
    """
    Réattachement d'un salarié précédemment détaché à une entreprise.
    Crée un nouvel Employment avec statut APPROVED (pas de validation requise).

    Retourne le nouveau rattachement.
    """

    class Arguments:
        user_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant du salarié à réattacher",
        )
        company_id = graphene.Argument(
            graphene.Int,
            required=True,
            description="Identifiant de l'entreprise",
        )
        is_temporary = graphene.Boolean(
            required=False,
            default_value=False,
            description="Indique si le nouveau rattachement est temporaire.",
        )
        end_date = graphene.Date(
            required=False,
            description="Date de fin du rattachement temporaire.",
        )

    employment = graphene.Field(EmploymentOutput)
    email_sent = graphene.Boolean()

    @classmethod
    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda *args, **kwargs: kwargs["company_id"],
        error_message="Actor is not authorized to reattach employee",
    )
    def mutate(
        cls, _, info, user_id, company_id, is_temporary=False, end_date=None
    ):
        with atomic_transaction(commit_at_end=True):
            user = User.query.get(user_id)
            if not user:
                raise InvalidResourceError("User not found")

            company = Company.query.get(company_id)
            if not company:
                raise InvalidResourceError("Company not found")

            _check_employment_end_date(company, is_temporary, end_date)

            dismissed_employment = (
                Employment.query.filter(
                    Employment.user_id == user_id,
                    Employment.company_id == company_id,
                    Employment.is_dismissed == True,
                    or_(
                        Employment.end_date.is_(None),
                        Employment.end_date >= date.today(),
                    ),
                )
                .order_by(Employment.start_date.desc())
                .first()
            )

            if dismissed_employment:
                # Reactivate dismissed employment
                dismissed_employment.dismissed_at = None
                dismissed_employment.dismiss_author_id = None
                dismissed_employment.validation_status = (
                    EmploymentRequestValidationStatus.APPROVED
                )
                dismissed_employment.validation_time = datetime.now()
                _set_reattached_contract(
                    dismissed_employment, is_temporary, end_date
                )
                db.session.flush()

                return ReattachEmployment(
                    employment=dismissed_employment,
                    email_sent=_send_reattachment_email(dismissed_employment),
                )

            terminated_employment = (
                Employment.query.filter(
                    Employment.user_id == user_id,
                    Employment.company_id == company_id,
                    Employment.end_date.isnot(None),
                    Employment.end_date <= date.today(),
                )
                .order_by(Employment.end_date.desc())
                .first()
            )

            if not terminated_employment:
                raise InvalidParamsError(
                    "No terminated employment found for this user and company"
                )

            active_employment = Employment.query.filter(
                Employment.user_id == user_id,
                Employment.company_id == company_id,
                Employment.id != terminated_employment.id,
                or_(
                    Employment.end_date.is_(None),
                    Employment.end_date >= date.today(),
                ),
                ~Employment.is_dismissed,
                Employment.validation_status
                == EmploymentRequestValidationStatus.APPROVED,
            ).first()

            if active_employment:
                raise InvalidParamsError(
                    "An active employment already exists for this user and company"
                )

            # Case 1: Same-day termination → Cancel the termination (error correction)
            if terminated_employment.end_date == date.today():
                _set_reattached_contract(
                    terminated_employment, is_temporary, end_date
                )
                terminated_employment.detachment_request = None
                db.session.flush()

                return ReattachEmployment(
                    employment=terminated_employment,
                    email_sent=_send_reattachment_email(terminated_employment),
                )

            # Case 2: Termination with days gap → Create new employment
            new_employment = Employment(
                reception_time=datetime.now(),
                submitter=current_user,
                validation_status=EmploymentRequestValidationStatus.APPROVED,
                validation_time=datetime.now(),
                start_date=date.today(),
                company=company,
                user=user,
                user_id=user_id,
                has_admin_rights=terminated_employment.has_admin_rights,
                team_id=terminated_employment.team_id,
                hide_email=terminated_employment.hide_email,
                business=company.business,
            )
            _set_reattached_contract(new_employment, is_temporary, end_date)
            db.session.add(new_employment)
            db.session.flush()
            email_sent = _send_reattachment_email(new_employment)

        return ReattachEmployment(
            employment=new_employment, email_sent=email_sent
        )


DETACHMENT_COOLDOWN_HOURS = 48


class EmploymentRequestDetachmentInput:
    employment_id = graphene.Argument(
        graphene.Int,
        required=True,
        description="Identifiant du rattachement pour lequel demander le détachement.",
    )


class RequestDetachment(AuthenticatedMutation):
    """
    Demande de détachement par un salarié.

    Envoie un e-mail au(x) gestionnaire(s) de l'entreprise.
    """

    Arguments = EmploymentRequestDetachmentInput

    Output = EmploymentOutput

    @classmethod
    @with_authorization_policy(active)
    def mutate(cls, _, info, employment_id):
        with atomic_transaction(commit_at_end=True):
            employment = Employment.query.get(employment_id)
            if not employment:
                raise InvalidParamsError("Employment not found")
            if current_user.id != employment.user_id:
                raise AuthorizationError(
                    "Only the employee can request detachment"
                )
            if not employment.is_active:
                raise InvalidParamsError("Employment is not active")
            existing = employment.detachment_request
            if existing and existing.get("last_sent_at"):
                elapsed = datetime.now() - datetime.fromtimestamp(
                    existing["last_sent_at"]
                )
                if elapsed.total_seconds() < DETACHMENT_COOLDOWN_HOURS * 3600:
                    raise InvalidParamsError(
                        "A request was already sent recently, please wait 48 hours"
                    )

            is_relance = existing and existing.get("requested_at")
            now_ts = int(datetime.now().timestamp())

            if is_relance:
                employment.detachment_request = {
                    **existing,
                    "last_sent_at": now_ts,
                }
                request_date = datetime.fromtimestamp(
                    existing["requested_at"]
                ).strftime("%d/%m/%Y")
            else:
                employment.detachment_request = {
                    "requested_at": now_ts,
                    "last_sent_at": now_ts,
                }
                request_date = None

            admin_ids = [
                e.user_id
                for e in employment.company.employments
                if e.has_admin_rights and e.is_active
            ]
            db.session.add(employment)

        if not app.config["DISABLE_EMAIL"]:
            try:
                for admin_id in admin_ids:
                    send_detachment_email.delay(
                        employment.id, admin_id, now_ts, request_date
                    )
            except Exception:
                # The request is already committed: release the cooldown so
                # the employee can retry instead of waiting 48 hours
                app.logger.exception("Could not enqueue detachment emails")
                release_detachment_cooldown(employment.id, now_ts)
                raise InternalError("Could not send the detachment request")

        return employment
