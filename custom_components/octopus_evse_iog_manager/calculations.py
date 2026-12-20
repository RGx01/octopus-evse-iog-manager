"""
Core calculation and resolution logic for Octopus EVSE IOG Manager.

All functions are pure — no HA dependencies — making them straightforward to unit test.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta


PLUG_TRUTHY = frozenset(
    {"on", "true", "yes", "1", "home", "connected", "charging", "plugged_in"}
)
PLUG_FALSY = frozenset(
    {"off", "false", "no", "0", "away", "disconnected", "not_connected", "unplugged"}
)


LOCATION_HOME = frozenset({"home", "on", "true"})
LOCATION_UNKNOWN = frozenset({"", "unknown", "unavailable", "none"})

# In the order of datetime.weekday()
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# Used when Octopus's own ready-by time isn't known. The Octopus app offers only
# the morning, so after noon the next one is tomorrow's whatever it is.
DEFAULT_READY_BY = time(12, 0)

# The lowest charge target Octopus accepts (it was 10% until August 2026).
MIN_IOG_TARGET_PERCENT = 5

# Back-off between attempts to write the charge target: 1, 2, 4, 8, 16 and then
# every 30 minutes.
WRITE_RETRY_BASE_SECONDS = 60
WRITE_RETRY_MAX_SECONDS = 1800


def write_retry_delay_seconds(failures: int) -> int:
    """Seconds to wait before the next attempt, after `failures` failed in a row."""
    # The exponent is capped so a long outage can't build a huge integer.
    exponent = min(max(failures, 1) - 1, 10)
    return min(WRITE_RETRY_BASE_SECONDS * 2 ** exponent, WRITE_RETRY_MAX_SECONDS)


def resolve_plug_state(state: str | None) -> bool | None:
    """
    Resolve a plug sensor's raw state string to True / False / None.

    None means *unknown* — the entity is missing, `unavailable`, `unknown`, or
    reports something we don't recognise. Unknown is deliberately NOT the same
    as unplugged: treating a dropout as an unplug resets the charging session
    and causes a spurious re-write of the charge target when the sensor
    recovers. Callers must hold their current state on None.
    """
    if state is None:
        return None
    s = state.strip().lower()
    if s in PLUG_TRUTHY:
        return True
    if s in PLUG_FALSY:
        return False
    return None


def ready_by_name(day: str) -> str:
    """
    The name of a calendar day's entity, as "Ready by Monday".

    Home Assistant lists a device's entities by name, which would put Friday first.
    Each day has one space fewer before it than the last, and as a space sorts ahead
    of any letter that puts them in order. It shows a run of spaces as one.
    """
    return f"Ready by{' ' * (len(WEEKDAYS) - WEEKDAYS.index(day))}{day.capitalize()}"


def parse_ready_by(state: str | None) -> time | None:
    """The time of day in a ready-by entity's state, or None if there isn't one."""
    try:
        return time.fromisoformat(state or "")
    except ValueError:
        return None


def next_ready_day(now: datetime, ready_by: time | None) -> date:
    """
    The day a charge starting now is for: that of the next ready-by time.

    A car plugged in on Monday evening to be ready at 06:00 is charging for
    Tuesday. `now` must be in local time.
    """
    tomorrow = now.time() >= (ready_by or DEFAULT_READY_BY)
    return now.date() + timedelta(days=tomorrow)


def new_day_is_due(
    charged_for: date, next_day: date, written_soc: float | None, current_soc: float | None
) -> bool:
    """
    True if a vehicle still plugged in should be given the next day's target.

    `written_soc` is the SoC its last target was worked out from, or None if that
    target asked for no charge. After one that did, a SoC that still reads the same
    is out of date (the car is asleep), and would ask for the same charge again.
    """
    return next_day > charged_for and current_soc is not None and current_soc != written_soc


def resolve_at_home(state: str | None) -> bool | None:
    """
    Resolve a location entity's state to True (home) / False (away) / None.

    Car integrations agree on "home" but not on the rest: "not_home", "away", a
    zone's name, a town. So anything that is neither home nor unknown is away.
    """
    s = (state or "").strip().lower()
    if s in LOCATION_UNKNOWN:
        return None
    return s in LOCATION_HOME


def resolve_plugged_in_here(
    plugged_in: bool | None, at_home: bool | None, session_done: bool
) -> bool | None:
    """
    Combine "plugged in somewhere" with "at home" into "plugged in at home".

    Once a session's target has been written only unplugging ends it, so that a
    location which drifts or drops out can't cause it to be written again.
    """
    if not plugged_in or session_done:
        return plugged_in
    return at_home


def calculate_charging_time(
    battery_kwh: float,
    current_soc_percent: float,
    desired_soc_percent: float,
    charger_power_kw: float,
    charging_loss_percent: float,
    rate_limit_soc_percent: float = 100.0,
    rate_limit_power_kw: float = 0.0,
) -> dict:
    """
    Estimate charging time using a two-phase (single-knee) model.

    Phase 1 — from current SoC up to the rate-limit knee — charges at the
              charger power.
    Phase 2 — from the knee up to the desired SoC — charges at the reduced
              rate_limit_power_kw.

    If rate_limit_soc_percent is 100 (the default), there is no knee: the whole
    charge happens at charger power and rate_limit_power_kw is ignored.

    Charging losses inflate the grid energy, so the effective energy delivered
    to the battery per hour is power × (1 − loss), which lengthens the time.

    Returns a dict with total hours, per-phase hours, and the knee used.
    All times are wall-clock hours to move charge into the battery.

    Args:
        battery_kwh:             Usable battery capacity of the vehicle.
        current_soc_percent:     Current SoC (0–100).
        desired_soc_percent:     Target SoC (0–100).
        charger_power_kw:        Charger power below the knee (kW).
        charging_loss_percent:   AC→DC / thermal losses (%).
        rate_limit_soc_percent:  SoC at which the vehicle tapers (default 100 = no taper).
        rate_limit_power_kw:     Reduced power above the knee (kW). Ignored if knee is 100.
    """
    current = max(0.0, min(100.0, current_soc_percent))
    desired = max(0.0, min(100.0, desired_soc_percent))
    knee = max(0.0, min(100.0, rate_limit_soc_percent))

    efficiency = 1.0 - charging_loss_percent / 100.0
    if efficiency <= 0:
        efficiency = 1.0  # guard against nonsensical 100% loss

    if desired <= current or battery_kwh <= 0:
        return {
            "total_hours": 0.0,
            "phase1_hours": 0.0,
            "phase2_hours": 0.0,
            "knee_soc_percent": round(knee, 1),
            "phase1_kwh": 0.0,
            "phase2_kwh": 0.0,
        }

    def phase_time(soc_from: float, soc_to: float, power_kw: float) -> tuple[float, float]:
        """Return (hours, battery_kwh) for a SoC span at a given power."""
        span = max(0.0, soc_to - soc_from)
        kwh = (span / 100.0) * battery_kwh
        if power_kw <= 0 or kwh <= 0:
            return 0.0, kwh
        # Effective delivered power into the battery after losses
        hours = kwh / (power_kw * efficiency)
        return hours, kwh

    # No taper if knee is at/above 100 or at/below current (or reduced power unset)
    taper_active = knee < 100.0 and rate_limit_power_kw > 0

    if not taper_active:
        h1, k1 = phase_time(current, desired, charger_power_kw)
        h2, k2 = 0.0, 0.0
    else:
        # Phase 1: current → min(knee, desired) at charger power
        phase1_end = min(knee, desired)
        h1, k1 = phase_time(current, phase1_end, charger_power_kw)
        # Phase 2: max(knee, current) → desired at reduced power (only if desired above knee)
        phase2_start = max(knee, current)
        h2, k2 = phase_time(phase2_start, desired, rate_limit_power_kw)

    total = h1 + h2
    return {
        "total_hours": round(total, 3),
        "phase1_hours": round(h1, 3),
        "phase2_hours": round(h2, 3),
        "knee_soc_percent": round(knee, 1),
        "phase1_kwh": round(k1, 3),
        "phase2_kwh": round(k2, 3),
    }


def calculate_required_energy(
    battery_kwh: float,
    current_soc_percent: float,
    desired_soc_percent: float,
    charging_loss_percent: float,
) -> dict:
    """
    Calculate the energy involved in charging from current to desired SoC.

    net_kwh   — energy stored in the battery (DC)
    gross_kwh — energy drawn from the grid (AC, net + losses)
    loss_kwh  — energy lost to heat / conversion inefficiency

    Used for informational sensors only. Does NOT affect the IOG target %.
    """
    current_soc_percent = max(0.0, min(100.0, current_soc_percent))
    desired_soc_percent = max(0.0, min(100.0, desired_soc_percent))
    soc_delta = max(0.0, desired_soc_percent - current_soc_percent)

    net_kwh = (soc_delta / 100.0) * battery_kwh
    efficiency = 1.0 - charging_loss_percent / 100.0
    multiplier = 1.0 / efficiency if efficiency > 0 else float("inf")
    gross_kwh = net_kwh * multiplier
    loss_kwh = gross_kwh - net_kwh

    return {
        "net_kwh": round(net_kwh, 3),
        "gross_kwh": round(gross_kwh, 3),
        "loss_kwh": round(loss_kwh, 3),
        "soc_delta_percent": round(soc_delta, 1),
    }


def calculate_iog_target_percent(
    current_soc_percent: float,
    desired_soc_percent: float,
    vehicle_battery_kwh: float,
    registered_battery_kwh: float,
) -> int:
    """
    Calculate the integer target % to set on the Octopus Intelligent Go
    'charge target' number entity.

    IOG expresses its charge target as a % of the *registered* battery size
    (the battery size Octopus has on record for the IOG tariff/EVSE). When a
    vehicle with a different battery size is plugged in, the energy required
    must be re-expressed as a percentage of the registered capacity — NOT
    the plugged-in vehicle's own capacity.

    Formula (matches the proven reference logic):
        kwh_needed   = (desired% - current%) / 100 × vehicle_battery_kwh
        iog_target%  = kwh_needed / registered_battery_kwh × 100

    Note this does NOT add current_soc_percent into the result — the IOG
    target is purely "how much energy (as % of registered capacity) should
    be dispatched", not an absolute SoC on the registered battery's own scale.

    Octopus takes whole numbers only. A fraction is rounded up, so that the car is
    never asked for less than it needs.

    Args:
        current_soc_percent:     Current SoC of the plugged-in vehicle (0–100).
        desired_soc_percent:     Desired SoC of the plugged-in vehicle (0–100).
        vehicle_battery_kwh:     Usable battery capacity of the plugged-in vehicle.
        registered_battery_kwh:  Battery size Octopus has registered for IOG.
    """
    current_soc_percent = max(0.0, min(100.0, current_soc_percent))
    desired_soc_percent = max(0.0, min(100.0, desired_soc_percent))
    soc_delta = max(0.0, desired_soc_percent - current_soc_percent)

    kwh_needed = (soc_delta / 100.0) * vehicle_battery_kwh
    target_percent = (kwh_needed / registered_battery_kwh) * 100.0
    target_percent = max(float(MIN_IOG_TARGET_PERCENT), min(100.0, target_percent))

    # Rounded first, or a float error such as 55.00000000000001 would add 1%
    return math.ceil(round(target_percent, 6))


def select_active_vehicle(vehicles: list[dict]) -> dict | None:
    """
    Return the plugged-in vehicle with the largest energy deficit.
    Returns None if no vehicle is plugged in with a valid SoC.
    """
    plugged_in = [
        v for v in vehicles
        if v.get("plugged_in") and v.get("current_soc") is not None
    ]

    if not plugged_in:
        return None

    if len(plugged_in) == 1:
        return plugged_in[0]

    def deficit_kwh(v: dict) -> float:
        delta = max(0.0, v["desired_soc"] - v["current_soc"])
        return (delta / 100.0) * v["battery_kwh"]

    return max(plugged_in, key=deficit_kwh)