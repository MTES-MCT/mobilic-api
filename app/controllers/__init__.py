from app.controllers.contacts import *
import graphene

from app.controllers.certificate import (
    SnoozeCertificateInfo,
    AddScenarioTestingResult,
)
from app.controllers.holiday import LogHoliday
from app.controllers.user_survey_actions import CreateSurveyAction
from app.controllers.activity import BulkActivity as BulkActivityQuery
from app.controllers.activity import (
    CancelActivity,
    EditActivity,
    LogActivity,
    DisputeActivity,
    CancelDispute,
)
from app.controllers.authentication import (
    LoginMutation,
    RefreshMutation,
    LogoutMutation,
    ValidateTOTPLogin,
)
from app.controllers.comment import CancelComment, LogComment
from app.controllers.company import (
    CompaniesSignUp,
    CompanySignUp,
    EditCompanySettings,
    CompanySoftwareRegistration,
    UpdateCompanyDetails,
    NonPublicQuery,
    InviteCompanies,
)
from app.controllers.company import Query as CompanyQuery
from app.controllers.control import AddControlNote, UpdateControlTime
from app.controllers.third_party_company import (
    DismissCompanyToken,
    GenerateCompanyToken,
)
from app.controllers.third_party_employment import (
    Query as ThirdPartyEmploymentProtectedQuery,
    GenerateEmploymentToken,
    DismissEmploymentToken,
    PrivateQuery as ThirdPartyEmploymentPrivateQuery,
)
from app.controllers.controller import (
    AgentConnectLogin,
    ControllerScanCode,
    ControllerSaveControlBulletin,
    ControllerChangeGrecoId,
    ControllerSaveReportedInfractions,
    ControllerSelectOrganizationalUnitContact,
    ControllerUpdateDeliveryStatus,
)
from app.controllers.controller import Query as ControllerUserQuery
from app.controllers.control_location import Query as ControlLocationQuery
from app.controllers.employment import (
    BatchTerminateEmployments,
    CancelEmployment,
    ChangeEmployeeRole,
    ChangeEmployeeTeam,
    CreateEmployment,
    CreateWorkerEmploymentsFromEmails,
    GetInvitation,
    ReattachEmployment,
    RedeemInvitation,
    RejectEmployment,
    TerminateEmployment,
    UpdateTemporaryEndDate,
    ValidateEmployment,
    SyncThirdPartyEmployees,
    UpdateHideEmail,
    ChangeEmployeeBusinessType,
    SnoozeNbWorkerInfo,
    SendInvitationsReminders,
    RequestDetachment,
)
from app.controllers.expenditure import CancelExpenditure, LogExpenditure
from app.controllers.location_entry import (
    CreateCompanyKnownAddress,
    EditCompanyKnownAddress,
    LogMissionLocation,
    RegisterKilometerAtLocation,
    TerminateCompanyKnownAddress,
)
from app.controllers.mission import (
    CancelMission,
    ChangeMissionName,
    CreateMission,
    EndMission,
)
from app.controllers.mission import Query as MissionQuery
from app.controllers.mission import UpdateMissionVehicle, ValidateMission
from app.controllers.impersonation import (
    Query as ImpersonationQuery,
    StartImpersonation,
    StopImpersonation,
)
from app.controllers.push_subscription import (
    SavePushSubscription,
    DeletePushSubscription,
)
from app.controllers.notification_campaign import (
    CreateNotificationCampaign,
    CancelNotificationCampaign,
    UpdatePushBannerText,
    UpdateGlobalBanner,
    Query as NotificationCampaignQuery,
)
from app.controllers.technical_incident import (
    TechnicalIncidents,
    Query as TechnicalIncidentQuery,
)
from app.controllers.user import (
    ActivateEmail,
    ChangeEmail,
    ChangeName,
    ChangePhoneNumber,
    ChangeTimezone,
    ChangeGender,
    ConfirmFranceConnectEmail,
    DisableWarning,
    ResetPushOptInBanner,
    FranceConnectLogin,
    ResetPasswordConnected,
    SetupTOTP,
    VerifyTOTP,
)
from app.controllers.user import Query as UserQuery
from app.controllers.user import (
    RequestPasswordReset,
    ResendActivationEmail,
    ResetPassword,
    UserSignUp,
)
from app.controllers.user_read import Query as UserReadTokenQuery
from app.controllers.oauth_token import (
    Query as UserOAuthTokenQuery,
    CreateOauthToken,
    RevokeOauthToken,
)
from app.controllers.oauth_client import Query as OAuthClientQuery
from app.controllers.team import CreateTeam, DeleteTeam, UpdateTeam
from app.controllers.vehicle import (
    CreateVehicle,
    EditVehicle,
    TerminateVehicle,
)
from app.data_access.user_agreement import AcceptCgu, RejectCgu
from app.helpers.authentication import CheckQuery
from app.models.address import AddressOutput
from app.controllers.notification import MarkNotificationsAsRead
from app.controllers.control_bulletin import SendControlBulletinEmail


