import copy
import secrets
from datetime import datetime
from urllib.parse import quote, unquote, urlencode
from uuid import uuid4

import graphene
import jwt
from flask import after_this_request, redirect, request, send_file
from flask_apispec import doc, use_kwargs
from graphene import InputObjectType
from marshmallow import Schema
from webargs import fields

from app import app, db
from app.controllers.company import find_business
from app.controllers.utils import atomic_transaction
from app.data_access.control_data import ControllerControlOutput
from app.data_access.controller_user import ControllerUserOutput
from app.domain.control_bulletin import save_control_bulletin
from app.domain.controller import (
    check_idp_allowed,
    create_controller_user,
    get_controller_from_ac_info,
    update_controller_user,
)
from app.domain.permissions import (
    controller_can_see_control,
    can_access_control_bulletin,
)
from app.domain.work_days import group_user_events_by_day_with_limit
from app.helpers.agent_connect import get_agent_connect_user_info
from app.helpers.authentication import (
    UserTokensWithAC,
    bind_sso_state,
    current_user,
    unset_ac_auth_cookies,
    verify_sso_state,
)
from app.helpers.authentication_controller import (
    create_access_tokens_for_controller,
    set_controller_auth_cookies,
)
from app.helpers.authorization import (
    controller_only,
    with_authorization_policy,
)
from app.helpers.errors import (
    AuthorizationError,
    InvalidControlToken,
    ControlNotFound,
    InvalidParamsError,
    OrganizationalUnitContactAlreadyClaimedError,
)
from app.helpers.graphene_types import TimeStamp
from app.helpers.organizational_unit_matching import (
    get_unclaimed_organizational_unit_contacts,
    rank_organizational_unit_contact_candidates,
)
from app.helpers.pdf.control_bulletin import generate_control_bulletin_pdf
from app.helpers.pdf.mission_details import generate_mission_details_pdf
from app.helpers.tachograph import (
    get_tachograph_archive_controller,
    get_tachograph_archive_control,
)
from app.helpers.xls.controllers import send_control_as_one_excel_file
from app.helpers.xml import send_control_as_greco_xml
from app.models import Mission
from app.models.controller_control import (
    ControllerControl,
    ControlType,
    CUSTOM_CHECK_TYPE,
)
from app.models.controller_user import ControllerUser
from app.models.organizational_unit_contact import OrganizationalUnitContact
from app.models.queries import add_mission_relations, query_controls
from app.services.natinf_search import search_natinf


@app.route("/ac/authorize")
def redirect_to_ac_authorize():
    state = secrets.token_hex(16)
    query_params = {
        "state": state,
        "nonce": uuid4().hex,
        "response_type": "code",
        "scope": "openid uid email given_name usual_name organizational_unit idp_id",
        "client_id": app.config["AC_CLIENT_ID"],
        "acr_values": "eidas1",
        "idp_hint": app.config["CERBRE_IDP_ID"]
    }
    response = redirect(
        f"{app.config['AC_AUTHORIZE_URL']}?{request.query_string.decode('utf-8')}&{urlencode(query_params, quote_via=quote)}",
        code=302,
    )
    bind_sso_state(response, "acState", state)
    return response


@app.route("/ac/logout")
def redirect_to_ac_logout():
    ac_token_hint = request.cookies.get("act")

    @after_this_request
    def unset_ac_cookies(response):
        unset_ac_auth_cookies(response)
        return response

    if not ac_token_hint:
        app.logger.warning(
            "Attempt do disconnect from AgentConnect a user who is not logged in"
        )
        return redirect("/logout", code=302)

    query_params = {"state": uuid4().hex, "id_token_hint": ac_token_hint}

    return redirect(
        f"{app.config['AC_LOGOUT_URL']}?{request.query_string.decode('utf-8')}&{urlencode(query_params, quote_via=quote)}",
        code=302,
    )


