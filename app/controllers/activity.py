import logging
from datetime import datetime, timezone


import graphene

logger = logging.getLogger(__name__)
from graphene.types.generic import GenericScalar
from sqlalchemy.orm import selectinload

from app import db
from app.controllers.utils import atomic_transaction, Void
from app.data_access.activity import ActivityOutput
from app.domain.dashboard_summary import invalidate_pending_validations_cache
from app.domain.log_activities import (
    log_activity,
    check_past_registration_motif,
)
from app.domain.mission_auto_validation import create_mission_auto_validation
from app.jobs.break_alert import schedule_break_alert_if_needed
from app.domain.permissions import (
    check_actor_can_write_on_mission_over_period,
    check_actor_can_edit_activity,
    check_actor_can_log_without_mission_validation,
    company_admin,
)

from app.helpers.authentication import current_user, AuthenticatedMutation
from app.helpers.authorization import (
    with_authorization_policy,
    active,
)
from app.helpers.errors import (
    AuthorizationError,
    ResourceAlreadyDismissedError,
    InvalidParamsError,
)
from app.helpers.graphene_types import (
    graphene_enum_type,
    TimeStamp,
)
from app.models import User, Mission, MissionAutoValidation
from app.models.activity import Activity, ActivityType


class ActivityLogInput:
    type = graphene.Argument(
        graphene_enum_type(ActivityType),
        required=True,
        description="Nature de l'activité",
    )
    mission_id = graphene.Int(
        required=True,
        description="Identifiant de la mission pour laquelle la nouvelle activité est réalisée",
    )
    user_id = graphene.Int(
        required=False,
        description="Optionnel, identifiant du travailleur concerné par l'activité. Par défaut c'est l'auteur de l'opération.",
    )
    context = GenericScalar(
        required=False,
        description="Un dictionnaire de données additionnelles. Champ libre.",
    )
    start_time = graphene.Argument(
        TimeStamp,
        required=True,
        description="Horodatage du début de l'activité.",
    )
    end_time = graphene.Argument(
        TimeStamp,
        required=False,
        description="Optionnel, horodatage de fin de l'activité. Ne peut être passé que si le mode tachygraphe est désactivé (`switch=False`)",
    )
    creation_time = graphene.Argument(
        TimeStamp,
        required=False,
        description="Optionnel, date de saisie de l'activité",
    )
    switch = graphene.Argument(
        graphene.Boolean,
        required=False,
        description="Optionnel, 'mode tachygraphe'. Dans ce mode l'enregistrement de la nouvelle activité met fin à l'activité en cours. Si l'option n'est pas activée et qu'il existe déjà une activité en cours l'enregistrement déclenchera une erreur. L'option ne peut être activée en même temps qu'une date de fin est spécifiée. Par défaut l'option est activée.",
    )


def log_activity_(input):
    switch_mode = input.get("switch", True)
    if switch_mode and input.get("end_time"):
        raise InvalidParamsError(
            "Specifying an end time is not authorized in switch mode"
        )

    reception_time = datetime.now()
    mission_id = input.get("mission_id")
    mission = Mission.query.options(selectinload(Mission.activities)).get(
        mission_id
    )
    user = current_user
    user_id = input.get("user_id")
    if user_id:
        user = User.query.get(user_id)

    check_past_registration_motif(
        submitter=current_user,
        user=user,
        mission=mission,
        reception_time=reception_time,
        creation_time=input.get("creation_time"),
        written_times=[input["start_time"], input.get("end_time")],
        context=input.get("context"),
    )

    user_has_activity = mission.has_activity_for_user(user=user)
    if not user_has_activity:
        create_mission_auto_validation(
            for_user=user, mission=mission, reception_time=reception_time
        )

    activity = log_activity(
        submitter=current_user,
        user=user,
        mission=mission,
        type=input["type"],
        switch_mode=switch_mode,
        reception_time=reception_time,
        start_time=input["start_time"],
        end_time=input.get("end_time"),
        context=input.get("context"),
        creation_time=input.get("creation_time"),
    )

    try:
        schedule_break_alert_if_needed(user.id, activity, reception_time)
    except Exception:
        logger.warning("Failed to schedule break alert")

    return activity