class Activities(graphene.ObjectType):
    """
    Enregistrement des activités et frais de la journée de travail
    """

    create_mission = CreateMission.Field()
    log_activity = LogActivity.Field()
    log_expenditure = LogExpenditure.Field()
    cancel_expenditure = CancelExpenditure.Field()
    end_mission = EndMission.Field()
    validate_mission = ValidateMission.Field()
    log_comment = LogComment.Field()
    cancel_comment = CancelComment.Field()
    cancel_activity = CancelActivity.Field()
    edit_activity = EditActivity.Field()
    log_location = LogMissionLocation.Field()
    update_mission_vehicle = UpdateMissionVehicle.Field()
    change_mission_name = ChangeMissionName.Field()
    cancel_mission = CancelMission.Field()
    register_kilometer_at_location = RegisterKilometerAtLocation.Field()
    log_holiday = LogHoliday.Field()
    dispute_activity = DisputeActivity.Field()
    cancel_dispute = CancelDispute.Field()


class SignUp(graphene.ObjectType):
    """
    Création de compte
    """

    user = UserSignUp.Field()
    confirm_fc_email = ConfirmFranceConnectEmail.Field()
    activate_email = ActivateEmail.Field()
    company = CompanySignUp.Field()
    companies = CompaniesSignUp.Field()
    redeem_invite = RedeemInvitation.Field()


class ProtectedCompanies(graphene.ObjectType):
    softwareRegistration = CompanySoftwareRegistration.Field()
    syncEmployment = SyncThirdPartyEmployees.Field()


class PrivateAuth(graphene.ObjectType):
    france_connect_login = FranceConnectLogin.Field()
    agent_connect_login = AgentConnectLogin.Field()


class Account(graphene.ObjectType):
    change_email = ChangeEmail.Field()
    change_name = ChangeName.Field()
    change_phone_number = ChangePhoneNumber.Field()
    change_timezone = ChangeTimezone.Field()
    change_gender = ChangeGender.Field()
    reset_password = ResetPassword.Field()
    reset_password_connected = ResetPasswordConnected.Field()
    request_reset_password = RequestPasswordReset.Field()
    resend_activation_email = ResendActivationEmail.Field()
    disable_warning = DisableWarning.Field()
    reset_push_opt_in_banner = ResetPushOptInBanner.Field()
    accept_cgu = AcceptCgu.Field()
    reject_cgu = RejectCgu.Field()
    mark_notifications_as_read = MarkNotificationsAsRead.Field()
    setup_totp = SetupTOTP.Field()
    verify_totp = VerifyTOTP.Field()
    start_impersonation = StartImpersonation.Field()
    stop_impersonation = StopImpersonation.Field()
    save_push_subscription = SavePushSubscription.Field()
    delete_push_subscription = DeletePushSubscription.Field()


class NotificationCampaigns(graphene.ObjectType):
    create_notification_campaign = CreateNotificationCampaign.Field()
    cancel_notification_campaign = CancelNotificationCampaign.Field()
    update_push_banner_text = UpdatePushBannerText.Field()
    update_global_banner = UpdateGlobalBanner.Field()


class Employments(graphene.ObjectType):
    """
    Rattachement des utilisateurs à des entreprises
    """

    create_employment = CreateEmployment.Field()
    validate_employment = ValidateEmployment.Field()
    reject_employment = RejectEmployment.Field()
    terminate_employment = TerminateEmployment.Field()
    update_temporary_end_date = UpdateTemporaryEndDate.Field()
    batch_terminate_employments = BatchTerminateEmployments.Field()
    cancel_employment = CancelEmployment.Field()
    reattach_employment = ReattachEmployment.Field()
    send_invitations_reminders = SendInvitationsReminders.Field()
    batch_create_worker_employments = CreateWorkerEmploymentsFromEmails.Field()
    change_employee_role = ChangeEmployeeRole.Field()
    change_employee_business_type = ChangeEmployeeBusinessType.Field()
    change_employee_team = ChangeEmployeeTeam.Field()
    update_hide_email = UpdateHideEmail.Field()
    request_detachment = RequestDetachment.Field()


class Vehicles(graphene.ObjectType):
    """
    Gestion des informations de l'entreprise
    """

    create_vehicle = CreateVehicle.Field()
    edit_vehicle = EditVehicle.Field()
    terminate_vehicle = TerminateVehicle.Field()