class ControllerScanCode(graphene.Mutation):
    class Arguments:
        jwt_token = graphene.String(required=True)

    Output = ControllerControlOutput

    @classmethod
    @with_authorization_policy(controller_only)
    def mutate(cls, _, info, jwt_token):
        try:
            decoded_token = jwt.decode(
                jwt_token,
                app.config["CONTROL_SIGNING_KEY"],
                algorithms="HS256",
            )
        except:
            raise InvalidControlToken
        control = ControllerControl.get_or_create_mobilic_control(
            controller_id=current_user.id,
            user_id=decoded_token["userId"],
            qr_code_generation_time=datetime.fromtimestamp(
                decoded_token["dateCodeGeneration"]
            ),
        )
        return control


class ControllerSaveControlBulletin(graphene.Mutation):
    Output = ControllerControlOutput

    class Arguments:
        control_id = graphene.Int(required=False)
        type = graphene.String(required=False)
        user_first_name = graphene.String(required=False)
        user_last_name = graphene.String(required=False)
        user_birth_date = graphene.Date(required=False)
        user_nationality = graphene.String(required=False)
        siren = graphene.String(required=False)
        company_name = graphene.String(required=False)
        company_address = graphene.String(required=False)
        location_commune = graphene.String(required=False)
        location_department = graphene.String(required=False)
        location_lieu = graphene.String(required=False)
        location_id = graphene.Int(required=False)
        vehicle_registration_number = graphene.String(required=False)
        vehicle_registration_country = graphene.String(required=False)
        mission_address_begin = graphene.String(required=False)
        mission_address_end = graphene.String(required=False)
        transport_type = graphene.String(required=False)
        articles_nature = graphene.String(required=False)
        license_number = graphene.String(required=False)
        license_copy_number = graphene.String(required=False)
        observation = graphene.String(required=False)
        is_vehicle_immobilized = graphene.Boolean(
            required=False, default_value=False
        )
        business_type = graphene.String(required=False)
        is_day_page_filled = graphene.Boolean(required=False)
        delivered_by_hand = graphene.Boolean(required=False)
        vehicle_weight = graphene.String(required=False)
        real_vehicle_weight = graphene.Float(required=False)

    @classmethod
    @with_authorization_policy(controller_only)
    def mutate(
        cls,
        _,
        info,
        control_id=None,
        type=None,
        user_first_name=None,
        user_last_name=None,
        user_nationality=None,
        user_birth_date=None,
        siren=None,
        company_name=None,
        company_address=None,
        location_commune=None,
        location_department=None,
        location_lieu=None,
        location_id=None,
        vehicle_registration_number=None,
        vehicle_registration_country=None,
        mission_address_begin=None,
        mission_address_end=None,
        transport_type=None,
        articles_nature=None,
        license_number=None,
        license_copy_number=None,
        observation=None,
        is_vehicle_immobilized=None,
        business_type=None,
        is_day_page_filled=None,
        delivered_by_hand=None,
        vehicle_weight=None,
        real_vehicle_weight=None,
    ):
        business_id = None
        if business_type is not None:
            business = find_business(business_type, transport_type)
            if not business:
                raise InvalidParamsError(
                    f"Cannot save control: business type {business_type} not found"
                )
            business_id = business.id

        if control_id:
            controller_can_see_control(current_user, control_id)
            control = ControllerControl.query.filter(
                ControllerControl.id == control_id
            ).one()
            if control.sent_to_admin or control.sent_to_driver:
                raise InvalidParamsError(
                    "Impossible de modifier le bulletin de contrôle : il a déjà été envoyé"
                )
            now = datetime.now()
            if not control.control_bulletin_creation_time:
                control.control_bulletin_creation_time = now
                control.control_bulletin_update_time = now
            else:
                control.control_bulletin_update_time = now
        elif type == ControlType.sans_lic.name:
            control = ControllerControl.create_no_lic_control(
                current_user.id, business_id
            )
        elif (
            type == ControlType.lic_papier.name
            and is_day_page_filled is not None
        ):
            control = ControllerControl.create_lic_papier_control(
                current_user.id, business_id, is_day_page_filled
            )
        else:
            raise InvalidParamsError(
                "Cannot save control: 'type' or 'is_day_page_filled' is missing."
            )

        save_control_bulletin(
            control,
            user_first_name,
            user_last_name,
            user_nationality,
            user_birth_date,
            siren,
            company_name,
            company_address,
            location_commune,
            location_department,
            location_lieu,
            location_id,
            vehicle_registration_number,
            vehicle_registration_country,
            mission_address_begin,
            mission_address_end,
            transport_type,
            articles_nature,
            license_number,
            license_copy_number,
            observation,
            is_vehicle_immobilized,
            business_id,
            is_day_page_filled,
            delivered_by_hand,
            vehicle_weight,
            real_vehicle_weight,
        )
        db.session.commit()
        return control


