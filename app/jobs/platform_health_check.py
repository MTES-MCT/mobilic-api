import time
from datetime import date, datetime, timedelta
from itertools import groupby

import requests
from flask_jwt_extended import create_access_token

from app import app, db
from config import MOBILIC_ENV
from app.helpers.tchap import send_tchap_message
from app.jobs import log_execution
from app.models import (
    Activity,
    ActivityVersion,
    Comment,
    Expenditure,
    LocationEntry,
    Mission,
    MissionAutoValidation,
    MissionEnd,
    MissionValidation,
    PlatformHealthCheckRun,
    RegulationComputation,
    User,
)

REQUEST_TIMEOUT_SECONDS = 20
RETRY_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 20
BOT_MISSION_NAME = "[bot] health check"
BOT_USER_EMAIL = "bot-healthcheck@mobilic.beta.gouv.fr"
EXPECTED_EMPLOYEES = 2
RUN_RETENTION_DAYS = 7
# Tables with a mission_id column, to be deleted before the mission itself.
# ActivityVersion is handled apart: it hangs off Activity, not Mission.
MISSION_CHILD_MODELS = (
    Activity,
    Comment,
    Expenditure,
    LocationEntry,
    MissionAutoValidation,
    MissionEnd,
    MissionValidation,
)


class BotCheckError(Exception):
    pass


