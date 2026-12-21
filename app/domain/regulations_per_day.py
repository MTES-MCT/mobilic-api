from datetime import datetime, timedelta, date

from sqlalchemy import desc

from app import db
from app.domain.regulations_helper import resolve_variables
from app.domain.work_days import NOT_WORK_ACTIVITIES
from app.helpers.errors import InvalidResourceError
from app.helpers.regulations_utils import (
    HOUR,
    MINUTE,
    ComputationResult,
    Break,
)
from app.helpers.time import to_datetime
from app.models.activity import Activity, ActivityType
from app.models.regulation_check import RegulationCheck, RegulationCheckType
from app.models.regulatory_alert import RegulatoryAlert

NATINF_11292 = "NATINF 11292"
NATINF_32083 = "NATINF 32083"
NATINF_20525 = "NATINF 20525"
NATINF_35187 = "NATINF 35187"
SANCTION_CODE = "Non-respect du Code des transports"

EXTRA_NOT_ENOUGH_BREAK = "not_enough_break"
EXTRA_TOO_MUCH_UNINTERRUPTED_WORK_TIME = "too_much_uninterrupted_work_time"


def filter_work_days_to_current_day(work_days, day_start_time, day_end_time):
    return list(
        filter(
            lambda x: x.start_time <= day_end_time
            and x.end_time
            and x.end_time > day_start_time,
            work_days,
        )
    )


def filter_work_days_to_current_and_next_day(
    work_days, day_start_time, day_end_time
):
    return list(
        filter(
            lambda x: x.start_time <= day_end_time + timedelta(days=1)
            and x.end_time
            and x.end_time > day_start_time,
            work_days,
        )
    )


def compute_regulations_per_day(
    user,
    business,
    day,
    submitter_type,
    work_days_over_current_past_and_next_days,
    tz,
):
    day_start_time = to_datetime(day, tz_for_date=tz)
    day_end_time = day_start_time + timedelta(days=1)
    for type, regulation_functions in DAILY_REGULATION_CHECKS.items():
        work_days_filter = regulation_functions[1]
        computation = regulation_functions[0]
        # IMPROVE: instead of using the latest, use the one valid for the day target
        regulation_check = (
            RegulationCheck.query.filter(RegulationCheck.type == type)
            .order_by(desc(RegulationCheck.date_application_start))
            .first()
        )

        check_start = regulation_check.date_application_start
        check_end = regulation_check.date_application_end

        if check_start > date.today():
            continue

        if check_end is not None and check_end <= date.today():
            continue

        # To be used locally on init regulation alerts only!
        # regulation_check = next(
        #     (x for x in get_regulation_checks() if x.type == type), None
        # )

        if not regulation_check:
            raise InvalidResourceError(
                f"Missing regulation check of type {type}"
            )

        activity_groups_to_take_into_account = work_days_filter(
            work_days_over_current_past_and_next_days,
            day_start_time,
            day_end_time,
        )

        success, extra = computation(
            activity_groups_to_take_into_account,
            regulation_check,
            day_start_time,
            business,
            user,
        )

        if not success:
            regulatory_alert = RegulatoryAlert(
                day=day,
                extra=extra,
                submitter_type=submitter_type,
                user=user,
                regulation_check_id=regulation_check.id,
                business=business,
            )
            db.session.add(regulatory_alert)