class ReportedInfractionInput(InputObjectType):
    sanction = graphene.String()
    date_str = graphene.String()
    type = graphene.String()
    unit = graphene.String()
    custom_label = graphene.String()
    custom_description = graphene.String()
    custom_articles = graphene.String()


class ControllerSaveReportedInfractions(graphene.Mutation):
    Output = ControllerControlOutput

    class Arguments:
        control_id = graphene.Int(required=False)
        reported_infractions = graphene.List(ReportedInfractionInput)

    @classmethod
    @with_authorization_policy(controller_only)
    @with_authorization_policy(
        controller_can_see_control,
        get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
    )
    def mutate(cls, _, info, control_id=None, reported_infractions=[]):
        now = datetime.now()
        control = ControllerControl.query.get(control_id)
        if control.sent_to_admin or control.sent_to_driver:
            raise InvalidParamsError(
                "Impossible de modifier les infractions : le bulletin de contrôle a déjà été envoyé"
            )
        if control.reported_infractions_first_update_time is None:
            control.reported_infractions_first_update_time = now

        # Compute sets of custom infractions before and after to detect changes
        existing_custom_keys = {
            (inf.get("date"), inf.get("sanction"))
            for inf in (control.observed_infractions or [])
            if inf.get("check_type") == CUSTOM_CHECK_TYPE
            and inf.get("is_reported", False)
        }
        reported_custom_keys = {
            (ri.date_str, ri.sanction)
            for ri in reported_infractions
            if ri.type == CUSTOM_CHECK_TYPE
        }
        has_custom_changes = existing_custom_keys != reported_custom_keys

        # Always update the global last update time
        control.reported_infractions_last_update_time = now
        # Update custom-specific timestamp only when custom infractions changed
        if has_custom_changes:
            control.reported_custom_infractions_last_update_time = now

        if control.control_type == ControlType.lic_papier:
            control.observed_infractions = []
            business_id = control.control_bulletin.get("business_id")
            control.observed_infractions = [
                {
                    "sanction": reported_infraction.sanction,
                    "date": reported_infraction.date_str,
                    "is_reportable": True,
                    "is_reported": True,
                    "extra": None,
                    "business_id": business_id,
                    "check_type": reported_infraction.type,
                    "check_unit": reported_infraction.unit,
                    "custom_label": reported_infraction.custom_label,
                    "custom_description": reported_infraction.custom_description,
                    "custom_articles": reported_infraction.custom_articles,
                }
                for reported_infraction in reported_infractions
            ]
        else:
            observed_infractions = copy.deepcopy(control.observed_infractions)

            # Mark existing infractions as reported/not reported
            for infraction in observed_infractions:
                infraction["is_reported"] = any(
                    ri.date_str == infraction.get("date")
                    and ri.sanction == infraction.get("sanction")
                    for ri in reported_infractions
                )

            # Keep all computed infractions and only reported custom infractions
            observed_infractions = [
                inf
                for inf in observed_infractions
                if inf.get("check_type") != CUSTOM_CHECK_TYPE
                or inf.get("is_reported", False)
            ]

            # Add new custom infractions that don't exist yet
            existing_infraction_keys = {
                (inf.get("date"), inf.get("sanction"))
                for inf in observed_infractions
            }

            for reported_infraction in reported_infractions:
                infraction_key = (
                    reported_infraction.date_str,
                    reported_infraction.sanction,
                )

                # If this is a new custom infraction, add it
                if (
                    infraction_key not in existing_infraction_keys
                    and reported_infraction.type == "custom"
                ):
                    custom_label = reported_infraction.custom_label or ""
                    custom_description = (
                        reported_infraction.custom_description or ""
                    )
                    custom_articles = reported_infraction.custom_articles or ""
                    unit = reported_infraction.unit or "day"
                    label = (
                        custom_label.strip() or reported_infraction.sanction
                    )

                    observed_infractions.append(
                        {
                            "sanction": reported_infraction.sanction,
                            "date": reported_infraction.date_str,
                            "is_reportable": True,
                            "is_reported": True,
                            "extra": None,
                            "business_id": None,
                            "check_type": CUSTOM_CHECK_TYPE,
                            "check_unit": unit,
                            "custom_label": label,
                            "custom_description": custom_description,
                            "custom_articles": custom_articles,
                        }
                    )

            control.observed_infractions = observed_infractions

        db.session.commit()
        return control


