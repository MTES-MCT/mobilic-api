from collections import namedtuple
from datetime import timedelta

from app.domain.history import LogActionType
from app.helpers.time import to_tz
from app.helpers.xls.common import (
    light_grey_hex,
    light_yellow_hex,
    light_blue_hex,
    light_green_hex,
    light_orange_hex,
    light_red_hex,
    very_light_red_hex,
    blue_hex,
)
from app.models.activity import ActivityType, Activity
from app.templates.filters import format_activity_type

ExcelColumn = namedtuple(
    "ExcelColumn",
    [
        "label",
        "lambda_value",
        "lambda_style",
        "width",
        "color",
        "is_to_be_summed",
    ],
    defaults=("", lambda _: "", lambda _: "", 20, light_grey_hex, False),
)


def get_duration_format(is_bold=False):
    if is_bold:
        return "bold_duration_format"
    return "duration_format"


def get_date_format():
    return "date_format"


def get_time_format():
    return "time_format"


def get_center_format():
    return "center"


def get_wrap_format():
    return "wrap"


COLUMN_ENTREPRISE = ExcelColumn(
    "Entreprise",
    lambda wday: ", ".join(
        set([m.company.name for m in wday.missions if m.company is not None])
    ),
    lambda _: "bold",
    35,
    light_grey_hex,
    False,
)
COLUMN_SIREN = ExcelColumn(
    "SIREN",
    lambda wday: ", ".join(
        set(
            [
                m.company.siren
                for m in wday.missions
                if m.company is not None and m.company.siren is not None
            ]
        )
    ),
    lambda _: "bold",
    30,
    light_grey_hex,
    False,
)
COLUMN_EMPLOYEE = ExcelColumn(
    "Employé",
    lambda wday: wday.user.display_name,
    lambda _: "bold",
    30,
    light_grey_hex,
    False,
)
COLUMN_DAY = ExcelColumn(
    "Jour",
    lambda wday: wday.day,
    lambda wday: get_date_format(),
    20,
    light_yellow_hex,
    False,
)
COLUMN_DETAILS_DAY = ExcelColumn(
    "Jour",
    lambda wday: (
        to_tz(wday.start_time, tz=wday.tz) if wday.start_time else wday.day
    ),
    lambda _: "date_format",
    20,
    light_yellow_hex,
)
COLUMN_MISSIONS = ExcelColumn(
    "Mission(s)",
    lambda wday: ", ".join(
        [m.name for m in wday.missions if m.name and not m.is_holiday()]
    ),
    lambda wday: get_wrap_format(),
    30,
    light_blue_hex,
    False,
)
COLUMN_MISSION = ExcelColumn(
    "Mission",
    lambda mission: mission.name,
    lambda _: None,
    20,
    light_blue_hex,
)
COLUMN_VEHICLES = ExcelColumn(
    "Véhicule(s)",
    lambda wday: ", ".join(
        set([m.vehicle.name for m in wday.missions if m.vehicle is not None])
    ),
    lambda wday: get_wrap_format(),
    30,
    light_blue_hex,
    False,
)
COLUMN_START = ExcelColumn(
    "Début",
    lambda wday: wday.excel_start_time[0],
    lambda wday: wday.excel_start_time[1],
    15,
    light_green_hex,
    False,
)
COLUMN_END = ExcelColumn(
    "Fin",
    lambda wday: wday.excel_end_time[0],
    lambda wday: wday.excel_end_time[1],
    15,
    light_green_hex,
    False,
)
COLUMN_DRIVE = ExcelColumn(
    "Conduite",
    lambda wday: timedelta(
        seconds=wday.activity_durations[ActivityType.DRIVE]
    ),
    lambda _: "bold_duration_format",
    13,
    light_green_hex,
    True,
)
COLUMN_SUPPORT = ExcelColumn(
    "Accompagnement",
    lambda wday: timedelta(
        seconds=wday.activity_durations[ActivityType.SUPPORT]
    ),
    lambda wday: get_duration_format(),
    13,
    light_green_hex,
    True,
)
COLUMN_OTHER_TASK = ExcelColumn(
    "Autre tâche",
    lambda wday: timedelta(seconds=wday.activity_durations[ActivityType.WORK]),
    lambda wday: get_duration_format(),
    13,
    light_green_hex,
    True,
)
COLUMN_TOTAL_WORK = ExcelColumn(
    "Total travail",
    lambda wday: timedelta(seconds=wday.total_work_duration),
    lambda wday: get_duration_format(is_bold=True),
    13,
    light_green_hex,
    True,
)
COLUMN_NIGHTLY_HOURS = ExcelColumn(
    "Heures au tarif nuit",
    lambda wday: timedelta(
        seconds=wday.total_night_work_tarification_duration
    ),
    lambda wday: get_duration_format(),
    13,
    light_green_hex,
    True,
)
COLUMN_TRANSFER = ExcelColumn(
    "Liaison",
    lambda wday: timedelta(
        seconds=wday.activity_durations[ActivityType.TRANSFER]
    ),
    lambda wday: get_duration_format(),
    13,
    light_green_hex,
    True,
)
COLUMN_BREAK = ExcelColumn(
    "Pause",
    lambda wday: timedelta(
        seconds=wday.service_duration
        - wday.total_work_duration
        - wday.activity_durations[ActivityType.TRANSFER]
    ),
    lambda wday: get_duration_format(),
    13,
    light_green_hex,
    True,
)
COLUMN_AMPLITUDE = ExcelColumn(
    "Amplitude",
    lambda wday: timedelta(seconds=wday.service_duration),
    lambda wday: get_duration_format(),
    13,
    light_green_hex,
    False,
)
COLUMN_START_LOCATION = ExcelColumn(
    "Lieu de début de service",
    lambda wday: (
        wday.start_location.address.format() if wday.start_location else ""
    ),
    lambda wday: get_wrap_format(),
    30,
    light_blue_hex,
    False,
)
COLUMN_END_LOCATION = ExcelColumn(
    "Lieu de fin de service",
    lambda wday: (
        wday.end_location.address.format() if wday.end_location else ""
    ),
    lambda wday: get_wrap_format(),
    30,
    light_blue_hex,
    False,
)
COLUMN_START_KM = ExcelColumn(
    "Relevé km de début de service (si même véhicule utilisé au cours de la journée)",
    lambda wday: format_kilometer_reading(wday.start_location, wday),
    lambda wday: get_center_format(),
    30,
    light_blue_hex,
    False,
)
COLUMN_END_KM = ExcelColumn(
    "Relevé km de fin de service (si même véhicule utilisé au cours de la journée)",
    lambda wday: format_kilometer_reading(wday.end_location, wday),
    lambda wday: get_center_format(),
    30,
    light_blue_hex,
    False,
)
COLUMN_TOTAL_KM = ExcelColumn(
    "Nombre de kilomètres parcourus",
    lambda wday: format_kilometer_driven_in_wday(wday),
    lambda wday: get_center_format(),
    30,
    light_blue_hex,
    True,
)
COLUMN_EXPENDITURE_DAY_MEAL = ExcelColumn(
    "Repas midi",
    lambda wday: wday.expenditures.get("day_meal", 0),
    lambda wday: get_center_format(),
    13,
    light_orange_hex,
    True,
)
COLUMN_EXPENDITURE_NIGHT_MEAL = ExcelColumn(
    "Repas soir",
    lambda wday: wday.expenditures.get("night_meal", 0),
    lambda wday: get_center_format(),
    13,
    light_orange_hex,
    True,
)
COLUMN_EXPENDITURE_SLEEP_OVER = ExcelColumn(
    "Découcher",
    lambda wday: wday.expenditures.get("sleep_over", 0),
    lambda wday: get_center_format(),
    13,
    light_orange_hex,
    True,
)
COLUMN_EXPENDITURE_SNACK = ExcelColumn(
    "Casse-croûte",
    lambda wday: wday.expenditures.get("snack", 0),
    lambda wday: get_center_format(),
    13,
    light_orange_hex,
    True,
)
COLUMN_OBSERVATIONS = ExcelColumn(
    "Observations",
    lambda wday: "\n".join([" - " + c.text for c in wday.comments]),
    lambda wday: get_wrap_format(),
    50,
    light_red_hex,
    False,
)
COLUMN_OFF_HOURS = ExcelColumn(
    "Heures congés ou absences",
    lambda wday: timedelta(seconds=wday.activity_durations[ActivityType.OFF]),
    lambda wday: get_duration_format(is_bold=True),
    30,
    blue_hex,
    True,
)
COLUMN_OFF_REASONS = ExcelColumn(
    "Motif congé ou absence",
    lambda wday: "/".join([m.name for m in wday.missions if m.is_holiday()]),
    lambda wday: get_wrap_format(),
    50,
    blue_hex,
    False,
)
COLUMN_NB_INFRACTIONS = ExcelColumn(
    "Nombre d'infractions retenues",
    lambda wday: wday.nb_infractions_for_day,
    lambda _: "center",
    40,
    very_light_red_hex,
    False,
)
COLUMN_EVENT_TIME = ExcelColumn(
    "Date et heure de l'enregistrement",
    lambda event: to_tz(event.time, tz=event.tz),
    lambda _: "date_and_time_format",
    20,
    light_green_hex,
)
COLUMN_EVENT_AUTHOR = ExcelColumn(
    "Auteur de l'enregistrement",
    lambda event: event.author_display_name,
    lambda _: "center",
    30,
    light_green_hex,
)
COLUMN_EVENT_AUTHOR_STATUS = ExcelColumn(
    "Statut de l'auteur",
    lambda event: event.author_status,
    lambda _: "center",
    30,
    light_green_hex,
)
COLUMN_EVENT_DESC = ExcelColumn(
    "Description de l'enregistrement",
    lambda event: event.text,
    lambda _: None,
    60,
    light_green_hex,
)