def check_min_daily_rest(
    activity_groups, regulation_check, day_to_check_start_time, business, user
):
    dict_variables = resolve_variables(regulation_check.variables, business)
    LONG_BREAK_DURATION_IN_HOURS = dict_variables[
        "LONG_BREAK_DURATION_IN_HOURS"
    ]
    # Reduced rest requirement granted, for eligible businesses, on activities
    # done in double crew (resolves to None where the business isn't eligible).
    LONG_BREAK_DURATION_IN_HOURS_DOUBLE_CREW = dict_variables.get(
        "LONG_BREAK_DURATION_IN_HOURS_DOUBLE_CREW"
    )
    extra = dict(min_daily_break_in_hours=LONG_BREAK_DURATION_IN_HOURS)

    all_activities = []
    for group in activity_groups:
        all_activities = all_activities + group.activities

    if len(all_activities) == 0:
        success = True
    else:
        double_crew_activity_ids = (
            _activity_ids_with_double_crew(all_activities, user)
            if LONG_BREAK_DURATION_IN_HOURS_DOUBLE_CREW is not None
            else set()
        )
        long_breaks, final_stretch_required_rest_hours = get_long_breaks(
            all_activities,
            LONG_BREAK_DURATION_IN_HOURS,
            double_crew_activity_ids,
            LONG_BREAK_DURATION_IN_HOURS_DOUBLE_CREW,
        )

        # We consider the end of the last period as the beginning of a long
        # break still to come. It must satisfy the same requirement as the
        # stretch it closes: the max required rest accumulated over that
        # still-open stretch (see get_long_breaks) - per product decision,
        # a single solo activity anywhere in a stretch cancels the reduced
        # double-crew threshold for the whole stretch.
        long_breaks.append(
            Break(
                start_time=activity_groups[-1].end_time,
                end_time=activity_groups[-1].end_time
                + timedelta(hours=final_stretch_required_rest_hours),
                required_rest_hours=final_stretch_required_rest_hours,
            )
        )

        # We remove activities that are not included in the day to check.
        day_to_check_end_time = day_to_check_start_time + timedelta(days=1)
        all_activities_for_the_day = list(
            filter(
                lambda activity: activity.start_time < day_to_check_end_time
                and activity.end_time
                and activity.end_time >= day_to_check_start_time,
                all_activities,
            )
        )

        previous_long_break = None
        success = True

        # We remove all the activities covered by long breaks
        for long_break in long_breaks:

            # Identify activities which should be covered by long break
            activities_for_the_day_related_to_long_break = [
                a
                for a in all_activities_for_the_day
                if a.start_time < long_break.end_time
            ]
            activities_related_to_long_break = [
                a for a in all_activities if a.start_time < long_break.end_time
            ]
            if previous_long_break:
                activities_for_the_day_related_to_long_break = [
                    a
                    for a in activities_for_the_day_related_to_long_break
                    if a.start_time >= previous_long_break.end_time
                ]
                activities_related_to_long_break = [
                    a
                    for a in activities_related_to_long_break
                    if a.start_time >= previous_long_break.end_time
                ]

            # Use this break's own required rest (it may be the reduced
            # double-crew one) rather than the flat default, so a
            # double-crew stretch is judged against its own, looser cutoff.
            cover_period_start = (
                long_break.start_time
                + timedelta(hours=long_break.required_rest_hours)
                - timedelta(days=1)
            )
            activities_not_covered_by_long_break = [
                activity
                for activity in activities_for_the_day_related_to_long_break
                if activity.start_time < cover_period_start
            ]

            if len(activities_not_covered_by_long_break) > 0:
                success = False
                extra["min_daily_break_in_hours"] = (
                    long_break.required_rest_hours
                )
                extra["breach_period_start"] = (
                    activities_not_covered_by_long_break[
                        0
                    ].start_time.isoformat()
                )
                breach_period_end = activities_not_covered_by_long_break[
                    0
                ].start_time + timedelta(days=1)
                extra["breach_period_end"] = breach_period_end.isoformat()
                longest_inner_break = get_longest_inner_break(
                    activities_related_to_long_break,
                )
                extra["breach_period_max_break_in_seconds"] = (
                    longest_inner_break.seconds
                    if longest_inner_break.days == 0
                    else 0
                )
                extra["sanction_code"] = NATINF_20525
                break

            previous_long_break = long_break

    return ComputationResult(success=success, extra=extra)


def get_longest_inner_break(activities):
    period_end = activities[0].start_time + timedelta(days=1)
    if len(activities) == 1:
        return period_end - activities[-1].end_time

    activities = list(set(activities))
    activities.sort(key=lambda activity: activity.start_time)

    candidates = [
        activities[idx_activity].start_time
        - activities[idx_activity - 1].end_time
        for idx_activity in range(1, len(activities))
    ]
    candidates.append(period_end - activities[-1].end_time)
    candidates.sort()
    return candidates[-1]