class LogActivity(AuthenticatedMutation):
    """
    Enregistrement d'une nouvelle activité.

    Retourne l'activité nouvellement créée.
    """

    Arguments = ActivityLogInput

    Output = ActivityOutput

    @classmethod
    @with_authorization_policy(active)
    @with_authorization_policy(
        check_actor_can_log_without_mission_validation,
        get_target_from_args=lambda *args, **kwargs: {
            "mission": Mission.query.options(
                selectinload(Mission.activities)
            ).get(kwargs["mission_id"]),
            "user": (
                User.query.get(kwargs["user_id"])
                if "user_id" in kwargs
                else None
            ),
        },
        error_message="Actor is not authorized to log in the mission",
    )
    def mutate(cls, _, info, **activity_input):
        with atomic_transaction(commit_at_end=True):
            return log_activity_(input=activity_input)


class ActivityEditInput:
    activity_id = graphene.Argument(
        graphene.Int,
        required=True,
        description="Identifiant de l'activité à modifier.",
    )
    start_time = TimeStamp(
        required=False,
        description="Dans le cas d'une modification de l'heure de début, nouvel horodatage de début de l'activité",
    )
    end_time = TimeStamp(
        required=False,
        description="Dans le cas d'une modification de l'heure de fin, nouvel horodatage de fin de l'activité",
    )
    remove_end_time = graphene.Boolean(
        required=False,
        description="Indique l'annulation de la fin de l'activité. Incompatible avec le passage d'une heure de fin.",
    )
    context = graphene.Argument(
        GenericScalar,
        required=False,
        description="Champ libre sur le contexte de la modification. Utile pour préciser la cause",
    )
    creation_time = graphene.Argument(
        TimeStamp,
        required=False,
        description="Optionnel, date de saisie de la modification de l'activité",
    )


def edit_activity_(input):
    if (
        not input.get("start_time")
        and not input.get("end_time")
        and not input.get("remove_end_time")
    ):
        raise InvalidParamsError(
            "At least one of startTime or endTime or removeEndTime should be set"
        )

    if input.get("end_time") and input.get("remove_end_time"):
        raise InvalidParamsError(
            "Either endTime or removeEndTime should be set but not both"
        )
    return edit_activity(
        input["activity_id"],
        cancel=False,
        start_time=input.get("start_time"),
        end_time=input.get("end_time"),
        remove_end_time=input.get("remove_end_time"),
        context=input.get("context"),
    )


def edit_activity(
    activity_id,
    cancel,
    start_time=None,
    end_time=None,
    remove_end_time=False,
    creation_time=None,
    context=None,
):
    reception_time = datetime.now()
    activity_to_update = Activity.query.get(activity_id)

    if not activity_to_update:
        raise AuthorizationError(
            f"Actor is not authorized to edit the activity"
        )

    mission = Mission.query.options(selectinload(Mission.activities)).get(
        activity_to_update.mission_id
    )

    check_actor_can_write_on_mission_over_period(
        current_user,
        mission,
        activity_to_update.user,
        activity_to_update.start_time,
        activity_to_update.end_time or activity_to_update.start_time,
    )

    if activity_to_update.is_dismissed:
        raise ResourceAlreadyDismissedError(f"Activity already dismissed.")

    db.session.add(activity_to_update)

    if cancel:
        activity_to_update.dismiss(reception_time, context)
    else:
        changed_times = [
            new
            for new, old in (
                (start_time, activity_to_update.start_time),
                (end_time, activity_to_update.end_time),
            )
            if new and (old is None or abs((new - old).total_seconds()) >= 60)
        ]
        check_past_registration_motif(
            submitter=current_user,
            user=activity_to_update.user,
            mission=mission,
            reception_time=reception_time,
            creation_time=creation_time,
            written_times=changed_times,
            context=context,
        )
        updates = {}
        if start_time:
            updates["start_time"] = start_time
        if end_time or remove_end_time:
            updates["end_time"] = end_time
        activity_to_update.revise(
            reception_time,
            revision_context=context,
            creation_time=creation_time,
            **updates,
        )

        if start_time and not activity_to_update.end_time:
            try:
                schedule_break_alert_if_needed(
                    activity_to_update.user_id,
                    activity_to_update,
                    reception_time,
                )
            except Exception:
                logger.warning("Failed to reschedule break alert")

    invalidate_pending_validations_cache(mission.company_id)
    return activity_to_update