class Teams(graphene.ObjectType):
    """
    Gestion des équipes de l'entreprise
    """

    create_team = CreateTeam.Field()
    delete_team = DeleteTeam.Field()
    update_team = UpdateTeam.Field()


class Locations(graphene.ObjectType):
    create_known_address = CreateCompanyKnownAddress.Field()
    edit_known_address = EditCompanyKnownAddress.Field()
    terminate_known_address = TerminateCompanyKnownAddress.Field()


class Auth(graphene.ObjectType):
    """
    Authentification
    """

    login = LoginMutation.Field()
    validate_totp_login = ValidateTOTPLogin.Field()
    refresh = RefreshMutation.Field()
    logout = LogoutMutation.Field()


class Mutations(graphene.ObjectType):
    """
    Entrée de nouvelles informations dans le système
    """

    auth = graphene.Field(Auth, resolver=lambda root, info: Auth())
    activities = graphene.Field(
        Activities, resolver=lambda root, info: Activities()
    )
    employments = graphene.Field(
        Employments, resolver=lambda root, info: Employments()
    )
    teams = graphene.Field(Teams, resolver=lambda root, info: Teams())
    update_company_details = UpdateCompanyDetails.Field()


class ProtectedMutations(graphene.ObjectType):
    company = graphene.Field(
        ProtectedCompanies, resolver=lambda root, info: ProtectedCompanies()
    )


class PrivateMutations(graphene.ObjectType):
    auth = graphene.Field(
        PrivateAuth, resolver=lambda root, info: PrivateAuth()
    )
    account = graphene.Field(Account, resolver=lambda root, info: Account())
    sign_up = graphene.Field(SignUp, resolver=lambda root, info: SignUp())
    vehicles = graphene.Field(Vehicles, resolver=lambda root, info: Vehicles())
    locations = graphene.Field(
        Locations, resolver=lambda root, info: Locations()
    )
    edit_company_settings = EditCompanySettings.Field()
    invite_companies = InviteCompanies.Field()

    controller_scan_code = ControllerScanCode.Field()
    controller_save_control_bulletin = ControllerSaveControlBulletin.Field()
    controller_save_reported_infractions = (
        ControllerSaveReportedInfractions.Field()
    )
    controller_update_delivery_status = ControllerUpdateDeliveryStatus.Field()
    controller_add_control_note = AddControlNote.Field()
    controller_update_control_time = UpdateControlTime.Field()
    controller_change_greco_id = ControllerChangeGrecoId.Field()
    controller_select_organizational_unit_contact = (
        ControllerSelectOrganizationalUnitContact.Field()
    )

    generate_employment_token = GenerateEmploymentToken.Field()

    create_oauth_token = CreateOauthToken.Field()
    revoke_oauth_token = RevokeOauthToken.Field()

    dismiss_employment_token = DismissEmploymentToken.Field()
    dismiss_company_token = DismissCompanyToken.Field()
    generate_company_token = GenerateCompanyToken.Field()
    snooze_certificate_info = SnoozeCertificateInfo.Field()
    snooze_nb_worker_info = SnoozeNbWorkerInfo.Field()
    add_scenario_testing_result = AddScenarioTestingResult.Field()
    create_survey_action = CreateSurveyAction.Field()
    send_control_bulletin_email = SendControlBulletinEmail.Field()

    notification_campaigns = graphene.Field(
        NotificationCampaigns,
        resolver=lambda root, info: NotificationCampaigns(),
    )

    technical_incidents = graphene.Field(
        TechnicalIncidents,
        resolver=lambda root, info: TechnicalIncidents(),
    )


class Queries(
    UserQuery,
    CheckQuery,
    CompanyQuery,
    MissionQuery,
    BulkActivityQuery,
    graphene.ObjectType,
):
    """
    Requêtes de consultation qui ne modifient pas l'état du système
    """

    pass


class ProtectedQueries(
    ThirdPartyEmploymentProtectedQuery,
):
    pass


class PrivateQueries(
    NonPublicQuery,
    GetInvitation,
    UserReadTokenQuery,
    ImpersonationQuery,
    UserOAuthTokenQuery,
    OAuthClientQuery,
    ControllerUserQuery,
    ThirdPartyEmploymentPrivateQuery,
    ControlLocationQuery,
    NotificationCampaignQuery,
    TechnicalIncidentQuery,
    graphene.ObjectType,
):
    pass


graphql_schema = graphene.Schema(
    query=Queries, mutation=Mutations, types=[AddressOutput]
)

private_graphql_schema = graphene.Schema(
    query=PrivateQueries, mutation=PrivateMutations, types=[AddressOutput]
)

protected_graphql_schema = graphene.Schema(
    query=ProtectedQueries, mutation=ProtectedMutations
)