def get_long_breaks(
    activities,
    long_break_duration_in_hours,
    double_crew_activity_ids=None,
    double_crew_long_break_duration_in_hours=None,
):
    """Find the long breaks (valid daily rests) within `activities`, and
    also report the required-rest threshold still open for the final,
    not-yet-closed stretch (the caller needs it to validate whatever rest
    comes after the last logged activity).

    Product decision: when a continuous work stretch (no rest long enough
    to close it) mixes double-crew and solo activities, the rest it owes
    is the MAX of what each of its activities would individually require -
    the strictest activity wins for the whole stretch, so a single solo
    activity anywhere in it cancels the reduced double-crew threshold.
    """
    double_crew_activity_ids = double_crew_activity_ids or set()
    previous_activity = None
    long_breaks = []
    # Max required-rest-hours accumulated so far over the still-open stretch.
    stretch_required_rest_hours = None

    for activity in activities:
        if previous_activity:
            pause_duration = (
                activity.start_time - previous_activity.end_time
            ).total_seconds()

            if pause_duration >= stretch_required_rest_hours * HOUR:
                long_breaks.append(
                    Break(
                        start_time=previous_activity.end_time,
                        end_time=activity.start_time,
                        required_rest_hours=stretch_required_rest_hours,
                    )
                )
                # A valid rest closes the stretch; a new one starts here.
                stretch_required_rest_hours = None

        activity_required_rest_hours = (
            double_crew_long_break_duration_in_hours
            if (
                double_crew_long_break_duration_in_hours is not None
                and activity.id in double_crew_activity_ids
            )
            else long_break_duration_in_hours
        )
        stretch_required_rest_hours = (
            activity_required_rest_hours
            if stretch_required_rest_hours is None
            else max(stretch_required_rest_hours, activity_required_rest_hours)
        )

        previous_activity = activity

    return long_breaks, stretch_required_rest_hours


def _unique_sorted_activities(sorted_activity_groups):
    """Deduplicate activities (they may appear in multiple WorkDays when
    crossing midnight boundaries) and return them sorted chronologically."""
    activities_by_id = {}
    for group in sorted_activity_groups:
        for activity in group.activities:
            activities_by_id[activity.id] = activity
    all_activities = list(activities_by_id.values())
    all_activities.sort(key=lambda x: x.start_time)
    return all_activities


def _activity_ids_with_double_crew(all_activities, user):
    """An activity is "double crew" when another user logged an activity on
    the same mission that overlaps it in time (i.e. they worked together).
    """
    mission_ids = {a.mission_id for a in all_activities}
    if not mission_ids:
        return set()

    co_driver_activities_by_mission = {}
    for co_driver_activity in Activity.query.filter(
        Activity.mission_id.in_(mission_ids),
        Activity.user_id != user.id,
        Activity.dismissed_at.is_(None),
    ).all():
        co_driver_activities_by_mission.setdefault(
            co_driver_activity.mission_id, []
        ).append(co_driver_activity)

    double_crew_ids = set()
    for activity in all_activities:
        activity_end = activity.end_time or datetime.now()
        for co_driver_activity in co_driver_activities_by_mission.get(
            activity.mission_id, []
        ):
            co_driver_end = co_driver_activity.end_time or datetime.now()
            # Interval overlap test: two periods [start, end) intersect iff
            # each one starts before the other ends.
            if (
                co_driver_activity.start_time < activity_end
                and co_driver_end > activity.start_time
            ):
                # One overlapping co-driver activity is enough to qualify;
                # no need to check the rest for this activity.
                double_crew_ids.add(activity.id)
                break

    return double_crew_ids


def _activity_ids_resetting_after_long_break(all_activities, long_breaks):
    """First activity after each long break: triggers work-time counter reset."""
    reset_ids = set()
    for long_break in long_breaks:
        for activity in all_activities:
            if activity.start_time >= long_break.end_time:
                reset_ids.add(activity.id)
                break
    return reset_ids


def _max_work_day_time_in_hours(
    night_work,
    amplitude,
    max_night,
    max_day,
    amplitude_trigger,
    max_day_high_amplitude,
):
    if night_work:
        return max_night
    if (
        amplitude_trigger
        and max_day_high_amplitude
        and amplitude > amplitude_trigger * HOUR
    ):
        return max_day_high_amplitude
    return max_day


