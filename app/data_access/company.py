from datetime import date, datetime, timedelta, timezone

import graphene
from graphene.types.generic import GenericScalar
from flask import g
from sqlalchemy import and_, case, desc, func, or_
from sqlalchemy.orm import selectinload, joinedload

from app import db

from app.data_access.business import BusinessOutput
from app.data_access.company_certification import CompanyCertificationType
from app.data_access.employment import EmploymentOutput, OAuth2ClientOutput
from app.data_access.mission import MissionConnection
from app.data_access.regulation_computation import (
    CompanyAdminRegulationComputationsByUserAndDay,
)
from app.data_access.dashboard_summary import DashboardSummary
from app.data_access.regulatory_alerts_summary import (
    RegulatoryAlertsSummary,
)
from app.data_access.team import TeamOutput
from app.data_access.user import UserOutput
from app.domain.regulations_helper import resolve_variables
from app.models.regulation_check import RegulationCheck, RegulationCheckType
from app.data_access.work_day import WorkDayConnection
from app.domain.company import (
    check_company_has_no_activities,
    has_any_active_admin,
)
from app.domain.permissions import (
    company_admin,
    is_employed_by_company_over_period,
    has_any_employment_with_company_or_controller,
)
from app.domain.regulation_computations import (
    get_company_admin_regulation_computations,
)
from app.domain.dashboard_summary import get_dashboard_summary
from app.domain.regulatory_alerts_summary import get_regulatory_alerts_summary
from app.domain.work_days import WorkDayStatsOnly
from app.helpers.authentication import current_user
from app.helpers.authorization import (
    with_authorization_policy,
    controller_only,
)
from app.helpers.errors import AuthorizationError
from app.helpers.graphene_types import (
    BaseSQLAlchemyObjectType,
    TimeStamp,
    ShortMonth,
)
from app.helpers.pagination import to_connection, paginate_query
from app.helpers.time import to_datetime
from app.models import (
    Company,
    User,
    Mission,
    Activity,
)
from app.models.activity import ActivityType
from app.models.user import UserAccountStatus
from app.models.company_known_address import CompanyKnownAddressOutput
from app.models.employment import (
    Employment,
    EmploymentRequestValidationStatus,
)
from app.models.expenditure import ExpenditureType
from app.models.queries import query_company_missions, query_work_day_stats
from app.models.vehicle import VehicleOutput
from app.models.intelligent_notification import IntelligentNotificationSettings
from app.data_access.intelligent_notification import (
    IntelligentNotificationEventOutput,
)


class CompanySettings(graphene.ObjectType):
    allow_team_mode = graphene.Boolean(
        description="Indique si l'entreprise permet les saisies en mode équipe pour ses missions"
    )
    allow_transfers = graphene.Boolean(
        description="Indique si l'entreprise permet de saisir des temps de liaison"
    )
    require_kilometer_data = graphene.Boolean(
        description="Indique si l'entreprise exige les données kilométriques en début et fin de mission"
    )
    require_expenditures = graphene.Boolean(
        description="Indique si l'entreprise utilise le module Mobilic de saisie des frais."
    )
    require_support_activity = graphene.Boolean(
        description="Indique si l'entreprise établit une distinction entre conduite et accompagnement dans les activités."
    )
    require_mission_name = graphene.Boolean(
        description="Indique si un nom doit être saisi à la création de chaque mission."
    )
    allow_other_task = graphene.Boolean(
        description="Indique si l'entreprise permet de saisir des activités de type 'Autre tâche'"
    )
    other_task_label = graphene.String(
        description="Sous-titre de l'activité de type 'Autre tâche'"
    )
    allow_temporary_employees = graphene.Boolean(
        description="Indique si l'entreprise permet d'inviter des salariés temporaires avec une date de fin de rattachement"
    )
    intelligent_notifications_enabled = graphene.Boolean(
        description="Active le prototype local de rappels intelligents, désactivé par défaut"
    )
    intelligent_notifications_config = GenericScalar(
        description="Configuration expérimentale des rappels, sans seuil légal"
    )


class WeeklyThresholdsOutput(graphene.ObjectType):
    max_work_in_hours = graphene.Int(
        description="Durée maximale de travail hebdomadaire en heures"
    )
    min_rest_in_hours = graphene.Int(
        description="Durée minimale de repos hebdomadaire en heures"
    )
    max_worked_days = graphene.Int(
        description="Nombre maximal de jours travaillés par semaine"
    )