class BotClient:
    """Calls the API over real HTTP (API_HOST) as the healthcheck bot user."""

    def __init__(self, user_id):
        self.base_url = app.config["API_HOST"].rstrip("/")
        token = create_access_token(
            {"id": user_id, "client_id": None},
            expires_delta=timedelta(minutes=15),
        )
        self.headers = {"Authorization": "Bearer " + token}

    def post(self, path, payload):
        response = requests.post(
            self.base_url + path,
            json=payload,
            headers=self.headers,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if response.status_code not in (200, 202):
            raise BotCheckError(
                f"POST {path} returned HTTP {response.status_code}: {response.text[:200]}"
            )
        return response.json()

    def graphql(self, query, variables):
        body = self.post("/graphql", {"query": query, "variables": variables})
        if body.get("errors"):
            message = body["errors"][0].get("message")
            raise BotCheckError(f"GraphQL error: {message}")
        return body["data"]


CREATE_MISSION = """
mutation ($companyId: Int!, $name: String) {
  activities { createMission(companyId: $companyId, name: $name) { id } }
}
"""

LOG_ACTIVITY = """
mutation ($type: ActivityTypeEnum!, $startTime: TimeStamp!, $missionId: Int!) {
  activities { logActivity(type: $type, startTime: $startTime, missionId: $missionId) { id } }
}
"""

CANCEL_MISSION = """
mutation ($missionId: Int!, $userId: Int!) {
  activities { cancelMission(missionId: $missionId, userId: $userId) { id } }
}
"""

COMPANY_USERS = """
query ($id: Int!) {
  company(id: $id) { users { id } }
}
"""


def check_activity_logging(client, user_id, company_id):
    mission_id = client.graphql(
        CREATE_MISSION, {"companyId": company_id, "name": BOT_MISSION_NAME}
    )["activities"]["createMission"]["id"]
    try:
        client.graphql(
            LOG_ACTIVITY,
            {
                "type": "work",
                "startTime": int(time.time()) - 60,
                "missionId": mission_id,
            },
        )
    finally:
        client.graphql(
            CANCEL_MISSION, {"missionId": mission_id, "userId": user_id}
        )


def check_manager_employees(client, company_id, expected_employees):
    users = client.graphql(COMPANY_USERS, {"id": company_id})["company"][
        "users"
    ]
    if len(users) < expected_employees:
        raise BotCheckError(
            f"{len(users)} employees returned, at least {expected_employees} expected"
        )


def check_export_employees(client, company_id, expected_employees):
    body = client.post(
        "/companies/validate_export_params",
        {
            "company_ids": [company_id],
            "min_date": (date.today() - timedelta(days=30)).isoformat(),
            "max_date": date.today().isoformat(),
            "detailed": True,
        },
    )
    user_ids = {uid for chunk in body["chunks"] for uid in chunk["user_ids"]}
    if len(user_ids) < expected_employees:
        raise BotCheckError(
            f"{len(user_ids)} employees in the export, at least {expected_employees} expected"
        )


def _run_with_retries(check):
    last_error = None
    for attempt in range(RETRY_ATTEMPTS):
        if attempt:
            time.sleep(RETRY_DELAY_SECONDS)
        try:
            check()
            return None
        except Exception as e:
            last_error = e
            app.logger.warning(
                f"Healthcheck bot check attempt {attempt + 1}/{RETRY_ATTEMPTS} failed: {e}"
            )
    return last_error


def _send(text):
    if not send_tchap_message(text, "healthcheck"):
        raise RuntimeError("Healthcheck alert could not be delivered on Tchap")


def _run_checks():
    bot_user = User.query.filter(User.email == BOT_USER_EMAIL).one_or_none()
    company_ids = (
        bot_user.current_company_ids_with_admin_rights if bot_user else []
    )
    if not company_ids:
        return [
            (
                "Bot de healthcheck mal configuré",
                f"compte {BOT_USER_EMAIL} introuvable ou sans entreprise gérée",
            )
        ]
    if not app.config.get("API_HOST"):
        return [
            (
                "Bot de healthcheck mal configuré",
                "variable d'environnement API_HOST non définie",
            )
        ]

    user_id, company_id = bot_user.id, company_ids[0]
    expected_employees = EXPECTED_EMPLOYEES
    client = BotClient(user_id)
    checks = [
        (
            "Enregistrement du temps de travail impossible",
            lambda: check_activity_logging(client, user_id, company_id),
        ),
        (
            "Les salariés ne s'affichent plus pour le gestionnaire",
            lambda: check_manager_employees(
                client, company_id, expected_employees
            ),
        ),
        (
            "Les salariés n'apparaissent plus dans les exports",
            lambda: check_export_employees(
                client, company_id, expected_employees
            ),
        ),
    ]

    failures = []
    for label, check in checks:
        error = _run_with_retries(check)
        if error:
            failures.append((label, str(error)))
    app.logger.info(
        f"Healthcheck bot done: {len(checks) - len(failures)}/{len(checks)} ok"
    )
    return failures


@log_execution
def job_run_platform_health_checks():
    job_purge_healthcheck_bot_missions(max_age_hours=0)
    failures = _run_checks()
    previous = PlatformHealthCheckRun.query.order_by(
        PlatformHealthCheckRun.creation_time.desc()
    ).first()
    was_failing = bool(previous and previous.failures)

    # Recorded before alerting so the morning summary stays truthful even if
    # Tchap is down; a lost alert surfaces as a Sentry Crons error instead.
    db.session.add(
        PlatformHealthCheckRun(
            failures=[list(failure) for failure in failures]
        )
    )
    db.session.commit()

    stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
    # ponytail: alert on OK/KO transitions only; a change in which checks fail
    # during an outage is not re-alerted, the morning summary lists it.
    if failures and not was_failing:
        lines = [
            f"🚨 [{MOBILIC_ENV}] Mobilic — healthcheck en échec ({stamp})"
        ]
        lines += [f"- {label} : {error}" for label, error in failures]
        _send("\n".join(lines))
    elif not failures and was_failing:
        _send(f"✅ [{MOBILIC_ENV}] Mobilic — healthcheck rétabli ({stamp})")


@log_execution
def job_send_platform_health_summary():
    runs = (
        PlatformHealthCheckRun.query.filter(
            PlatformHealthCheckRun.creation_time
            >= datetime.now() - timedelta(hours=24)
        )
        .order_by(PlatformHealthCheckRun.creation_time)
        .all()
    )
    if not runs:
        _send(
            f"⚠️ [{MOBILIC_ENV}] Mobilic — healthcheck 24 h : aucun passage du bot"
        )
        return

    ok_runs = sum(1 for run in runs if not run.failures)
    interruptions = [
        list(group)
        for failing, group in groupby(runs, key=lambda run: bool(run.failures))
        if failing
    ]
    if not interruptions:
        _send(
            f"✅ [{MOBILIC_ENV}] Mobilic — healthcheck 24 h : {ok_runs}/{len(runs)} passages OK, aucune interruption"
        )
        return

    lines = [
        f"⚠️ [{MOBILIC_ENV}] Mobilic — healthcheck 24 h : {len(interruptions)} interruption(s), {ok_runs}/{len(runs)} passages OK"
    ]
    for group in interruptions:
        labels = sorted({label for run in group for label, _ in run.failures})
        lines.append(
            f"- {group[0].creation_time.strftime('%d/%m %H:%M')} → {group[-1].creation_time.strftime('%H:%M')} : {', '.join(labels)}"
        )
    _send("\n".join(lines))


@log_execution
def job_purge_healthcheck_bot_missions(max_age_hours=24):
    """Hard-deletes the missions created by the healthcheck bot and their data."""
    cutoff = datetime.now() - timedelta(hours=max_age_hours)
    PlatformHealthCheckRun.query.filter(
        PlatformHealthCheckRun.creation_time
        < datetime.now() - timedelta(days=RUN_RETENTION_DAYS)
    ).delete(synchronize_session=False)
    db.session.commit()
    bot_user = User.query.filter(User.email == BOT_USER_EMAIL).one_or_none()
    bot_company_ids = (
        bot_user.current_company_ids_with_admin_rights if bot_user else []
    )
    if not bot_company_ids:
        app.logger.info(
            "Skipping bot missions purge: bot user missing or without company"
        )
        return 0
    mission_ids = (
        db.session.query(Mission.id)
        .filter(
            Mission.name == BOT_MISSION_NAME,
            Mission.company_id.in_(bot_company_ids),
            Mission.reception_time < cutoff,
        )
        .subquery()
    )
    activity_ids = (
        db.session.query(Activity.id)
        .filter(Activity.mission_id.in_(mission_ids))
        .subquery()
    )
    ActivityVersion.query.filter(
        ActivityVersion.activity_id.in_(activity_ids)
    ).delete(synchronize_session=False)
    for model in MISSION_CHILD_MODELS:
        model.query.filter(model.mission_id.in_(mission_ids)).delete(
            synchronize_session=False
        )
    deleted = Mission.query.filter(Mission.id.in_(mission_ids)).delete(
        synchronize_session=False
    )
    # Not linked to a mission: the bot user only has bot data.
    RegulationComputation.query.filter(
        RegulationComputation.user_id.in_(
            db.session.query(User.id).filter(User.email == BOT_USER_EMAIL)
        ),
        RegulationComputation.creation_time < cutoff,
    ).delete(synchronize_session=False)
    db.session.commit()
    app.logger.info(f"Purged {deleted} bot missions")
    return deleted