def _make_max_work_day_time_breach(
    period_max, night_work, worked, start_time, end_time
):
    return {
        "night_work": night_work,
        "max_work_range_in_hours": period_max,
        "work_range_in_seconds": worked,
        "work_range_start": start_time.isoformat(),
        "work_range_end": end_time.isoformat(),
        "sanction_code": NATINF_32083 if night_work else NATINF_11292,
    }


def _detect_pre_reset_breach(
    night_work, amplitude, worked, start_time, prev_work_end, max_thresholds
):
    """Return breach extra if the period before a long-break reset already
    exceeded its max work time. Without this, a sub-threshold post-reset
    period would silently erase the earlier breach."""
    if start_time is None or prev_work_end is None:
        return None
    period_max = _max_work_day_time_in_hours(
        night_work, amplitude, **max_thresholds
    )
    if worked <= period_max * HOUR:
        return None
    return _make_max_work_day_time_breach(
        period_max, night_work, worked, start_time, prev_work_end
    )


def _walk_activities_for_max_work_day_time(
    all_activities, reset_activity_ids, activity_to_workday, max_thresholds
):
    """Accumulate amplitude/worked/night metrics across activities, capturing
    a breach that occurs before a long-break reset (if any)."""
    amplitude = 0
    worked = 0
    night_work = False
    start_time = None
    prev_work_end = None
    breach_extra = None

    for activity in all_activities:
        if activity.id in reset_activity_ids:
            if breach_extra is None:
                breach_extra = _detect_pre_reset_breach(
                    night_work,
                    amplitude,
                    worked,
                    start_time,
                    prev_work_end,
                    max_thresholds,
                )
            amplitude = 0
            worked = 0
            night_work = False
            start_time = None
            prev_work_end = None

        workday = activity_to_workday[activity.id]
        # Approximate WorkDay metrics by distributing across its activities
        amplitude += workday.service_duration / len(workday.activities)
        night_work = (
            night_work or workday.total_night_work_legislation_duration > 0
        )
        if not start_time:
            start_time = max(activity.start_time, workday.start_time)

        # Only count work activities (exclude OFF and TRANSFER). prev_work_end
        # is used as work_range_end if a long-break reset follows: it must
        # reflect the last *work* activity, not an OFF period.
        if activity.type not in NOT_WORK_ACTIVITIES:
            worked += (activity.end_time - activity.start_time).total_seconds()
            if activity.end_time:
                prev_work_end = activity.end_time

    return amplitude, worked, night_work, start_time, breach_extra


def check_max_work_day_time(activity_groups, regulation_check, business, user):
    dict_variables = resolve_variables(regulation_check.variables, business)
    max_thresholds = {
        "max_night": dict_variables["MAXIMUM_DURATION_OF_NIGHT_WORK_IN_HOURS"],
        "max_day": dict_variables["MAXIMUM_DURATION_OF_DAY_WORK_IN_HOURS"],
        "amplitude_trigger": dict_variables.get(
            "AMPLITUDE_TRIGGER_IN_HOURS", None
        ),
        "max_day_high_amplitude": dict_variables.get(
            "MAXIMUM_DURATION_OF_DAY_WORK_IF_HIGH_AMPLITUDE_IN_HOURS", None
        ),
    }

    sorted_activity_groups = sorted(
        activity_groups, key=lambda x: x.start_time
    )
    all_activities = _unique_sorted_activities(sorted_activity_groups)

    if not all_activities:
        return ComputationResult(success=True, extra=None)

    double_crew_activity_ids = _activity_ids_with_double_crew(
        all_activities, user
    )
    long_breaks, _ = get_long_breaks(
        all_activities,
        dict_variables["LONG_BREAK_DURATION_IN_HOURS"],
        double_crew_activity_ids,
        dict_variables.get("LONG_BREAK_DURATION_IN_HOURS_DOUBLE_CREW"),
    )
    reset_activity_ids = _activity_ids_resetting_after_long_break(
        all_activities, long_breaks
    )
    # Process activities individually to properly handle resets: a single
    # WorkDay may contain activities both before and after a long break.
    activity_to_workday = {
        a.id: g for g in sorted_activity_groups for a in g.activities
    }

    (
        amplitude,
        worked,
        night_work,
        start_time,
        breach_extra,
    ) = _walk_activities_for_max_work_day_time(
        all_activities,
        reset_activity_ids,
        activity_to_workday,
        max_thresholds,
    )

    if breach_extra:
        return ComputationResult(success=False, extra=breach_extra)

    max_time_in_hours = _max_work_day_time_in_hours(
        night_work, amplitude, **max_thresholds
    )
    extra = dict(
        night_work=night_work,
        max_work_range_in_hours=max_time_in_hours,
        work_range_in_seconds=worked,
        work_range_start=start_time.isoformat(),
        work_range_end=all_activities[-1].end_time.isoformat(),
    )

    if worked > max_time_in_hours * HOUR:
        extra["sanction_code"] = NATINF_32083 if night_work else NATINF_11292
        return ComputationResult(success=False, extra=extra)

    return ComputationResult(success=True, extra=extra)


