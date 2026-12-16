"""
Update coordinator for Octopus EVSE IOG Manager.

State machine per vehicle:
  IDLE       → plug detected → WAITING (stabilisation delay)
  WAITING    → delay elapsed + SoC valid → target written → TARGET_SET
  WAITING    → write failed → WAITING (retried with exponential back-off)
  TARGET_SET → unplugged → IDLE
  TARGET_SET → recalculate button → WAITING (re-triggers flow)
  TARGET_SET → ready-by time passes, calendar on → WAITING (the next day's target)

The session state is persisted, so a restart, upgrade or config reload restores
TARGET_SET rather than re-running the write for a car that is already sorted.

The state machine does not run until the number and switch entities have
restored the user's values: before that the coordinator only holds defaults.

Desired SoC:
  One flat value, or the calendar's for the day the charge is for: the day of
  Octopus's next ready-by time, not the day the car is plugged in. Read when the
  target is written: once per session, or with the calendar once per day, as a car
  left plugged in is given the next day's after each ready-by time. That needs a
  SoC sensor, and one that has changed since the last charge was asked for.

Manual SoC bypass:
  When a vehicle's SoC is provided manually (no sensor configured), pressing
  recalculate skips the stabilisation delay and writes immediately.

SoC resolution:
  sensor value if configured AND available; the last one it gave if it is now
  unavailable; None if it has never given one. Manual number only when no sensor
  is set. A car asleep at home can't report, so its last SoC is the right one.
  The target is written once, at the end of the stabilisation delay, and is not
  corrected if the car reports a different SoC later.

Plug resolution (tri-state):
  True / False from the plug sensor, or None when it is unavailable or
  unrecognised. None means "unknown" and holds the current state — it is never
  treated as unplugged, so a sensor dropout can't reset a session. Nor can what
  the car first says on its return: an unplug that follows a dropout counts only
  once it has lasted for the stabilisation delay.

Location (optional):
  A car must be at home as well as plugged in to start a session or be written
  for. Away counts as not plugged in, unknown holds. Once the target has been
  written only an unplug ends the session, so the location can drift.

Manual Plugged In:
  For a car with no plug sensor, or one asleep that hasn't reported the plug-in.
  On means plugged in at home, whatever the car's sensors say. It ends when a
  sensor that had come to agree with it says otherwise, or another car is
  plugged in.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.number import SERVICE_SET_VALUE
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .calculations import (
    WEEKDAYS,
    calculate_charging_time,
    calculate_iog_target_percent,
    calculate_required_energy,
    new_day_is_due,
    next_ready_day,
    parse_ready_by,
    resolve_at_home,
    resolve_plug_state,
    resolve_plugged_in_here,
    write_retry_delay_seconds,
)
from .const import (
    CONF_CHARGING_LOSS_PERCENT,
    CONF_DRY_RUN,
    CONF_PLUG_STABILISATION_DELAY,
    CONF_REGISTERED_BATTERY_KWH,
    CONF_VEHICLE_BATTERY_KWH,
    CONF_VEHICLE_CHARGING_LOSS_PERCENT,
    CONF_VEHICLE_LOCATION_SENSOR,
    CONF_VEHICLE_MAX_CHARGER_POWER_KW,
    CONF_VEHICLE_NAME,
    CONF_VEHICLE_PLUG_SENSOR,
    CONF_VEHICLE_RATE_LIMIT_POWER_KW,
    CONF_VEHICLE_RATE_LIMIT_SOC_PERCENT,
    CONF_VEHICLE_SOC_SENSOR,
    CONF_VEHICLES,
    DEFAULT_CHARGING_LOSS_PERCENT,
    DEFAULT_DESIRED_SOC_PERCENT,
    DEFAULT_DRY_RUN,
    DEFAULT_MANUAL_SOC_PERCENT,
    DEFAULT_MAX_CHARGER_POWER_KW,
    DEFAULT_PLUG_STABILISATION_DELAY,
    DEFAULT_RATE_LIMIT_POWER_KW,
    DEFAULT_RATE_LIMIT_SOC_PERCENT,
    DEFAULT_REGISTERED_BATTERY_KWH,
    DOMAIN,
    IOG_READY_BY_ENTITY_PREFIX,
    IOG_READY_BY_ENTITY_SUFFIX,
    IOG_TARGET_ENTITY_PREFIX,
    IOG_TARGET_ENTITY_SUFFIX,
    IOG_TARGET_SOC_ENTITY,
    SCAN_INTERVAL_SECONDS,
    SIGNAL_MANUAL_PLUG_UPDATED,
    STATE_IDLE,
    STATE_TARGET_SET,
    STATE_WAITING,
)

_LOGGER = logging.getLogger(__name__)

# Session state persistence
STORAGE_VERSION = 1
SESSION_SAVE_DELAY_SECONDS = 5


def _safe_float(value: Any, fallback: float | None = None) -> float | None:
    if value in (None, "unknown", "unavailable", ""):
        return fallback
    try:
        return float(value)
    except (ValueError, TypeError):
        return fallback


class OctopusIOGCoordinator(DataUpdateCoordinator):
    """Coordinator implementing the plug-in state machine."""

    def __init__(self, hass: HomeAssistant, config_data: dict, entry_id: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self._config = config_data
        self._entry_id = entry_id

        # Session state survives restarts, upgrades and config reloads so that a
        # car already in TARGET_SET does not get its target rewritten.
        self._store: Store = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.sessions"
        )

        # State machine — keyed by vehicle name. While a write is being retried
        # the entry also holds "write_failures" and "retry_at"; both go when the
        # entry is replaced by an unplug or a recalculate. Neither is persisted,
        # so a restart tries again straight away. Once the target is written it
        # holds "ready_day", the date that charge is for, and "written_soc", the
        # SoC it was worked out from (None if no charge was needed).
        self._vehicle_states: dict[str, dict] = {}

        # Tracks when each vehicle was first seen plugged in, for
        # most-recent-wins conflict resolution across sensors
        self._plug_seen_at: dict[str, datetime] = {}

        # Vehicles whose plug sensor dropped out during a session and hasn't since
        # said "plugged in", with when it began saying "unplugged" (None: not yet)
        self._plug_dropped_out: dict[str, datetime | None] = {}

        # The last SoC each vehicle's sensor gave, for when it goes unavailable
        self._last_soc: dict[str, float] = {}

        # For each vehicle whose manual switch is on, which of its sensors have
        # since agreed with it ("plug", "location")
        self._switch_agreed: dict[str, set[str]] = {}

        names = [v.get(CONF_VEHICLE_NAME, "EV") for v in config_data.get(CONF_VEHICLES, [])]

        # User-settable values, seeded with defaults then overwritten by entities
        self._desired_soc: dict[str, float] = {n: DEFAULT_DESIRED_SOC_PERCENT for n in names}
        self._use_calendar: dict[str, bool] = {n: False for n in names}
        self._calendar_soc: dict[str, dict[str, float]] = {n: {} for n in names}
        self._manual_soc: dict[str, float] = {n: DEFAULT_MANUAL_SOC_PERCENT for n in names}
        self._manual_plugged_in: dict[str, bool] = {n: False for n in names}

        # The target last written for each vehicle still plugged in. Outlives the
        # session state's return to WAITING, as it is still the one in Octopus.
        self._written_target: dict[str, int] = {}

        # Set once the entities have restored the user's saved values. The first
        # refresh runs before that, with nothing but defaults to go on.
        self._entities_restored = False

        # Cached BCD Octopus target entity id (discovered by pattern match)
        self._resolved_target_entity: str | None = None

        # Per-vehicle computed results { name: {"target": int, "calc": dict} }
        # Continuously refreshed for sensor-SoC vehicles; refreshed on button
        # press for manual-SoC vehicles.
        self._vehicle_calc: dict[str, dict] = {}

        # Set of vehicle names for which a manual recalculation has been
        # requested (via the recalculate button on a manual-SoC vehicle).
        self._manual_calc_requested: set[str] = set()

    # ------------------------------------------------------------------
    # Session persistence
    # ------------------------------------------------------------------

    async def async_load_session_state(self) -> None:
        """
        Restore per-vehicle session state saved before the last shutdown.

        Without this, every restart, upgrade or config reload starts from IDLE
        and re-writes the charge target for a car that is already plugged in and
        already sorted. Called once during setup, before the first refresh.
        """
        try:
            data = await self._store.async_load()
        except Exception:  # pragma: no cover - corrupt store shouldn't block setup
            _LOGGER.warning("Could not read saved session state — starting fresh", exc_info=True)
            return

        if not data:
            _LOGGER.debug("No saved session state — starting fresh")
            return

        for name, vs in (data.get("vehicles") or {}).items():
            detected_raw = vs.get("plug_detected_at")
            detected = dt_util.parse_datetime(detected_raw) if detected_raw else None
            self._vehicle_states[name] = {
                "state": vs.get("state", STATE_IDLE),
                "plug_detected_at": detected,
            }
            if vs.get("ready_day"):
                self._vehicle_states[name]["ready_day"] = date.fromisoformat(vs["ready_day"])
                self._vehicle_states[name]["written_soc"] = vs.get("written_soc")
            if vs.get("target") is not None:
                self._written_target[name] = vs["target"]
            if vs.get("last_soc") is not None:
                self._last_soc[name] = vs["last_soc"]
            self._switch_agreed[name] = set(vs.get("switch_agreed") or ())
            seen_raw = vs.get("plug_seen_at")
            seen = dt_util.parse_datetime(seen_raw) if seen_raw else None
            if seen is not None:
                self._plug_seen_at[name] = seen
            _LOGGER.debug("Restored '%s': state=%s", name, vs.get("state"))

    @property
    def entities_restored(self) -> bool:
        """False during start-up, when the desired SoCs are still the defaults."""
        return self._entities_restored

    @callback
    def async_entities_restored(self) -> None:
        """
        Start the state machine, now the entities have restored their values.

        The figures cached by the first refresh came from the defaults, so they
        are dropped and worked out again.
        """
        self._entities_restored = True
        self._vehicle_calc.clear()
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _session_payload(self) -> dict:
        """Build the JSON-serialisable session snapshot for the store."""
        vehicles = {}
        for name, vs in self._vehicle_states.items():
            detected = vs.get("plug_detected_at")
            seen = self._plug_seen_at.get(name)
            ready_day = vs.get("ready_day")
            vehicles[name] = {
                "state": vs.get("state", STATE_IDLE),
                "plug_detected_at": detected.isoformat() if detected else None,
                "plug_seen_at": seen.isoformat() if seen else None,
                "target": self._written_target.get(name),
                "last_soc": self._last_soc.get(name),
                "ready_day": ready_day.isoformat() if ready_day else None,
                "written_soc": vs.get("written_soc"),
                "switch_agreed": sorted(self._switch_agreed.get(name, ())),
            }
        return {"vehicles": vehicles}

    @callback
    def _schedule_session_save(self) -> None:
        """Queue a debounced save — state changes are infrequent but bursty."""
        self._store.async_delay_save(self._session_payload, SESSION_SAVE_DELAY_SECONDS)

    async def async_save_session_state_now(self) -> None:
        """Write the session snapshot immediately (used on unload/reload)."""
        try:
            await self._store.async_save(self._session_payload())
        except Exception:  # pragma: no cover - never block teardown
            _LOGGER.warning("Could not save session state", exc_info=True)

    # ------------------------------------------------------------------
    # Public API used by number/switch/button entities
    # ------------------------------------------------------------------

    def get_desired_soc(self, vehicle_name: str) -> float:
        return self._desired_soc.get(vehicle_name, DEFAULT_DESIRED_SOC_PERCENT)

    def set_desired_soc(self, vehicle_name: str, value: float) -> None:
        self._desired_soc[vehicle_name] = value
        _LOGGER.debug("Desired SoC for '%s' set to %.0f%%", vehicle_name, value)

    def set_use_calendar(self, vehicle_name: str, value: bool) -> None:
        self._use_calendar[vehicle_name] = value
        _LOGGER.debug("Calendar SoC for '%s' turned %s", vehicle_name, "on" if value else "off")

    def set_calendar_soc(self, vehicle_name: str, day: str, value: float) -> None:
        self._calendar_soc.setdefault(vehicle_name, {})[day] = value
        _LOGGER.debug("Calendar SoC for '%s' on %s set to %.0f%%", vehicle_name, day, value)

    def get_manual_soc(self, vehicle_name: str) -> float:
        return self._manual_soc.get(vehicle_name, DEFAULT_MANUAL_SOC_PERCENT)

    def set_manual_soc(self, vehicle_name: str, value: float) -> None:
        self._manual_soc[vehicle_name] = value
        _LOGGER.debug("Manual SoC for '%s' set to %.0f%%", vehicle_name, value)

    def get_manual_plugged_in(self, vehicle_name: str) -> bool:
        return self._manual_plugged_in.get(vehicle_name, False)

    def seed_manual_plugged_in(self, vehicle_name: str, value: bool) -> None:
        """
        Seed a manual plug state at startup WITHOUT triggering the
        one-at-a-time cascade.

        If a restored ON state would result in two vehicles being ON at once,
        keep only the first and drop the rest — a stale restored state
        shouldn't silently win over an already-restored one. Enforcement
        proper only happens on live user interaction via set_manual_plugged_in.
        """
        if value and any(self._manual_plugged_in.values()):
            already_on = next(
                (n for n, on in self._manual_plugged_in.items() if on), None
            )
            _LOGGER.warning(
                "Restored '%s' as plugged in, but '%s' is already on. Keeping "
                "'%s' — only one vehicle can be plugged in at a time.",
                vehicle_name, already_on, already_on,
            )
            self._manual_plugged_in[vehicle_name] = False
        else:
            self._manual_plugged_in[vehicle_name] = value

    def set_manual_plugged_in(self, vehicle_name: str, value: bool) -> None:
        """
        Set a vehicle's manual plugged-in state.

        Enforces one-at-a-time: turning a switch ON turns every other manual
        switch OFF (radio-button behaviour), since a single EVSE can only have
        one vehicle plugged in. Switch entities listen for the dispatched
        signal to update their own UI state.
        """
        self._switch_agreed.pop(vehicle_name, None)
        if value:
            # A new plug-in, so it wins over any other vehicle's earlier one
            self._plug_seen_at.pop(vehicle_name, None)
            for other in self._manual_plugged_in:
                self._manual_plugged_in[other] = (other == vehicle_name)
            _LOGGER.debug(
                "Manual plugged-in set to '%s' (all others forced off)", vehicle_name
            )
        else:
            self._manual_plugged_in[vehicle_name] = False
            _LOGGER.debug("Manual plugged-in for '%s' set to False", vehicle_name)

        # Tell switch entities to re-read their state from the coordinator
        async_dispatcher_send(self.hass, SIGNAL_MANUAL_PLUG_UPDATED)
        self.hass.async_create_task(self.async_request_refresh())

    def get_session_state(self, vehicle_name: str) -> str:
        return self._vehicle_states.get(vehicle_name, {}).get("state", STATE_IDLE)

    def _vehicle_config(self, vehicle_name: str) -> dict | None:
        for vcfg in self._config.get(CONF_VEHICLES, []):
            if vcfg.get(CONF_VEHICLE_NAME) == vehicle_name:
                return vcfg
        return None

    def request_recalculate(self, vehicle_name: str | None = None) -> None:
        """
        Trigger a recalculation.

        Always recomputes the would-be Intelligent Charge Target and energy
        figures for the vehicle, regardless of plug state — pressing the button
        updates the informational sensors even when nothing is plugged in.

        For the *actual write* to Octopus, the state machine still gates on
        plug state, stabilisation delay and dry-run. Manual-SoC vehicles skip
        the stabilisation delay; sensor-SoC vehicles reset to WAITING so the
        sensor value can settle first.
        """
        targets = [vehicle_name] if vehicle_name else list(self._manual_soc.keys())
        for name in targets:
            # Flag a manual recalculation so the would-be sensors refresh even
            # for manual-SoC vehicles (which otherwise don't recompute per-poll).
            self._manual_calc_requested.add(name)

            uses_manual = self._soc_is_manual(name)
            if uses_manual:
                _LOGGER.info("Recalculate (manual SoC) for '%s' — immediate", name)
                self._vehicle_states[name] = {
                    "state": STATE_WAITING,
                    "plug_detected_at": dt_util.utcnow() - timedelta(days=1),  # force delay elapsed
                }
            else:
                _LOGGER.info("Recalculate (sensor SoC) for '%s' — resetting to WAITING", name)
                self._vehicle_states[name] = {
                    "state": STATE_WAITING,
                    "plug_detected_at": dt_util.utcnow(),
                }
        self._schedule_session_save()
        self.hass.async_create_task(self.async_request_refresh())

    # ------------------------------------------------------------------
    # Resolution helpers
    # ------------------------------------------------------------------

    def _soc_is_manual(self, vehicle_name: str) -> bool:
        """
        True if this vehicle's SoC comes from manual entry — i.e. no SoC sensor
        is configured.

        This is deliberately config-based, not based on whether the sensor
        happens to be available right now. A vehicle with a configured-but-
        currently-unavailable sensor is NOT a manual vehicle: its SoC resolves
        to None and we wait for a real reading rather than writing a target from
        a manual number the user may never have set.
        """
        vcfg = self._vehicle_config(vehicle_name)
        if not vcfg:
            return True
        return not vcfg.get(CONF_VEHICLE_SOC_SENSOR)

    def _ready_by(self) -> time | None:
        """Octopus's ready-by time, or None if it isn't known."""
        target = self._resolve_iog_target_entity()
        if target is None:
            return None
        device = target.removeprefix(IOG_TARGET_ENTITY_PREFIX).removesuffix(
            IOG_TARGET_ENTITY_SUFFIX
        )
        return parse_ready_by(
            self._get_state(f"{IOG_READY_BY_ENTITY_PREFIX}{device}{IOG_READY_BY_ENTITY_SUFFIX}")
        )

    def _next_ready_day(self) -> date:
        return next_ready_day(dt_util.now(), self._ready_by())

    def _new_day_is_due(self, v: dict, vs: dict) -> bool:
        """Whether a vehicle whose target is set should be given the next day's."""
        if not self._use_calendar.get(v["name"]) or v["soc_source"] == "manual":
            return False
        next_day = self._next_ready_day()
        if "ready_day" not in vs:
            # Set by a version that didn't record it: count from here
            vs["ready_day"], vs["written_soc"] = next_day, v["current_soc"]
            self._schedule_session_save()
        return new_day_is_due(vs["ready_day"], next_day, vs["written_soc"], v["current_soc"])

    def _resolve_desired_soc(self, vehicle_name: str) -> tuple[float, str]:
        """Return (desired SoC, source), where source is 'flat' or a weekday."""
        if self._use_calendar.get(vehicle_name):
            day = WEEKDAYS[self._next_ready_day().weekday()]
            days = self._calendar_soc.get(vehicle_name, {})
            return days.get(day, DEFAULT_DESIRED_SOC_PERCENT), day
        return self._desired_soc.get(vehicle_name, DEFAULT_DESIRED_SOC_PERCENT), "flat"

    def _resolve_soc(self, vehicle_name: str) -> tuple[float | None, str]:
        """
        Return (soc, source) where source is 'sensor', 'last_known',
        'sensor_unavailable' or 'manual'.

        If a SoC sensor is configured but currently unavailable we return the
        last value it gave, or None if there has never been one. Never the manual
        value: a sensor dropout could then produce a charge target computed from a
        number the user never entered — callers must refuse to write on None.
        """
        vcfg = self._vehicle_config(vehicle_name)
        soc_entity = vcfg.get(CONF_VEHICLE_SOC_SENSOR) if vcfg else None
        if soc_entity:
            sensor_soc = _safe_float(self._get_state(soc_entity))
            if sensor_soc is not None:
                if self._last_soc.get(vehicle_name) != sensor_soc:
                    self._last_soc[vehicle_name] = sensor_soc
                    self._schedule_session_save()
                return sensor_soc, "sensor"
            if vehicle_name in self._last_soc:
                return self._last_soc[vehicle_name], "last_known"
            return None, "sensor_unavailable"
        return self._manual_soc.get(vehicle_name, DEFAULT_MANUAL_SOC_PERCENT), "manual"

    def _resolve_plugged_in(self, vehicle_name: str) -> bool | None:
        """
        Return what the vehicle's own sensors say: True / False / None, where None
        means *unknown*. The manual switch overrides this.

        Plug sensor if configured; otherwise a lone vehicle is treated as always
        connected (nothing to disambiguate against), else not plugged in.
        Unknown only ever comes from an unavailable or unrecognised sensor, and
        holds the current state rather than resetting the session.
        """
        vcfg = self._vehicle_config(vehicle_name)
        plug_entity = vcfg.get(CONF_VEHICLE_PLUG_SENSOR) if vcfg else None
        if plug_entity:
            return self._doubt_unplug_after_dropout(
                vehicle_name, resolve_plug_state(self._get_state(plug_entity))
            )
        if len(self._config.get(CONF_VEHICLES, [])) <= 1:
            return True
        return False

    def _doubt_unplug_after_dropout(
        self, vehicle_name: str, plugged_in: bool | None
    ) -> bool | None:
        """
        Return the plug state, but unknown for an unplug that follows a dropout
        until it has lasted for the stabilisation delay.

        A car coming back online may say "unplugged" before it says "plugged in".
        Believing that would end the session and write its target again, part-way
        through the charge.
        """
        in_session = (
            vehicle_name in self._plug_seen_at
            or self.get_session_state(vehicle_name) != STATE_IDLE
        )
        if in_session and plugged_in is None:
            self._plug_dropped_out[vehicle_name] = None
            return None
        if in_session and plugged_in is False and vehicle_name in self._plug_dropped_out:
            now = dt_util.utcnow()
            since = self._plug_dropped_out[vehicle_name] or now
            self._plug_dropped_out[vehicle_name] = since
            if now - since < timedelta(minutes=self._stabilisation_delay_minutes()):
                return None
        self._plug_dropped_out.pop(vehicle_name, None)
        return plugged_in

    def _turn_off_manual_switch(self, vehicle_name: str, why: str) -> None:
        _LOGGER.info("Turning off Manual Plugged In for '%s' — %s", vehicle_name, why)
        self._manual_plugged_in[vehicle_name] = False
        self._switch_agreed.pop(vehicle_name, None)
        async_dispatcher_send(self.hass, SIGNAL_MANUAL_PLUG_UPDATED)

    def _manual_switch_holds(
        self, vehicle_name: str, plugged_in: bool | None, at_home: bool | None
    ) -> bool:
        """
        True if the manual switch is on and still stands.

        It is there for a car whose sensors haven't caught up, so one that says
        "unplugged" or "away" doesn't end it until it has first agreed: going
        from plugged in to unplugged, or from home to away, is real news.
        """
        if not self._manual_plugged_in.get(vehicle_name):
            return False
        agreed = self._switch_agreed.setdefault(vehicle_name, set())
        for sensor, value in (("plug", plugged_in), ("location", at_home)):
            if value is False and sensor in agreed:
                self._turn_off_manual_switch(
                    vehicle_name, "unplugged" if sensor == "plug" else "away from home"
                )
                return False
            if value is True and sensor not in agreed:
                agreed.add(sensor)
                self._schedule_session_save()
        return True

    def _resolve_location(self, vcfg: dict) -> str | None:
        """'home', 'away' or 'unknown'; None if no location sensor is configured."""
        entity = vcfg.get(CONF_VEHICLE_LOCATION_SENSOR)
        if not entity:
            return None
        at_home = resolve_at_home(self._get_state(entity))
        return {True: "home", False: "away", None: "unknown"}[at_home]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _stabilisation_delay_minutes(self) -> int:
        return int(self._config.get(
            CONF_PLUG_STABILISATION_DELAY, DEFAULT_PLUG_STABILISATION_DELAY
        ))

    def _registered_battery_kwh(self) -> float:
        return float(
            self._config.get(CONF_REGISTERED_BATTERY_KWH, DEFAULT_REGISTERED_BATTERY_KWH)
        )

    def _get_state(self, entity_id: str) -> str | None:
        state = self.hass.states.get(entity_id)
        return state.state if state else None

    def _enforce_single_plugged_in(self, vehicles: list[dict]) -> str | None:
        """
        Enforce the physical reality that only one vehicle can be plugged into
        a single EVSE at a time.

        Manual switches already self-enforce via set_manual_plugged_in (radio
        button). This handles the sensor case: if more than one vehicle reads
        as plugged in, keep only the most-recently-detected one and force the
        rest to plugged_in=False for this tick. One whose sensor has dropped out
        mid-session still counts, so another can replace it only by being plugged
        in later.

        "Most recent" uses each vehicle's first-seen-plugged-in timestamp,
        tracked in self._plug_seen_at. Returns the name of the dropped
        vehicle(s) as a status hint, or None if no conflict.
        """
        now = dt_util.utcnow()

        # Maintain first-seen timestamps. Unknown keeps its timestamp, or a car
        # whose sensor drops out and returns would look like the latest arrival.
        currently_plugged = [v["name"] for v in vehicles if v["plugged_in"] is True]
        for v in vehicles:
            if v["plugged_in"] is False:
                self._plug_seen_at.pop(v["name"], None)
        for name in currently_plugged:
            if name not in self._plug_seen_at:
                self._plug_seen_at[name] = now
                self._schedule_session_save()

        currently_plugged += [
            v["name"] for v in vehicles
            if v["plugged_in"] is None
            and v["name"] in self._plug_seen_at
            and self.get_session_state(v["name"]) != STATE_IDLE
        ]

        if len(currently_plugged) <= 1:
            return None

        # Conflict — pick the most recently plugged in (largest timestamp)
        winner = max(currently_plugged, key=lambda n: self._plug_seen_at.get(n, now))
        dropped = [n for n in currently_plugged if n != winner]

        _LOGGER.warning(
            "Multiple vehicles count as plugged in (%s). Keeping most recent '%s', "
            "ignoring: %s. Only one vehicle can use the EVSE at a time.",
            ", ".join(currently_plugged), winner, ", ".join(dropped),
        )

        for v in vehicles:
            if v["name"] in dropped:
                v["plugged_in"] = False
                if self._manual_plugged_in.get(v["name"]):
                    self._turn_off_manual_switch(v["name"], f"'{winner}' is plugged in")

        return winner

    def _connected_vehicle(self, summaries: list[dict]) -> dict | None:
        """
        The vehicle plugged in at home, if any. One whose sensors have dropped out
        mid-session still is, as the session is held.
        """
        for plugged_in in (True, None):
            for v in summaries:
                if v["plugged_in"] is plugged_in and (
                    plugged_in or v["session_state"] != STATE_IDLE
                ):
                    return v
        return None

    def _build_vehicle_list(self) -> list[dict]:
        result = []
        for vcfg in self._config.get(CONF_VEHICLES, []):
            name = vcfg.get(CONF_VEHICLE_NAME, "EV")
            current_soc, soc_source = self._resolve_soc(name)
            desired_soc, desired_soc_source = self._resolve_desired_soc(name)
            plugged_in = self._resolve_plugged_in(name)
            location = self._resolve_location(vcfg)
            at_home = {"home": True, "away": False}.get(location)
            if self._manual_switch_holds(name, plugged_in, at_home):
                plugged_in = True
            elif location is not None:
                plugged_in = resolve_plugged_in_here(
                    plugged_in,
                    at_home,
                    session_done=self.get_session_state(name) == STATE_TARGET_SET,
                )

            # Per-vehicle charging loss (moved from global in 1.2.0). Fall back
            # to the old global value if present, then the default, so existing
            # configs keep working until re-saved.
            charging_loss = float(
                vcfg.get(
                    CONF_VEHICLE_CHARGING_LOSS_PERCENT,
                    self._config.get(CONF_CHARGING_LOSS_PERCENT, DEFAULT_CHARGING_LOSS_PERCENT),
                )
            )
            rate_limit_soc = float(
                vcfg.get(CONF_VEHICLE_RATE_LIMIT_SOC_PERCENT, DEFAULT_RATE_LIMIT_SOC_PERCENT)
            )
            rate_limit_power = float(
                vcfg.get(CONF_VEHICLE_RATE_LIMIT_POWER_KW, DEFAULT_RATE_LIMIT_POWER_KW)
            )
            # Per-vehicle charger power (moved from global). Fall back to the old
            # global key, then the default, so pre-1.2.0-final configs still work.
            charger_power = float(
                vcfg.get(
                    CONF_VEHICLE_MAX_CHARGER_POWER_KW,
                    self._config.get("typical_max_charger_power_kw", DEFAULT_MAX_CHARGER_POWER_KW),
                )
            )

            result.append({
                "name": name,
                "battery_kwh": float(vcfg.get(CONF_VEHICLE_BATTERY_KWH, 60)),
                "current_soc": current_soc,
                "soc_source": soc_source,
                "plugged_in": plugged_in,
                "desired_soc": desired_soc,
                "desired_soc_source": desired_soc_source,
                "charging_loss": charging_loss,
                "rate_limit_soc": rate_limit_soc,
                "rate_limit_power": rate_limit_power,
                "charger_power": charger_power,
                "has_soc_sensor": bool(vcfg.get(CONF_VEHICLE_SOC_SENSOR)),
                "has_plug_sensor": bool(vcfg.get(CONF_VEHICLE_PLUG_SENSOR)),
                "location": location,
            })
        return result

    def _tick_state_machine(self, vehicles: list[dict]) -> dict | None:
        """
        Advance every vehicle's state. Returns the vehicle whose target is due to
        be written, if any: it stays WAITING until the write succeeds.
        """
        delay = timedelta(minutes=self._stabilisation_delay_minutes())
        now = dt_util.utcnow()
        vehicle_to_action = None

        for v in vehicles:
            name = v["name"]
            plugged_in = v["plugged_in"]
            vs = self._vehicle_states.setdefault(
                name, {"state": STATE_IDLE, "plug_detected_at": None}
            )
            current_state = vs["state"]

            if plugged_in is None:
                # Unknown (plug or location unavailable/unrecognised). Hold whatever state
                # we're in — treating this as an unplug would reset the session
                # and re-write the target when the sensor comes back.
                _LOGGER.debug(
                    "'%s' plug state unknown — holding %s", name, current_state
                )
                continue

            if not plugged_in:
                if current_state != STATE_IDLE:
                    _LOGGER.info("'%s' no longer plugged in at home — resetting to IDLE", name)
                    self._vehicle_states[name] = {"state": STATE_IDLE, "plug_detected_at": None}
                    self._written_target.pop(name, None)
                    self._schedule_session_save()
                continue

            if current_state == STATE_IDLE:
                _LOGGER.info(
                    "'%s' plugged in — entering WAITING (%d min delay)",
                    name, self._stabilisation_delay_minutes(),
                )
                self._vehicle_states[name] = {"state": STATE_WAITING, "plug_detected_at": now}
                self._schedule_session_save()

            elif current_state == STATE_WAITING:
                detected_at = vs.get("plug_detected_at") or now
                retry_at = vs.get("retry_at")
                if retry_at is not None and now < retry_at:
                    _LOGGER.debug("'%s' next write attempt at %s", name, retry_at)
                elif (now - detected_at) >= delay:
                    if v["current_soc"] is None:
                        _LOGGER.warning(
                            "'%s' delay elapsed but its SoC sensor has never given a "
                            "reading — staying WAITING",
                            name,
                        )
                    else:
                        _LOGGER.info(
                            "'%s' ready (SoC=%.0f%% via %s, desired=%.0f%% from %s) — writing target",
                            name, v["current_soc"], v["soc_source"], v["desired_soc"],
                            v["desired_soc_source"],
                        )
                        vehicle_to_action = v

            elif current_state == STATE_TARGET_SET and self._new_day_is_due(v, vs):
                _LOGGER.info(
                    "'%s' is still plugged in after its ready-by time — entering WAITING "
                    "to set the next day's target", name,
                )
                self._vehicle_states[name] = {"state": STATE_WAITING, "plug_detected_at": now}
                self._schedule_session_save()

            elif current_state == STATE_TARGET_SET:
                _LOGGER.debug("'%s' target already set — no action", name)

        return vehicle_to_action

    def _resolve_iog_target_entity(self) -> str | None:
        """
        Find the BottlecapDave Octopus intelligent charge target entity.

        Its real entity_id contains an account-specific segment, e.g.
        `number.octopus_energy_00000000_..._intelligent_charge_target`, so we
        match on prefix + suffix rather than a fixed name. The exact legacy
        name is accepted too. The result is cached once found.

        Returns the entity_id, or None if no match currently exists.
        """
        # Return cached match if it still exists
        if self._resolved_target_entity is not None:
            if self.hass.states.get(self._resolved_target_entity) is not None:
                return self._resolved_target_entity
            # Cached entity vanished (integration reload etc.) — re-resolve
            self._resolved_target_entity = None

        matches = [
            state.entity_id
            for state in self.hass.states.async_all("number")
            if state.entity_id.startswith(IOG_TARGET_ENTITY_PREFIX)
            and state.entity_id.endswith(IOG_TARGET_ENTITY_SUFFIX)
        ]

        if not matches:
            # Fall back to the exact legacy name if present
            if self.hass.states.get(IOG_TARGET_SOC_ENTITY) is not None:
                self._resolved_target_entity = IOG_TARGET_SOC_ENTITY
                return IOG_TARGET_SOC_ENTITY
            return None

        if len(matches) > 1:
            _LOGGER.warning(
                "Multiple Octopus intelligent charge target entities found (%s). "
                "Using the first: '%s'. If this is wrong, you likely have more "
                "than one Octopus account configured.",
                ", ".join(matches), matches[0],
            )

        self._resolved_target_entity = matches[0]
        _LOGGER.debug("Resolved IOG target entity: %s", matches[0])
        return matches[0]

    async def _async_write_iog_target(
        self, vehicle_name: str, target_percent: int, dry_run: bool
    ) -> int:
        """
        Write the target to Octopus and return it, as it may have been raised to
        the least accepted. Raises if it could not be written.
        """
        target_entity = self._resolve_iog_target_entity()

        if dry_run:
            _LOGGER.info(
                "[DRY RUN] Would set %s to %d%% for '%s'",
                target_entity or "(target entity not found)", target_percent, vehicle_name,
            )
            return target_percent

        if target_entity is None:
            raise HomeAssistantError(
                "No Octopus intelligent charge target entity found (looked for "
                f"{IOG_TARGET_ENTITY_PREFIX}*{IOG_TARGET_ENTITY_SUFFIX}). Is the Octopus "
                "Energy integration installed and on an Intelligent Go tariff?"
            )

        # Home Assistant skips an unavailable entity without raising, which would
        # look like a successful write.
        state = self.hass.states.get(target_entity)
        if state is None or state.state == STATE_UNAVAILABLE:
            raise HomeAssistantError(f"{target_entity} is unavailable")

        # Octopus Energy integrations from before August 2026 refuse under 10%.
        target_percent = max(target_percent, int(state.attributes.get("min", 0)))

        _LOGGER.info("Setting %s to %d%% for '%s'", target_entity, target_percent, vehicle_name)
        await self.hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: target_entity, "value": target_percent},
            blocking=True,
        )
        return target_percent

    async def _async_action_vehicle(
        self, vehicle: dict, registered_kwh: float, dry_run: bool
    ) -> bool:
        """
        Write one vehicle's target, moving it to TARGET_SET only if that works.

        Any failure is retried with exponential back-off while the vehicle stays
        plugged in. It can't be narrowed to particular Octopus error codes (such
        as KT-CT-4374): the Octopus Energy integration logs the code but leaves
        it out of the exception, which is a plain Exception subclass.
        """
        name = vehicle["name"]
        # Held by reference: a recalculate during the write replaces the entry,
        # and must not then be marked as done by this one.
        vs = self._vehicle_states[name]

        # Always from the values in force now. A manual-SoC vehicle's cached
        # figures are only refreshed on request, so may predate its SoC.
        result = self._compute_vehicle(vehicle, registered_kwh)

        try:
            written = await self._async_write_iog_target(name, result["target"], dry_run)
        except Exception as err:  # noqa: BLE001 - see docstring
            failures = vs.get("write_failures", 0) + 1
            delay = write_retry_delay_seconds(failures)
            vs["write_failures"] = failures
            vs["retry_at"] = dt_util.utcnow() + timedelta(seconds=delay)
            _LOGGER.warning(
                "Could not set the charge target for '%s' (attempt %d): %s. "
                "Trying again in %d min",
                name, failures, err or type(err).__name__, delay // 60,
            )
            return False

        vs["state"] = STATE_TARGET_SET
        vs["ready_day"] = self._next_ready_day()
        needs_charge = vehicle["desired_soc"] > vehicle["current_soc"]
        vs["written_soc"] = vehicle["current_soc"] if needs_charge else None
        vs.pop("write_failures", None)
        vs.pop("retry_at", None)
        self._written_target[name] = written
        self._schedule_session_save()
        return True

    # ------------------------------------------------------------------
    # DataUpdateCoordinator interface
    # ------------------------------------------------------------------

    def _compute_vehicle(self, v: dict, registered_kwh: float) -> dict:
        """Work out and cache one vehicle's figures. Needs a known current_soc."""
        target = calculate_iog_target_percent(
            current_soc_percent=v["current_soc"],
            desired_soc_percent=v["desired_soc"],
            vehicle_battery_kwh=v["battery_kwh"],
            registered_battery_kwh=registered_kwh,
        )
        calc = calculate_required_energy(
            battery_kwh=v["battery_kwh"],
            current_soc_percent=v["current_soc"],
            desired_soc_percent=v["desired_soc"],
            charging_loss_percent=v["charging_loss"],
        )
        charge_time = calculate_charging_time(
            battery_kwh=v["battery_kwh"],
            current_soc_percent=v["current_soc"],
            desired_soc_percent=v["desired_soc"],
            charger_power_kw=v["charger_power"],
            charging_loss_percent=v["charging_loss"],
            rate_limit_soc_percent=v["rate_limit_soc"],
            rate_limit_power_kw=v["rate_limit_power"],
        )
        result = {
            "target": target,
            "calc": calc,
            "charge_time": charge_time,
            "soc_used": v["current_soc"],
            "soc_source": v["soc_source"],
        }
        self._vehicle_calc[v["name"]] = result
        return result

    def _compute_vehicle_targets(self, vehicles: list[dict], registered_kwh: float) -> None:
        """
        Compute the would-be Intelligent Charge Target and energy figures for
        each vehicle, caching results in self._vehicle_calc.

        Recompute policy:
          - sensor SoC available → recompute every poll (continuous)
          - manual SoC           → recompute only when a manual recalc was
                                    requested (button press); otherwise keep
                                    the last cached value. The write itself
                                    always recomputes.
        Requires a valid current_soc; if unavailable, the cache is left as-is.
        """
        for v in vehicles:
            name = v["name"]
            if v["current_soc"] is None:
                continue

            is_manual = v["soc_source"] == "manual"
            manual_requested = name in self._manual_calc_requested

            if is_manual and not manual_requested and name in self._vehicle_calc:
                # Manual SoC, no fresh request, already have a value — keep it
                continue

            self._compute_vehicle(v, registered_kwh)

        # Clear one-shot manual requests now they've been serviced
        self._manual_calc_requested.clear()

    async def _async_update_data(self) -> dict:
        try:
            dry_run = bool(self._config.get(CONF_DRY_RUN, DEFAULT_DRY_RUN))
            registered_kwh = self._registered_battery_kwh()
            vehicles = self._build_vehicle_list()

            # Enforce single-vehicle-at-a-time before the state machine runs. Not
            # before the manual switches are restored: they would read as unplugged.
            if self._entities_restored:
                self._enforce_single_plugged_in(vehicles)

            # Compute would-be target + energy for every vehicle (continuous for
            # sensor SoC, on-request for manual SoC). This runs regardless of
            # plug state so the informational sensors are always populated.
            self._compute_vehicle_targets(vehicles, registered_kwh)

            # Write to Octopus only when the state machine says a plugged-in
            # vehicle is due. Done before the summaries so they show the outcome.
            written = False
            if self._entities_restored:
                vehicle_to_action = self._tick_state_machine(vehicles)
                if vehicle_to_action is not None:
                    written = await self._async_action_vehicle(
                        vehicle_to_action, registered_kwh, dry_run
                    )

            now = dt_util.utcnow()
            delay = timedelta(minutes=self._stabilisation_delay_minutes())
            vehicle_summaries = []
            for v in vehicles:
                name = v["name"]
                session_state = self._vehicle_states.get(name, {}).get("state", STATE_IDLE)
                detected_at = self._vehicle_states.get(name, {}).get("plug_detected_at")
                remaining_seconds = None
                if session_state == STATE_WAITING and detected_at:
                    remaining = delay - (now - detected_at)
                    remaining_seconds = max(0, int(remaining.total_seconds()))

                calc_cache = self._vehicle_calc.get(name, {})
                vehicle_summaries.append({
                    **v,
                    "session_state": session_state,
                    "remaining_wait_seconds": remaining_seconds,
                    "would_be_target": calc_cache.get("target"),
                    "calculation": calc_cache.get("calc"),
                    "charge_time": calc_cache.get("charge_time"),
                })

            # `plugged_in` is tri-state — treat unknown as not-plugged for this
            # summary only; it must never drive the state machine.
            any_plugged_in = any(v["plugged_in"] is True for v in vehicles)
            if not any_plugged_in:
                reason = "no_vehicle_plugged_in"
            elif written:
                reason = "dry_run" if dry_run else "ok"
            else:
                active_summary = next((v for v in vehicle_summaries if v["plugged_in"] is True), None)
                reason = active_summary.get("session_state", "idle") if active_summary else "idle"
                if active_summary and self._vehicle_states.get(
                    active_summary["name"], {}
                ).get("retry_at"):
                    reason = "write_retrying"

            connected = self._connected_vehicle(vehicle_summaries)
            return {
                "connected_vehicle": connected,
                "vehicle_summaries": vehicle_summaries,
                "target_percent": (
                    self._written_target.get(connected["name"]) if connected else None
                ),
                "target_set": bool(
                    connected and connected["session_state"] == STATE_TARGET_SET
                ),
                "dry_run": dry_run,
                "registered_battery_kwh": registered_kwh,
                "reason": reason,
            }

        except Exception as err:
            raise UpdateFailed(f"Error updating Octopus EVSE IOG Manager: {err}") from err