def compute_weekly_thresholds(business):
    from app.data_access.regulation_computation import (
        get_regulation_check_by_type,
    )

    defaults = WeeklyThresholdsOutput(
        max_work_in_hours=48, min_rest_in_hours=34, max_worked_days=6
    )
    if not business:
        return defaults
    work_check = get_regulation_check_by_type(
        RegulationCheckType.MAXIMUM_WORK_IN_CALENDAR_WEEK
    )
    rest_check = get_regulation_check_by_type(
        RegulationCheckType.MAXIMUM_WORKED_DAY_IN_WEEK
    )
    if not work_check or not rest_check:
        return defaults
    work_vars = resolve_variables(work_check.variables, business)
    rest_vars = resolve_variables(rest_check.variables, business)
    return WeeklyThresholdsOutput(
        max_work_in_hours=work_vars.get("MAXIMUM_WEEKLY_WORK_IN_HOURS", 48),
        min_rest_in_hours=rest_vars.get("MINIMUM_WEEKLY_BREAK_IN_HOURS", 34),
        max_worked_days=rest_vars.get("MAXIMUM_DAY_WORKED_BY_WEEK", 6),
    )


class CompanyOutput(BaseSQLAlchemyObjectType):
    class Meta:
        model = Company
        only_fields = (
            "id",
            "siren",
            "phone_number",
            "business",
            "has_ceased_activity",
            "number_workers",
        )

    id = graphene.Field(
        graphene.Int, required=True, description="Identifiant de l'entreprise"
    )
    siren = graphene.Field(
        graphene.String,
        required=False,
        description="Numéro SIREN de l'entreprise",
    )
    phone_number = graphene.Field(
        graphene.String,
        required=False,
        description="Numéro de téléphone de l'entreprise",
    )
    business = graphene.Field(
        lambda: BusinessOutput,
        description="Type d'activités effectuées par l'entreprise",
    )
    nb_workers = graphene.Field(
        graphene.Int,
        required=False,
        description="Nombre de salariés déclarés par l'entreprise",
    )
    weekly_thresholds = graphene.Field(
        WeeklyThresholdsOutput,
        description="Seuils réglementaires hebdomadaires résolus selon le type d'activité de l'entreprise",
    )
    name = graphene.Field(graphene.String, description="Nom de l'entreprise")
    legal_name = graphene.Field(
        graphene.String, description="Nom légal de l'entreprise"
    )
    users = graphene.List(
        lambda: UserOutput,
        description="Liste des utilisateurs rattachés à l'entreprise",
        from_date=graphene.Date(
            required=False,
            description="Début de la période pendant laquelle le salarié doit être actif.",
        ),
        to_date=graphene.Date(
            required=False,
            description="Fin de la période pendant laquelle le salarié doit être actif.",
        ),
    )
    current_users = graphene.List(
        lambda: UserOutput,
        description="Liste des utilisateurs avec un rattachement actif à l'entreprise",
    )
    work_days = graphene.Field(
        lambda: WorkDayConnection,
        description="Regroupement des missions et activités par journée calendaire",
        from_date=graphene.Date(
            required=False, description="Date de début de l'historique"
        ),
        until_date=graphene.Date(
            required=False, description="Date de fin de l'historique"
        ),
        first=graphene.Int(
            required=False,
            description="Nombre maximal de journées de travail retournées, par ordre de récence.",
        ),
        after=graphene.String(
            required=False,
            description="Curseur de connection GraphQL, utilisé pour la pagination",
        ),
        user_ids=graphene.List(
            lambda: graphene.Int, description="Identifiants des utilisateurs"
        ),
    )
    missions = graphene.Field(
        MissionConnection,
        description="Liste des missions de l'entreprise",
        from_time=TimeStamp(
            required=False, description="Horodatage de début de l'historique"
        ),
        until_time=TimeStamp(
            required=False, description="Horodatage de fin de l'historique"
        ),
        after=graphene.String(
            required=False,
            description="Curseur de connection, utilisé pour la pagination.",
        ),
        first=graphene.Int(
            required=False,
            description="Nombre maximal de missions retournées, par ordre de récence.",
        ),
        only_ended_missions=graphene.Boolean(
            required=False,
            description="Ne retourne que les missions qui sont terminées par tous leurs utilisateurs.",
        ),
    )
    missions_deleted = graphene.Field(
        MissionConnection,
        first=graphene.Int(
            required=False,
            description="Nombre maximal de missions retournées, par ordre de récence.",
        ),
        from_time=TimeStamp(
            required=False,
            description="Ne retourne que les missions dont l'activité chevauche cet horodatage de début.",
        ),
        until_time=TimeStamp(
            required=False,
            description="Ne retourne que les missions dont l'activité chevauche cet horodatage de fin.",
        ),
        description="Liste des missions supprimées de l'entreprise",
    )
    vehicles = graphene.List(
        VehicleOutput, description="Liste des véhicules de l'entreprise"
    )
    employments = graphene.List(
        EmploymentOutput,
        latest_per_user=graphene.Boolean(
            default_value=False,
            description="Si true, retourne uniquement le dernier rattachement par salarié",
        ),
        user_ids=graphene.List(
            graphene.Int,
            required=False,
            description="Si renseigné, restreint le résultat aux rattachements de ces salariés",
        ),
        description="Liste des rattachements validés ou en cours de validation de l'entreprise. Inclut également les rattachements qui ne sont plus actifs",
    )
    known_addresses = graphene.List(
        CompanyKnownAddressOutput,
        description="Liste des lieux enregistrés de l'entreprise",
    )
    settings = graphene.Field(
        CompanySettings, description="Paramètres de saisie"
    )
    preventive_alerts = graphene.List(
        IntelligentNotificationEventOutput,
        description="Événements de rappels expérimentaux visibles par le gestionnaire",
    )
    sirets = graphene.List(
        graphene.String,
        description="Liste des SIRETS des établissements regroupés dans cette entreprise",
    )
    teams = graphene.List(
        TeamOutput,
        description="Liste des équipes d'une entreprise",
    )
    authorized_clients = graphene.List(OAuth2ClientOutput)
    has_no_activity = graphene.Boolean(
        description="Indique que l'entreprise n'a jamais eu d'activité enregistrée"
    )
    current_admins = graphene.List(
        lambda: UserOutput,
        description="Liste des gestionnaires actuellement rattachés à l'entreprise",
    )
    has_no_active_admins = graphene.Boolean(
        description="Indique si l'entreprise n'a aucun gestionnaire ayant accepté les CGU"
    )
    current_company_certification = graphene.Field(
        CompanyCertificationType,
        description="Informations relatives au certificat en cours pour l'entreprise",
    )
    dashboard_summary = graphene.Field(
        DashboardSummary,
        description="Synthèse des indicateurs du tableau de bord gestionnaire",
    )
    regulatory_alerts_recap = graphene.Field(
        RegulatoryAlertsSummary,
        description="Résumé des alertes règlementaires au cours d'un mois donné",
        month=ShortMonth(required=True),
        unique_user_id=graphene.Int(
            required=False,
            description="Identifiant d'un des salariés de l'entreprise",
        ),
        team_id=graphene.Int(
            required=False, description="Identifiant du groupe sélectionné"
        ),
        from_date=graphene.Date(
            required=False,
            description="Restreint la fenêtre à partir de cette date incluse (override `month` quand combiné à `toDate`). Évite l'over-fetch d'un mois entier quand seule la semaine est nécessaire.",
        ),
        to_date=graphene.Date(
            required=False,
            description="Restreint la fenêtre jusqu'à cette date exclue (override `month` quand combiné à `fromDate`).",
        ),
    )
    admin_regulation_computations_by_user_and_by_day = graphene.List(
        lambda: CompanyAdminRegulationComputationsByUserAndDay,
        from_date=graphene.Date(
            required=False,
            description="Date de début de l'historique des alertes",
        ),
        to_date=graphene.Date(
            required=False,
            description="Date de fin de l'historique des alertes",
        ),
        description="Résultats de calcul de seuils règlementaires groupés par jour",
        user_ids=graphene.List(
            lambda: graphene.Int, description="Identifiants des utilisateurs"
        ),
    )

    def resolve_name(self, info):
        return self.name

    def resolve_nb_workers(self, info):
        return self.number_workers

    def resolve_weekly_thresholds(self, info):
        return compute_weekly_thresholds(self.business)

    @with_authorization_policy(
        is_employed_by_company_over_period,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'teams' of company object.",
    )
    def resolve_teams(self, info):
        return self.teams

    @with_authorization_policy(
        is_employed_by_company_over_period,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'users' of company object.",
    )
    def resolve_users(self, info, from_date=None, to_date=None):
        info.context.company_ids_scope = [self.id]
        return g.dataloaders["users"].load_many(
            self.users_ids_between(from_date, to_date)
        )

    @with_authorization_policy(
        is_employed_by_company_over_period,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'current_users' of company object.",
    )
    def resolve_current_users(self, info):
        info.context.company_ids_scope = [self.id]
        return g.dataloaders["users"].load_many(
            self.users_ids_between(start=date.today(), end=date.today())
        )

    @with_authorization_policy(
        has_any_employment_with_company_or_controller,
        get_target_from_args=lambda self, info: self,
        error_message="Forbidden access to field 'vehicles' of company object.",
    )
    def resolve_vehicles(self, info):
        vehicles = g.dataloaders["vehicles_in_company"].load(self.id)
        return vehicles.then(
            lambda vehicles: [v for v in vehicles if not v.is_terminated]
        )

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'employments' of company object. Actor must be company admin.",
    )
    def resolve_employments(self, info, latest_per_user=False, user_ids=None):
        base_filters = [
            Employment.company_id == self.id,
            ~Employment.is_dismissed,
            Employment.validation_status
            != EmploymentRequestValidationStatus.REJECTED,
            ~Employment.user.has(User.status == UserAccountStatus.ANONYMIZED),
        ]
        if user_ids:
            base_filters.append(Employment.user_id.in_(user_ids))

        if not latest_per_user:
            return (
                Employment.query.options(selectinload(Employment.user))
                .filter(*base_filters)
                .all()
            )

        # Employments attached to a known user: keep only the most
        # recent row per worker.
        per_user = (
            Employment.query.options(joinedload(Employment.user))
            .filter(*base_filters, Employment.user_id.isnot(None))
            .order_by(
                Employment.user_id,
                case([(Employment.end_date.is_(None), 0)], else_=1),
                Employment.start_date.desc(),
                Employment.id.desc(),
            )
            .distinct(Employment.user_id)
            .all()
        )
        # Invitations not yet attached to a Mobilic user: every row is
        # a distinct invitation, no deduplication needed.
        unattached = (
            Employment.query.options(joinedload(Employment.user))
            .filter(*base_filters, Employment.user_id.is_(None))
            .all()
            if not user_ids
            else []
        )
        return per_user + unattached

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'missions' of company object. Actor must be company admin.",
    )
    def resolve_missions(
        self,
        info,
        from_time=None,
        until_time=None,
        only_ended_missions=False,
        first=None,
        after=None,
    ):
        return query_company_missions(
            [self.id],
            start_time=from_time,
            end_time=until_time,
            first=first,
            after=after,
            only_ended_missions=only_ended_missions,
        )

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'missions' of company object. Actor must be a company admin.",
    )
    def resolve_missions_deleted(
        self, info, first=None, from_time=None, until_time=None
    ):
        deleted_missions_query = (
            Mission.query.filter(
                Mission.company_id == self.id,
            )
            .join(Activity, Activity.mission_id == Mission.id)
            .group_by(Mission.id)
            .having(func.every(Activity.dismissed_at.isnot(None)))
        )
        # Keep only missions whose activity span overlaps the requested window.
        if from_time is not None:
            deleted_missions_query = deleted_missions_query.having(
                func.max(func.coalesce(Activity.end_time, Activity.start_time))
                >= from_time
            )
        if until_time is not None:
            deleted_missions_query = deleted_missions_query.having(
                func.min(Activity.start_time) <= until_time
            )
        deleted_missions_query = deleted_missions_query.order_by(
            Mission.creation_time.desc()
        )
        if first is not None:
            deleted_missions_query = deleted_missions_query.limit(first + 1)
        deleted_missions = deleted_missions_query.all()

        return to_connection(
            deleted_missions,
            connection_cls=MissionConnection,
            has_next_page=False,
            get_cursor=lambda mission: str(mission.id),
            first=first,
        )

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'workDays' of company object. Actor must be company admin.",
    )
    def resolve_work_days(
        self,
        info,
        from_date=None,
        until_date=None,
        first=None,
        after=None,
        user_ids=None,
    ):
        # There are two ways to build the work days :
        # - Either retrieve all objects at the finest level from the DB and compute aggregates on them, which is rather costly
        # - Have the DB compute the aggregates and return them directly, which is the go-to approach if the low level items are not required
        # if set(get_children_field_names(info)) & {"activities", "missions"}:
        #     missions = query_company_missions(
        #         [self.id],
        #         start_time=from_date,
        #         end_time=until_date,
        #         limit=limit,
        #     )
        #
        #     user_to_missions = defaultdict(set)
        #     for mission in missions:
        #         for activity in mission.activities:
        #             user_to_missions[activity.user].add(mission)
        #
        #     work_days = sorted(
        #         [
        #             work_day
        #             for user, missions in user_to_missions.items()
        #             for work_day in group_user_missions_by_day(
        #                 user, missions, from_date, until_date
        #             )
        #         ],
        #         key=lambda wd: wd.day,
        #     )
        #     return work_days[-limit:] if limit else work_days

        # Efficient approach. query_work_day_stats returns an unexecuted,
        # already-aggregated subquery (one row per user/day). The business
        # filter (drop empty days) is applied here, in SQL, BEFORE pagination
        # - so has_next_page and the returned edges are always derived from
        # the exact same final row set and can never diverge
        work_days_query = query_work_day_stats(
            self.id,
            start_date=from_date,
            end_date=until_date,
            after=after,
            user_ids=user_ids,
        )
        query = db.session.query(work_days_query).filter(
            work_days_query.c.service_duration > 0
        )

        def cursor_to_filter(cursor_string):
            day_str, user_id_str = cursor_string.split(",")
            cursor_day = datetime.fromisoformat(day_str).date()
            cursor_user_id = int(user_id_str)
            return or_(
                work_days_query.c.day < cursor_day,
                and_(
                    work_days_query.c.day == cursor_day,
                    work_days_query.c.user_id < cursor_user_id,
                ),
            )

        # Cap an explicit `first` at 200; leave it unset (meaning
        # "everything") if the caller didn't ask for pagination.
        if first is not None:
            first = min(first, 200)

        edges_raw, page_info = paginate_query(
            query,
            item_to_cursor=lambda row: f"{to_datetime(row.day)},{row.user_id}",
            cursor_to_filter=cursor_to_filter,
            orders=(
                desc(work_days_query.c.day),
                desc(work_days_query.c.user_id),
            ),
            after=after,
            first=first,
        )

        rows = [edge["node"] for edge in edges_raw]
        page_user_ids = {row.user_id for row in rows}
        users = User.query.filter(User.id.in_(page_user_ids))
        users = {user.id: user for user in users}

        edges = [
            WorkDayConnection.Edge(
                node=WorkDayStatsOnly(
                    day=row.day,
                    user=users[row.user_id],
                    start_time=row.start_time,
                    last_activity_start_time=row.last_activity_start_time,
                    end_time=row.end_time,
                    is_running=row.is_running,
                    service_duration=row.service_duration,
                    total_work_duration=row.total_work_duration,
                    activity_timers={
                        a_type: getattr(row, f"{a_type.value}_duration")
                        for a_type in ActivityType
                    },
                    expenditures={
                        e_type: getattr(row, f"n_{e_type.value}_expenditures")
                        for e_type in ExpenditureType
                    },
                    mission_names={mn[0]: mn[1] for mn in row.mission_names},
                ),
                cursor=edge["cursor"],
            )
            for row, edge in zip(rows, edges_raw)
        ]
        return WorkDayConnection(edges=edges, page_info=page_info)

    @with_authorization_policy(
        has_any_employment_with_company_or_controller,
        get_target_from_args=lambda self, info: self,
        error_message="Forbidden access to field 'knownAddresses' of company object.",
    )
    def resolve_known_addresses(self, info):
        return [a for a in self.known_addresses if not a.is_dismissed]

    def resolve_settings(self, info):
        intelligent_settings = IntelligentNotificationSettings.query.filter_by(
            company_id=self.id
        ).one_or_none()
        return CompanySettings(
            **{
                k: getattr(self, k)
                for k in CompanySettings._meta.fields.keys()
                if hasattr(self, k)
            },
            intelligent_notifications_enabled=(
                intelligent_settings.enabled if intelligent_settings else False
            ),
            intelligent_notifications_config=(
                intelligent_settings.config if intelligent_settings else None
            ),
        )

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info: self,
        error_message="Forbidden access to preventive alerts.",
    )
    def resolve_preventive_alerts(self, info):
        from app.models.intelligent_notification import (
            IntelligentNotificationEvent,
        )
        from app.services.intelligent_notifications import (
            REMINDER_RETENTION_DAYS,
            get_intelligent_settings,
        )

        enabled, config = get_intelligent_settings(self.id)
        if not enabled or not config["manager_alerts_enabled"]:
            return []
        return (
            IntelligentNotificationEvent.query.filter_by(
                company_id=self.id, user_id=current_user.id
            )
            .filter(
                IntelligentNotificationEvent.kind.in_(
                    (
                        "manager_service_start_escalation",
                        "manager_break_escalation",
                        "manager_service_end_escalation",
                    )
                ),
                IntelligentNotificationEvent.status.in_(
                    ("sent", "delivery_unavailable")
                ),
                IntelligentNotificationEvent.scheduled_for
                >= (
                    datetime.now(timezone.utc)
                    - timedelta(days=REMINDER_RETENTION_DAYS)
                ),
            )
            .order_by(IntelligentNotificationEvent.scheduled_for.desc())
            .limit(100)
            .all()
        )

    def resolve_sirets(self, info):
        return (
            [
                f"{self.siren}{str(short_siret).zfill(5)}"
                for short_siret in self.short_sirets
            ]
            if self.short_sirets
            else ""
        )

    def resolve_authorized_clients(self, info):
        return self.retrieve_authorized_clients

    def resolve_has_no_activity(self, info):
        return check_company_has_no_activities(self.id)

    @with_authorization_policy(
        controller_only,
        get_target_from_args=lambda self, info: self,
        error_message="Forbidden access to field 'currentAdmins' of company object.",
    )
    def resolve_current_admins(self, info):
        return self.get_admins(date.today(), None)

    def resolve_has_no_active_admins(self, info):
        return not has_any_active_admin(self)

    def resolve_current_company_certification(self, info):
        return CompanyCertificationType.from_company_id(self.id)

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'dashboardSummary' of company object. Actor must be company admin.",
    )
    def resolve_dashboard_summary(self, info):
        return get_dashboard_summary(
            self.id,
            user_timezone=current_user.timezone,
            actor_user_id=current_user.id,
        )

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'resolve_regulatory_alerts_recap' of company object. Actor must be company admin.",
    )
    def resolve_regulatory_alerts_recap(
        self,
        info,
        month,
        unique_user_id=None,
        team_id=None,
        from_date=None,
        to_date=None,
    ):
        # Pull user_ids directly from Employment rows: avoids the N+1 on
        # User triggered by `self.users` / `self.active_users_in_team`,
        # which dereferences `e.user` for every active employment.
        today = date.today()
        active_employments = self.active_employments_at(today)
        if team_id:
            active_employments = [
                e for e in active_employments if e.team_id == team_id
            ]
        company_user_ids = [
            e.user_id for e in active_employments if e.user_id is not None
        ]

        if unique_user_id and unique_user_id not in company_user_ids:
            raise AuthorizationError(
                f"Employee is not part of the {'team' if team_id else 'company'}"
            )

        user_ids = [unique_user_id] if unique_user_id else company_user_ids

        return get_regulatory_alerts_summary(
            month=month,
            user_ids=user_ids,
            company_id=self.id,
            from_date=from_date,
            to_date=to_date,
        )

    @with_authorization_policy(
        company_admin,
        get_target_from_args=lambda self, info, **kwargs: self,
        error_message="Forbidden access to field 'adminRegulationComputationsByUserAndByDay' of company object. Actor must be company admin.",
    )
    def resolve_admin_regulation_computations_by_user_and_by_day(
        self, info, from_date=None, to_date=None, user_ids=None
    ):
        company_user_ids = [u.id for u in self.users]
        if user_ids:
            user_ids_set = set(user_ids)
            company_user_ids = [
                u_id for u_id in company_user_ids if u_id in user_ids_set
            ]

        return get_company_admin_regulation_computations(
            user_ids=company_user_ids, from_date=from_date, to_date=to_date
        )