def check_min_work_day_break(activity_groups, regulation_check, business):

    dict_variables = resolve_variables(regulation_check.variables, business)
    MINIMUM_DURATION_INDIVIDUAL_BREAK_IN_MIN = dict_variables[
        "MINIMUM_DURATION_INDIVIDUAL_BREAK_IN_MIN"
    ]
    MINIMUM_DURATION_WORK_IN_HOURS_1 = dict_variables[
        "MINIMUM_DURATION_WORK_IN_HOURS_1"
    ]
    MINIMUM_DURATION_WORK_IN_HOURS_2 = dict_variables[
        "MINIMUM_DURATION_WORK_IN_HOURS_2"
    ]
    MINIMUM_DURATION_BREAK_IN_MIN_1 = dict_variables[
        "MINIMUM_DURATION_BREAK_IN_MIN_1"
    ]
    MINIMUM_DURATION_BREAK_IN_MIN_2 = dict_variables[
        "MINIMUM_DURATION_BREAK_IN_MIN_2"
    ]
    # IMPROVE: we may store a map key-value for these period values

    total_work_duration_s = 0
    total_break_time_s = 0
    latest_work_time = None
    for group in activity_groups:
        total_work_duration_s += group.total_work_duration
        for activity in group.activities:
            if (
                latest_work_time is not None
                and activity.start_time - latest_work_time
                >= timedelta(minutes=MINIMUM_DURATION_INDIVIDUAL_BREAK_IN_MIN)
            ):
                total_break_time_s += (
                    activity.start_time - latest_work_time
                ).total_seconds()
            latest_work_time = activity.end_time

    if total_work_duration_s > MINIMUM_DURATION_WORK_IN_HOURS_1 * HOUR:
        extra = dict(
            total_break_time_in_seconds=total_break_time_s,
            work_range_in_seconds=total_work_duration_s,
            work_range_start=activity_groups[0].start_time.isoformat(),
            sanction_code=SANCTION_CODE,
        )
        if latest_work_time is not None:
            extra["work_range_end"] = latest_work_time.isoformat()

        if (
            total_work_duration_s <= MINIMUM_DURATION_WORK_IN_HOURS_2 * HOUR
            and total_break_time_s < MINIMUM_DURATION_BREAK_IN_MIN_1 * MINUTE
        ):
            extra["min_break_time_in_minutes"] = (
                MINIMUM_DURATION_BREAK_IN_MIN_1
            )
            return ComputationResult(
                success=False,
                extra=extra,
            )
        elif (
            total_work_duration_s > MINIMUM_DURATION_WORK_IN_HOURS_2 * HOUR
            and total_break_time_s < MINIMUM_DURATION_BREAK_IN_MIN_2 * MINUTE
        ):
            extra["min_break_time_in_minutes"] = (
                MINIMUM_DURATION_BREAK_IN_MIN_2
            )
            return ComputationResult(
                success=False,
                extra=extra,
            )

    return ComputationResult(success=True)