class ControllerUpdateDeliveryStatus(graphene.Mutation):
    Output = ControllerControlOutput

    class Arguments:
        control_id = graphene.Int(required=True)
        delivered_by_hand = graphene.Boolean(required=True)

    @classmethod
    @with_authorization_policy(controller_only)
    @with_authorization_policy(
        controller_can_see_control,
        get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
    )
    def mutate(cls, _, info, control_id, delivered_by_hand):
        control = ControllerControl.query.get(control_id)

        control.delivered_by_hand = delivered_by_hand

        db.session.commit()
        return control


class AgentConnectLogin(graphene.Mutation):
    class Arguments:
        authorization_code = graphene.String(required=True)
        state = graphene.String(required=True)
        original_redirect_uri = graphene.String(required=True)
        create = graphene.Boolean(required=False)

    Output = UserTokensWithAC

    @classmethod
    def mutate(
        cls,
        _,
        info,
        authorization_code,
        original_redirect_uri,
        state,
    ):
        verify_sso_state("acState", state)
        with atomic_transaction(commit_at_end=True):
            ac_user_info, ac_token = get_agent_connect_user_info(
                authorization_code, original_redirect_uri
            )
            check_idp_allowed(ac_user_info)
            controller = get_controller_from_ac_info(ac_user_info)

            if not controller:
                controller = create_controller_user(ac_info=ac_user_info)
            else:
                update_controller_user(controller, ac_user_info)

        tokens = create_access_tokens_for_controller(controller)

        @after_this_request
        def set_cookies(response):
            set_controller_auth_cookies(
                response,
                controller_user_id=controller.id,
                **tokens,
                ac_token=ac_token,
            )
            response.delete_cookie("acState", path="/")
            return response

        return UserTokensWithAC(**tokens, ac_token=ac_token)


class ControllerChangeGrecoId(graphene.Mutation):
    class Arguments:
        greco_id = graphene.String(required=True)

    Output = ControllerUserOutput

    @classmethod
    @with_authorization_policy(controller_only)
    def mutate(cls, _, info, greco_id):
        old_greco_id = current_user.greco_id
        if old_greco_id != greco_id:
            with atomic_transaction(commit_at_end=True):
                current_user.greco_id = greco_id
        return current_user


class ControllerSelectOrganizationalUnitContact(graphene.Mutation):
    class Arguments:
        organizational_unit_contact_id = graphene.Int(required=True)

    Output = ControllerUserOutput

    @classmethod
    @with_authorization_policy(controller_only)
    def mutate(cls, _, info, organizational_unit_contact_id):
        with atomic_transaction(commit_at_end=True):
            contact = OrganizationalUnitContact.query.get(
                organizational_unit_contact_id
            )
            if not contact:
                raise InvalidParamsError(
                    "Unknown organizational unit contact id"
                )

            existing_claimant = ControllerUser.query.filter(
                ControllerUser.organizational_unit_contact_id
                == organizational_unit_contact_id
            ).first()
            if (
                existing_claimant is not None
                and existing_claimant.organizational_unit
                != current_user.organizational_unit
            ):
                raise OrganizationalUnitContactAlreadyClaimedError()

            current_user.organizational_unit_contact_id = (
                organizational_unit_contact_id
            )
        return current_user