def get_executed_activities(event):
    if (
        type(event.resource) is Activity
        and event.type == LogActionType.CREATE
        and not event.resource.dismissed_at
    ):
        return (
            event.holiday_mission_name
            if event.holiday_mission_name != ""
            else format_activity_type(
                event.resource.type,
                event.allow_other_task,
            )
        )
    return None


COLUMN_EVENT_ACTIVITIES = ExcelColumn(
    "Activités effectuées",
    lambda event: get_executed_activities(event),
    lambda _: None,
    15,
    light_blue_hex,
)


def get_event_justification(event):
    if event.type == LogActionType.DISPUTE and event.resource.dispute:
        return event.resource.dispute.get("text")
    if event.version and event.version.context:
        return event.version.context.get("userComment")
    return None


COLUMN_EVENT_OBSERVATIONS = ExcelColumn(
    "Justification",
    get_event_justification,
    lambda _: "wrap",
    60,
    light_red_hex,
)
COLUMN_INFRACTIONS_FOR_DAY = ExcelColumn(
    "Détail infractions retenues",
    None,
    lambda _: "center",
    60,
    very_light_red_hex,
)
COLUMN_INFRACTIONS_BUSINESS_TYPES = ExcelColumn(
    "Type d'activité lié aux infractions",
    lambda wday: wday.infractions_business_types,
    lambda _: "center",
    60,
    very_light_red_hex,
)
COLUMN_DAILY_INFRACTIONS = ExcelColumn(
    "Infractions journalières",
    lambda wday: getattr(wday, "nb_daily_infractions", 0) or "",
    lambda _: "center",
    30,
    very_light_red_hex,
    False,
)
COLUMN_WEEKLY_INFRACTIONS = ExcelColumn(
    "Infractions hebdomadaires",
    lambda wday: getattr(wday, "nb_weekly_infractions", 0) or "",
    lambda _: "center",
    30,
    very_light_red_hex,
    False,
)
COLUMN_INFRACTION_TYPES = ExcelColumn(
    "Type d'infraction",
    lambda wday: getattr(wday, "infraction_labels", ""),
    lambda _: "wrap",
    60,
    very_light_red_hex,
    False,
)


def format_kilometer_reading(location, wday):
    if (
        not wday.one_and_only_one_vehicle_used
        or not location
        or not location.kilometer_reading
    ):
        return ""
    return location.kilometer_reading


def format_kilometer_driven_in_wday(wday):
    if (
        not wday.one_and_only_one_vehicle_used
        or not wday.start_location
        or not wday.end_location
        or not wday.start_location.kilometer_reading
        or not wday.end_location.kilometer_reading
    ):
        return ""
    return (
        wday.end_location.kilometer_reading
        - wday.start_location.kilometer_reading
    )