class ActivityCancelInput:
    activity_id = graphene.Argument(
        graphene.Int,
        required=True,
        description="Identifiant de l'activité à modifier.",
    )
    context = graphene.Argument(
        GenericScalar,
        required=False,
        description="Champ libre sur le contexte de la modification. Utile pour préciser la cause",
    )
    creation_time = graphene.Argument(
        TimeStamp,
        required=False,
        description="Optionnel, date de suppression de l'activité",
    )


class CancelActivity(AuthenticatedMutation):
    """
    Annulation d'une activité précédemment enregistrée.

    Retourne la liste des activités de la mission.
    """

    Arguments = ActivityCancelInput

    Output = Void

    @classmethod
    @with_authorization_policy(active)
    @with_authorization_policy(
        check_actor_can_edit_activity,
        get_target_from_args=lambda *args, **kwargs: Activity.query.get(
            kwargs["activity_id"]
        ),
        error_message="Actor is not authorized to edit the activity",
    )
    def mutate(cls, _, info, **edit_input):
        with atomic_transaction(commit_at_end=True):
            edit_activity(
                edit_input["activity_id"],
                cancel=True,
                context=edit_input.get("context"),
                creation_time=edit_input.get("creation_time"),
            )
        return Void(success=True)


class EditActivity(AuthenticatedMutation):
    """
    Correction d'une activité précédemment enregistrée.

    Retourne l'activité modifiée.
    """

    Arguments = ActivityEditInput

    Output = ActivityOutput

    @classmethod
    @with_authorization_policy(active)
    @with_authorization_policy(
        check_actor_can_edit_activity,
        get_target_from_args=lambda *args, **kwargs: Activity.query.get(
            kwargs["activity_id"]
        ),
        error_message="Actor is not authorized to edit the activity",
    )
    def mutate(cls, _, info, **edit_input):
        with atomic_transaction(commit_at_end=True):
            if (
                not edit_input.get("start_time")
                and not edit_input.get("end_time")
                and not edit_input.get("remove_end_time")
            ):
                raise InvalidParamsError(
                    "At least one of startTime or endTime or removeEndTime should be set"
                )

            if edit_input.get("end_time") and edit_input.get(
                "remove_end_time"
            ):
                raise InvalidParamsError(
                    "Either endTime or removeEndTime should be set but not both"
                )

            return edit_activity(
                edit_input["activity_id"],
                cancel=False,
                start_time=edit_input.get("start_time"),
                end_time=edit_input.get("end_time"),
                remove_end_time=edit_input.get("remove_end_time"),
                context=edit_input.get("context"),
                creation_time=edit_input.get("creation_time"),
            )


def play_bulk_activity_items(items):
    res = None
    for item in items:
        if item.get("log"):
            input = item.get("log")
            res = log_activity_(input)
        if item.get("edit"):
            input = item.get("edit")
            res = edit_activity_(input)
        if item.get("cancel"):
            res = edit_activity(
                item.get("cancel")["activity_id"],
                cancel=True,
                context=item.get("cancel").get("context"),
            )
        db.session.flush()
    db.session().execute(
        "SET CONSTRAINTS no_overlapping_acknowledged_activities IMMEDIATE"
    )
    return res


class BulkActivityNewItem(graphene.InputObjectType, ActivityLogInput):
    pass


class BulkActivityEditItem(graphene.InputObjectType, ActivityEditInput):
    pass


class BulkActivityCancelItem(graphene.InputObjectType, ActivityCancelInput):
    pass


class BulkActivityItem(graphene.InputObjectType):
    log = graphene.Argument(BulkActivityNewItem, required=False)
    edit = graphene.Argument(BulkActivityEditItem, required=False)
    cancel = graphene.Argument(BulkActivityCancelItem, required=False)


