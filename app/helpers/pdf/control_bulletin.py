from datetime import datetime

from app.domain.business import get_businesses_display_name
from app.domain.regulations import get_default_business
from app.helpers.errors import InvalidParamsError
from app.helpers.pdf import generate_pdf_from_template, generate_pdf_from_list
from app.models import Business
from app.models.controller_control import ControlType, CUSTOM_CHECK_TYPE

NATINF_METADATA = {
    "11292": {
        "nature": "Contravention de 4ème classe",
        "qualification": "EMPLOI DE SALARIE AU DELA DE LA DUREE QUOTIDIENNE MAXIMALE DE TRAVAIL EFFECTIF - ENTREPRISE DE TRANSPORT ROUTIER",
        "definition": "ART.R.3315-5 AL.1, ART.R.3312-51, ART.D.3312-64, ART.R.3312-34, ART.D.3312-6, ART.R.3312-11, ART.D.3312-31, ART.R.3312-3 C.TRANSPORTS.",
    },
    "11289": {
        "nature": "Contravention de 5ème classe",
        "qualification": "EMPLOI, PAR ENTREPRISE DE TRANSPORT ROUTIER DE MARCHANDISES, DE PERSONNEL ROULANT AU DELA DE LA DUREE DE TEMPS DE SERVICE MAXIMALE HEBDOMADAIRE SUR UNE SEMAINE ISOLEE",
        "definition": "ART.R.3315-6 AL.1, ART.R.3312-50, ART.D.3312-45, ART.R.3312-34, ART.D.3312-37 C.TRANSPORTS.",
    },
    "20525": {
        "nature": "Contravention de 4ème classe",
        "qualification": "EMPLOI DE PERSONNEL ROULANT SANS REPOS QUOTIDIEN SUFFISANT - ENTREPRISE DE TRANSPORT ROUTIER",
        "definition": "ART.R.3315-5 AL.1, ART.R.3312-13, ART.R.3312-30 AL.5, ART.R.3312-53 2°, ART.R.3312-3, ART.R.3312-34 C.TRANSPORTS.",
    },
    "32083": {
        "nature": "Contravention de 5ème classe",
        "qualification": "DEPASSEMENT DE LA DUREE MAXIMALE QUOTIDIENNE DE TRAVAIL DU PERSONNEL ROULANT DE NUIT - ENTREPRISE DE TRANSPORT ROUTIER",
        "definition": "ART.R.3315-3 AL.1, ART.L.3312-1 C.TRANSPORTS. ART.L.3122-5 C.TRAVAIL.",
    },
    "13152": {
        "nature": "Contravention de 5ème classe",
        "qualification": "EMPLOI DE SALARIE SANS RESPECT DE LA DUREE MINIMALE DE REPOS HEBDOMADAIRE",
        "definition": "ART.R.3135-2 AL.1, ART.L.3132-1, ART.L.3132-2 C.TRAVAIL.",
    },
    "23103": {
        "nature": "Contravention de 4ème classe",
        "qualification": "TRANSPORT ROUTIER DE MARCHANDISES SANS LIVRET INDIVIDUEL DE CONTROLE CONFORME - TRANSPORT SANS HORAIRE FIXE",
        "definition": "ART.R.3315-5 AL.1, ART.R.3312-58 2°, ART.R.3312-34 C.TRANSPORTS. ART.3 ANX.II ARR.MINIST DU 20/07/1998.",
    },
    "25666": {
        "nature": "Contravention de 4ème classe",
        "qualification": "TRANSPORT ROUTIER DE PERSONNES SANS LIVRET INDIVIDUEL DE CONTROLE CONFORME",
        "definition": "ART.R.3315-5 AL.1, ART.R.3312-19 2°, ART.R.3312-3 C.TRANSPORTS.",
    },
    "35187": {
        "nature": "Contravention de 4ème classe",
        "qualification": "PRISE INSUFFISANTE DE PAUSE PENDANT LE TEMPS DE TRAVAIL PAR PERSONNEL ROULANT D'UNE ENTREPRISE DE TRANSPORT PUBLIC ROUTIER",
        "definition": "ART.R.3315-5 AL.1, ART.L.3312-2 C.TRANSPORTS.",
    },
}