class NatinfResult(graphene.ObjectType):
    """NATINF search result"""

    code = graphene.String(required=True)
    label = graphene.String(required=True)
    description = graphene.String()
    articles = graphene.String()


class OrganizationalUnitContactCandidate(graphene.ObjectType):
    """A candidate organizational unit contact for manual resolution"""

    id = graphene.Int(required=True)
    organizational_unit = graphene.String(required=True)
    address = graphene.String()
    phone_number = graphene.String()
    email = graphene.String()
    score = graphene.Float(
        required=True,
        description="Similarity score (0-1) against the controller's raw"
        " organizational_unit claim",
    )


class Query(graphene.ObjectType):
    controller_user = graphene.Field(
        ControllerUserOutput,
        id=graphene.Int(required=True),
        description="Consultation des informations d'un contrôleur",
    )

    control_data = graphene.Field(
        ControllerControlOutput,
        control_id=graphene.Int(required=True),
        description="Identifiant du contrôle à récupérer",
    )

    search_natinf = graphene.List(
        NatinfResult,
        query=graphene.String(required=True),
        description="Recherche de codes NATINF depuis natinfo.app",
    )

    organizational_unit_contact_candidates = graphene.List(
        OrganizationalUnitContactCandidate,
        description="Organismes non encore rattachés à un contrôleur,"
        " triés par pertinence",
    )

    @with_authorization_policy(controller_only)
    def resolve_controller_user(self, info, id):
        controller_user = ControllerUser.query.get(id)
        if not controller_user:
            raise AuthorizationError("Unknown controller id")
        if current_user.id != id:
            raise AuthorizationError("Can not view info of other Controller")
        return controller_user

    @with_authorization_policy(
        controller_can_see_control,
        get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
    )
    def resolve_control_data(self, info, control_id):
        with atomic_transaction(commit_at_end=False):
            with db.session.no_autoflush:
                db.session().execute("SET CONSTRAINTS ALL DEFERRED")
                controller_control = ControllerControl.query.get(control_id)
                return controller_control

    @with_authorization_policy(controller_only)
    def resolve_search_natinf(self, info, query):
        """Search for NATINF codes - only accessible by controllers"""
        results = search_natinf(query)
        return [NatinfResult(**result) for result in results]

    @with_authorization_policy(controller_only)
    def resolve_organizational_unit_contact_candidates(self, info):
        candidates = get_unclaimed_organizational_unit_contacts()
        scored = rank_organizational_unit_contact_candidates(
            current_user.organizational_unit, candidates
        )
        return [
            OrganizationalUnitContactCandidate(
                id=contact.id,
                organizational_unit=contact.organizational_unit,
                address=contact.address,
                phone_number=contact.phone_number,
                email=contact.email,
                score=round(score, 4),
            )
            for contact, score in scored
        ]


class MissionControlExportSchema(Schema):
    mission_id = fields.Int(required=True)
    control_id = fields.Int(required=True)


@app.route("/users/generate_mission_control_export", methods=["POST"])
@use_kwargs(MissionControlExportSchema, apply=True)
@with_authorization_policy(
    controller_can_see_control,
    get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
)
def generate_mission_control_export(mission_id, control_id):
    with atomic_transaction(commit_at_end=False):
        db.session().execute("SET CONSTRAINTS ALL DEFERRED")
        mission = add_mission_relations(Mission.query).get(mission_id)
        controller_control = ControllerControl.query.get(control_id)

        pdf = generate_mission_details_pdf(
            mission,
            controller_control.user,
            max_reception_time=controller_control.qr_code_generation_time,
        )

        return send_file(
            pdf,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"Détails de la mission {mission.name or mission.id} pour {controller_control.user.display_name}",
        )