class BulkActivity(graphene.ObjectType):
    """
    Valide une série de création/modification d'activités sans les sauvegarder en base.

    Retourne la dernière activité enregistrée ou modifiée.
    """

    output = graphene.Field(
        ActivityOutput, items=graphene.List(BulkActivityItem)
    )

    @classmethod
    @with_authorization_policy(active)
    def resolve_output(cls, _, info, items=[]):
        with atomic_transaction(commit_at_end=False):
            return play_bulk_activity_items(items)


# synced with DISPUTE_DELAY_DAYS in web/pwa/components/history/DaySummary.js
DISPUTE_EXPIRY_DAYS = 15


class ActivityDisputeInput:
    activity_id = graphene.Argument(
        graphene.Int,
        required=True,
        description="Identifiant de l'activité à contester.",
    )
    text = graphene.Argument(
        graphene.String,
        required=True,
        description="Motif de la contestation.",
    )


class DisputeActivity(AuthenticatedMutation):
    """
    Contestation d'une activité modifiée par un gestionnaire.

    Retourne l'activité contestée.
    """

    Arguments = ActivityDisputeInput

    Output = ActivityOutput

    @classmethod
    @with_authorization_policy(active)
    def mutate(cls, _, info, **dispute_input):
        with atomic_transaction(commit_at_end=True):
            activity = Activity.query.get(dispute_input["activity_id"])
            if not activity:
                raise InvalidParamsError("Activity not found")
            if current_user.id != activity.user_id:
                raise AuthorizationError(
                    "Only the employee concerned by the activity can dispute it"
                )
            if (
                activity.dispute
                and activity.dispute.get("status") == "created"
            ):
                raise InvalidParamsError("Activity is already disputed")
            latest_admin_validation = max(
                (
                    v.reception_time
                    for v in activity.mission.validations
                    if v.is_admin
                    and (v.user_id == activity.user_id or v.user_id is None)
                ),
                default=None,
            )
            if not latest_admin_validation:
                raise InvalidParamsError(
                    "No admin validation found for this mission"
                )
            if (
                datetime.now() - latest_admin_validation
            ).days >= DISPUTE_EXPIRY_DAYS:
                raise InvalidParamsError(
                    "Dispute delay has expired (15 days after admin validation)"
                )
            activity.dispute = {
                "text": dispute_input["text"],
                "submitter_id": current_user.id,
                "time": int(datetime.now().timestamp()),
                "status": "created",
            }
            db.session.add(activity)
            return activity


class ActivityCancelDisputeInput:
    activity_id = graphene.Argument(
        graphene.Int,
        required=True,
        description="Identifiant de l'activité dont la contestation doit être annulée.",
    )


class CancelDispute(AuthenticatedMutation):
    """
    Annulation d'une contestation par le salarié.

    Retourne l'activité dont la contestation a été annulée.
    """

    Arguments = ActivityCancelDisputeInput

    Output = ActivityOutput

    @classmethod
    @with_authorization_policy(active)
    def mutate(cls, _, info, **cancel_input):
        with atomic_transaction(commit_at_end=True):
            activity = Activity.query.get(cancel_input["activity_id"])
            if not activity:
                raise InvalidParamsError("Activity not found")
            if (
                not activity.dispute
                or activity.dispute.get("status") != "created"
            ):
                raise InvalidParamsError("No active dispute on this activity")
            if current_user.id != activity.dispute.get("submitter_id"):
                raise AuthorizationError(
                    "Only the employee who created the dispute can cancel it"
                )
            dispute_time = datetime.fromtimestamp(
                activity.dispute["time"], tz=timezone.utc
            ).replace(tzinfo=None)
            if (datetime.now() - dispute_time).days >= DISPUTE_EXPIRY_DAYS:
                raise InvalidParamsError(
                    "Dispute can no longer be cancelled after 15 days"
                )
            activity.dispute = {
                **activity.dispute,
                "status": "cancelled",
                "cancelled_at": int(datetime.now().timestamp()),
            }
            db.session.add(activity)
            return activity