def generate_control_bulletin_pdf(control):
    controller = control.controller_user
    if (
        controller
        and controller._is_mi()
        and not (controller.greco_id and controller.greco_id.strip())
    ):
        raise InvalidParamsError(
            "Le matricule (RIO/greco_id) est obligatoire pour "
            "les contrôleurs du Ministère de l'Intérieur"
        )

    part_one = _generate_part_one(control=control)
    part_two = _generate_part_two(control=control)
    pdf_files = [part_one, part_two]

    pdf = generate_pdf_from_list(pdf_files)
    return pdf


def _get_business_types(control):
    # Déterminer le(s) type(s) d'activités à afficher dans le BDC
    is_control_mobilic = control.control_type == ControlType.mobilic
    if is_control_mobilic:
        business_ids = list(
            control.control_bulletin.get("employments_business_types").values()
        )
    else:
        business_id = control.control_bulletin.get("business_id", None)
        business = get_default_business(business_id=business_id)
        business_ids = [business.id]
    businesses = Business.query.filter(Business.id.in_(business_ids)).all()
    return ", ".join({b.transport_type.name for b in businesses})


def _get_controller_service(controller):
    if controller._is_mi() or controller.is_central_administration:
        return ""
    contact = controller.organizational_unit_contact
    if contact:
        return contact.organizational_unit
    return controller.organizational_unit or ""


def _get_controller_contact_info(controller):
    if controller._is_mi() or controller.is_central_administration:
        return "", "", ""

    contact = controller.organizational_unit_contact
    controller_address = contact.address if contact and contact.address else ""
    controller_phone = (
        contact.phone_number if contact and contact.phone_number else ""
    )
    controller_email = contact.email if contact and contact.email else ""
    return controller_address, controller_phone, controller_email


def _get_controller_signature(controller):
    if controller._is_ctt() or controller._is_mi():
        return controller.greco_id or "-"
    return f"{controller.last_name} {controller.first_name}"


def _get_controller_bulletin_info(control):
    # Signature de l'agent
    # CTT=greco id
    # MI=greco id (anonymisation)
    # IT=nom de l'agent
    if not control.controller_user:
        return "", "", "", "", "-"

    controller = control.controller_user
    controller_service = _get_controller_service(controller)
    (
        controller_address,
        controller_phone,
        controller_email,
    ) = _get_controller_contact_info(controller)
    controller_signature = _get_controller_signature(controller)

    return (
        controller_service,
        controller_email,
        controller_address,
        controller_phone,
        controller_signature,
    )


def _get_formatted_birth_date(control):
    birth_date_str = control.control_bulletin.get("user_birth_date")
    if not birth_date_str:
        return "-"
    return datetime.strptime(birth_date_str, "%Y-%m-%d").strftime("%d/%m/%Y")


def _get_printed_vehicle_weight(control):
    # Détermine la valeur du poids de véhicule à afficher (Poids réel "real_vehicle_weight", PTAC, PV ou '-' si pas de valeur renseignée)
    if (
        control.control_bulletin
        and control.control_bulletin.get("real_vehicle_weight") is not None
    ):
        value = control.control_bulletin.get("real_vehicle_weight")
        formatted_value = str(value).replace(".", ",")
        return f"{formatted_value} tonnes"
    if control.control_bulletin and control.control_bulletin.get(
        "vehicle_weight"
    ):
        return control.control_bulletin.get("vehicle_weight")
    return "-"