@app.route("/controllers/download_control_report", methods=["POST"])
@doc(description="Téléchargement du contrôle au format Excel")
@use_kwargs({"control_id": fields.Int(required=True)}, apply=True)
@with_authorization_policy(
    controller_can_see_control,
    get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
)
def download_control_report(control_id):
    control = ControllerControl.query.get(control_id)

    return send_control_as_one_excel_file(control)


@app.route("/controllers/download_control_xml", methods=["POST"])
@doc(description="Téléchargement du contrôle au format XML")
@use_kwargs({"control_id": fields.Int(required=True)}, apply=True)
@with_authorization_policy(
    controller_can_see_control,
    get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
)
def download_control_xml(control_id):
    control = ControllerControl.query.get(control_id)
    return send_control_as_greco_xml(control)


@app.route("/controllers/generate_tachograph_files", methods=["POST"])
@doc(
    description="Génération de fichiers C1B contenant les données d'activité des salariés liés aux contrôles"
)
@with_authorization_policy(controller_only)
@use_kwargs(
    {
        "min_date": fields.Date(required=True),
        "max_date": fields.Date(required=True),
        "with_digital_signatures": fields.Boolean(required=False),
    },
    apply=True,
)
def controller_download_tachograph_files(
    min_date, max_date, with_digital_signatures=False
):
    with atomic_transaction(commit_at_end=False):
        with db.session.no_autoflush:
            db.session().execute("SET CONSTRAINTS ALL DEFERRED")
            controls = query_controls(
                controller_user_id=current_user.id,
                start_time=min_date,
                end_time=max_date,
                controls_type=ControlType.mobilic,
            ).all()

            archive = get_tachograph_archive_controller(
                controls=controls, with_signatures=with_digital_signatures
            )
            return send_file(
                archive,
                mimetype="application/zip",
                as_attachment=True,
                download_name="fichiers_C1B.zip",
            )


@app.route("/controllers/download_control_c1b", methods=["POST"])
@doc(
    description="Génération d'un fichier C1B contenant les données d'activité du salarié liées à un contrôle"
)
@with_authorization_policy(controller_only)
@use_kwargs(
    {
        "control_id": fields.Int(required=True),
        "with_digital_signatures": fields.Boolean(required=False),
        "employee_version": fields.Boolean(required=False),
    },
    apply=True,
)
def controller_download_control_c1b_file(
    control_id, with_digital_signatures=False, employee_version=False
):
    with atomic_transaction(commit_at_end=False):
        with db.session.no_autoflush:
            db.session().execute("SET CONSTRAINTS ALL DEFERRED")
            control = ControllerControl.query.filter(
                ControllerControl.id == control_id
            ).one_or_none()

            if control is None:
                raise ControlNotFound(
                    message=f"Control #{control_id} not found"
                )

            archive = get_tachograph_archive_control(
                control=control,
                with_signatures=with_digital_signatures,
                employee_version=employee_version,
            )
            return send_file(
                archive,
                mimetype="application/zip",
                as_attachment=True,
                download_name=f"fichiers_C1B_#{control_id}.zip",
            )


@app.route("/controllers/generate_control_bulletin", methods=["POST"])
@doc(
    description="Génération d'un bulletin de contrôle en bord de route au format PDF"
)
@use_kwargs({"control_id": fields.Int(required=True)}, apply=True)
@with_authorization_policy(
    can_access_control_bulletin,
    get_target_from_args=lambda *args, **kwargs: kwargs["control_id"],
)
def generate_control_bulletin_pdf_export(control_id):
    control = ControllerControl.query.filter(
        ControllerControl.id == control_id
    ).one()

    pdf = generate_control_bulletin_pdf(control)

    if not control.control_bulletin_first_download_time:
        control.control_bulletin_first_download_time = datetime.now()
        db.session.commit()

    return send_file(
        pdf,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=control.bdc_filename,
    )