def check_max_uninterrupted_work_time(
    activity_groups, regulation_check, business
):

    dict_variables = resolve_variables(regulation_check.variables, business)
    MAXIMUM_DURATION_OF_UNINTERRUPTED_WORK_IN_HOURS = dict_variables[
        "MAXIMUM_DURATION_OF_UNINTERRUPTED_WORK_IN_HOURS"
    ]

    # exit loop if we find a consecutive series of activities with span time > MAXIMUM_DURATION_OF_UNINTERRUPTED_WORK
    now = datetime.now()
    current_uninterrupted_work_duration = 0
    current_uninterrupted_start = None
    latest_work_time = None
    extra = dict(
        max_uninterrupted_work_in_hours=MAXIMUM_DURATION_OF_UNINTERRUPTED_WORK_IN_HOURS
    )
    activity_ids_already_seen = set()

    for group in activity_groups:
        for activity in group.activities:
            if activity.id in activity_ids_already_seen:
                continue
            else:
                activity_ids_already_seen.add(activity.id)

            if activity.type is ActivityType.TRANSFER:
                continue
            if (
                latest_work_time is None
                or activity.start_time > latest_work_time
            ):
                current_uninterrupted_work_duration = 0
                current_uninterrupted_start = activity.start_time
            end_time = (
                activity.end_time if activity.end_time is not None else now
            )
            current_uninterrupted_work_duration += (
                end_time - activity.start_time
            ).total_seconds()
            if (
                current_uninterrupted_work_duration
                > MAXIMUM_DURATION_OF_UNINTERRUPTED_WORK_IN_HOURS * HOUR
            ):
                extra["longest_uninterrupted_work_in_seconds"] = (
                    current_uninterrupted_work_duration
                )
                extra["longest_uninterrupted_work_start"] = (
                    current_uninterrupted_start.isoformat()
                )
                extra["longest_uninterrupted_work_end"] = end_time.isoformat()
                extra["sanction_code"] = SANCTION_CODE
                return ComputationResult(success=False, extra=extra)
            latest_work_time = activity.end_time

    return ComputationResult(success=True, extra=extra)


def check_has_enough_break(activity_groups, regulation_check, business):
    """This method implements new NATINF 35187.

    Replaces/merges check_max_uninterrupted_work_time and check_min_work_day_break which were independent check prior to NATINF 35187
    """
    uninterrupted_result = check_max_uninterrupted_work_time(
        activity_groups=activity_groups,
        regulation_check=regulation_check,
        business=business,
    )
    min_work_day_break_result = check_min_work_day_break(
        activity_groups=activity_groups,
        regulation_check=regulation_check,
        business=business,
    )

    merged_extra = uninterrupted_result.extra | (
        min_work_day_break_result.extra or {}
    )
    merged_extra["sanction_code"] = NATINF_35187

    not_enough_break = not min_work_day_break_result.success
    too_much_uninterrupted_work_time = not uninterrupted_result.success

    merged_extra[EXTRA_NOT_ENOUGH_BREAK] = not_enough_break
    merged_extra[EXTRA_TOO_MUCH_UNINTERRUPTED_WORK_TIME] = (
        too_much_uninterrupted_work_time
    )

    return ComputationResult(
        success=not (not_enough_break or too_much_uninterrupted_work_time),
        extra=merged_extra,
    )


DAILY_REGULATION_CHECKS = {
    RegulationCheckType.MINIMUM_DAILY_REST: [
        check_min_daily_rest,
        filter_work_days_to_current_and_next_day,
    ],
    RegulationCheckType.MAXIMUM_WORK_DAY_TIME: [
        lambda activity_groups, regulation_check, _, business, user: check_max_work_day_time(
            activity_groups, regulation_check, business, user
        ),
        filter_work_days_to_current_day,
    ],
    # this regulation check is now deprecated and should be ignored based on its date_application_end value
    # we keep it here in case we need to back compute regulatory alerts prior to NATINF 35187
    RegulationCheckType.MINIMUM_WORK_DAY_BREAK: [
        lambda activity_groups, regulation_check, _, business, user: check_min_work_day_break(
            activity_groups, regulation_check, business
        ),
        filter_work_days_to_current_day,
    ],
    # same as above
    RegulationCheckType.MAXIMUM_UNINTERRUPTED_WORK_TIME: [
        lambda activity_groups, regulation_check, _, business, user: check_max_uninterrupted_work_time(
            activity_groups, regulation_check, business
        ),
        filter_work_days_to_current_day,
    ],
    RegulationCheckType.ENOUGH_BREAK: [
        lambda activity_groups, regulation_check, _, business, user: check_has_enough_break(
            activity_groups, regulation_check, business
        ),
        filter_work_days_to_current_day,
    ],
}