def _generate_part_one(control):
    business_types = _get_business_types(control)

    (
        controller_service,
        controller_email,
        controller_address,
        controller_phone,
        controller_signature,
    ) = _get_controller_bulletin_info(control)

    formatted_birth_date = _get_formatted_birth_date(control)
    printed_vehicle_weight_value = _get_printed_vehicle_weight(control)

    return generate_pdf_from_template(
        "control_bulletin.html",
        control_bulletin_id=control.reference,
        control_time=control.creation_time,
        control_end_time=control.control_bulletin_update_time,
        control_date=control.creation_time,
        control_location=f"{control.control_bulletin.get('location_lieu')}, {control.control_bulletin.get('location_commune')}",
        controlled_employee_first_name=control.user_first_name,
        controlled_employee_last_name=control.user_last_name,
        controlled_employee_birth_date=formatted_birth_date,
        controlled_employee_nationality=control.control_bulletin.get(
            "user_nationality"
        ),
        controlled_company_siren=control.control_bulletin.get("siren"),
        controlled_company_name=control.company_name,
        controlled_company_address=f"{control.control_bulletin.get('company_address')}",
        transport_type=control.control_bulletin.get("transport_type"),
        articles_nature=control.control_bulletin.get("articles_nature"),
        license_number=control.control_bulletin.get("license_number"),
        license_copy_number=control.control_bulletin.get(
            "license_copy_number"
        ),
        vehicle_registration_number=control.vehicle_registration_number,
        vehicle_registration_country=control.control_bulletin.get(
            "vehicle_registration_country"
        ),
        is_vehicle_immobilized=control.control_bulletin.get(
            "is_vehicle_immobilized"
        ),
        transport_from=control.control_bulletin.get("mission_address_begin"),
        transport_to=control.control_bulletin.get("mission_address_end"),
        observations=control.control_bulletin.get("observation"),
        business_types=business_types,
        controller_signature=controller_signature,
        controller_service=controller_service,
        vehicle_weight=printed_vehicle_weight_value,
        controller_email=controller_email,
        controller_address=controller_address,
        controller_phone=controller_phone,
    )


def _generate_part_two(control):

    infractions_by_date = {}
    custom_infractions_by_date = {}
    custom_infractions_metadata = {}

    controller_service = ""
    is_it = False
    if control.controller_user:
        controller = control.controller_user
        controller_service = _get_controller_service(controller)
        is_it = bool(controller._is_it())

    for idx_r, r in enumerate(control.reported_infractions):
        check_type = r.get("check_type")
        extra = r.get("extra")
        sanction_code = None
        if extra:
            sanction_code = extra.get("sanction_code", "")
        if not sanction_code:
            sanction_code = r.get("sanction", "")
        natinf = sanction_code.replace("NATINF ", "")

        date_str = r.get("date")
        date_obj = datetime.strptime(date_str, "%Y-%m-%d")
        formatted_date = date_obj.strftime("%d/%m/%y")

        # Handle custom infractions separately
        if check_type == CUSTOM_CHECK_TYPE:
            if natinf in custom_infractions_by_date:
                custom_infractions_by_date[natinf].append(formatted_date)
            else:
                custom_infractions_by_date[natinf] = [formatted_date]
                # Store metadata for this custom infraction
                custom_infractions_metadata[natinf] = {
                    "nature": "Infraction personnalisée",
                    "qualification": r.get("custom_label", ""),
                    "definition": r.get("custom_articles", "")
                    or r.get("custom_description", ""),
                }
        else:
            # Standard computed infraction
            if natinf in infractions_by_date:
                infractions_by_date[natinf].append(formatted_date)
            else:
                infractions_by_date[natinf] = [formatted_date]

    return generate_pdf_from_template(
        "control_bulletin_annexe.html",
        infractions_by_date=infractions_by_date,
        natinf_metadata=NATINF_METADATA,
        custom_infractions_by_date=custom_infractions_by_date,
        custom_infractions_metadata=custom_infractions_metadata,
        controller_service=controller_service,
        is_it=is_it,
    )
