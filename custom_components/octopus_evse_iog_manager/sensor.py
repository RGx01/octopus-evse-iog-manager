"""Sensor platform for Octopus EVSE IOG Manager."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_VEHICLE_NAME, CONF_VEHICLES, DOMAIN
from .coordinator import OctopusIOGCoordinator
from .entity import charger_device_info, vehicle_device_info, vehicle_slug

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OctopusIOGCoordinator = hass.data[DOMAIN][entry.entry_id]
    vehicles = entry.data.get(CONF_VEHICLES, [])
    entities: list[SensorEntity] = []

    # The charger's, about whichever vehicle is plugged in
    names = [v.get(CONF_VEHICLE_NAME, "EV") for v in vehicles]
    entities.append(IOGConnectedEVSensor(coordinator, entry.entry_id, names))
    entities.append(IOGConnectedSocSensor(coordinator, entry.entry_id))
    entities.append(IOGConnectedDesiredSocSensor(coordinator, entry.entry_id))
    entities.append(IOGTargetSensor(coordinator, entry.entry_id))
    entities.append(IOGConnectedWouldBeTargetSensor(coordinator, entry.entry_id))
    entities.append(IOGConnectedEnergyRequiredSensor(coordinator, entry.entry_id))
    entities.append(IOGConnectedChargingTimeSensor(coordinator, entry.entry_id))
    entities.append(IOGConnectedWaitTimerSensor(coordinator, entry.entry_id))
    entities.append(IOGStatusSensor(coordinator, entry.entry_id))

    # Per-vehicle sensors
    for vcfg in vehicles:
        name = vcfg.get(CONF_VEHICLE_NAME, "EV")
        entities.append(IOGSessionStateSensor(coordinator, entry.entry_id, name))
        entities.append(IOGWaitTimerSensor(coordinator, entry.entry_id, name))
        entities.append(IOGVehicleSocSensor(coordinator, entry.entry_id, name))
        entities.append(IOGDesiredSocInUseSensor(coordinator, entry.entry_id, name))
        entities.append(IOGEnergyRequiredSensor(coordinator, entry.entry_id, name))
        entities.append(IOGWouldBeTargetSensor(coordinator, entry.entry_id, name))
        entities.append(IOGEstimatedChargingTimeSensor(coordinator, entry.entry_id, name))

    async_add_entities(entities)


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------

class IOGBaseSensor(CoordinatorEntity[OctopusIOGCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator)
        self._entry_id = entry_id

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and self.coordinator.data is not None


# ---------------------------------------------------------------------------
# The charger's sensors
# ---------------------------------------------------------------------------

NO_VEHICLE = "None"


class IOGChargerSensor(IOGBaseSensor):
    """
    About whichever vehicle is plugged in, so that automations needn't know which.

    Unknown until the user's values are restored at start-up.
    """

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_device_info = charger_device_info(entry_id)

    def _connected(self) -> dict | None:
        if not self.coordinator.data or not self.coordinator.entities_restored:
            return None
        return self.coordinator.data["connected_vehicle"]


class IOGConnectedEVSensor(IOGChargerSensor):
    """The name of the vehicle plugged in at home, or "None"."""

    _attr_icon = "mdi:car-electric"
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self, coordinator: OctopusIOGCoordinator, entry_id: str, names: list[str]
    ) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_connected_ev"
        self._attr_name = "Connected EV"
        self._attr_options = [NO_VEHICLE, *dict.fromkeys(names)]

    @property
    def native_value(self) -> str | None:
        if not self.coordinator.entities_restored:
            return None
        v = self._connected()
        return v["name"] if v else NO_VEHICLE


class IOGConnectedSocSensor(IOGChargerSensor):
    """The SoC of the vehicle plugged in at home."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_device_class = SensorDeviceClass.BATTERY

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_connected_ev_soc"
        self._attr_name = "EV SoC"

    @property
    def native_value(self) -> float | None:
        v = self._connected()
        return v["current_soc"] if v else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._connected()
        return {"source": v["soc_source"] if v else None}


class IOGConnectedDesiredSocSensor(IOGChargerSensor):
    """The desired SoC in use for the vehicle plugged in at home."""

    _attr_icon = "mdi:battery-check"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_connected_ev_desired_soc"
        self._attr_name = "EV Desired SoC"

    @property
    def native_value(self) -> float | None:
        v = self._connected()
        return v["desired_soc"] if v else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._connected()
        return {"source": v["desired_soc_source"] if v else None}


class IOGTargetSensor(IOGChargerSensor):
    """
    The charge target % last written to Octopus for the vehicle plugged in (or in
    dry run, that would have been).

    Held for the whole charge, unlike the would-be target, so this is the one an
    automation may copy.
    """

    _attr_icon = "mdi:battery-charging"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_calculated_target"
        self._attr_name = "Charge Target"
        # Its entity id from before it had a device, for new installs too
        self.entity_id = "sensor.iog_calculated_charge_target"

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data["target_percent"] if self._connected() else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if not data:
            return {}
        active = self._connected() or {}
        calc = active.get("calculation") or {}
        return {
            "active_vehicle": active.get("name"),
            "current_soc_percent": active.get("current_soc"),
            "desired_soc_percent": active.get("desired_soc"),
            "vehicle_battery_kwh": active.get("battery_kwh"),
            "registered_battery_kwh": data.get("registered_battery_kwh"),
            "charging_loss_percent": active.get("charging_loss"),
            "net_energy_kwh": calc.get("net_kwh"),
            "gross_energy_kwh": calc.get("gross_kwh"),
            "loss_kwh": calc.get("loss_kwh"),
            "soc_delta_percent": calc.get("soc_delta_percent"),
            "dry_run": data.get("dry_run"),
            "status": data.get("reason"),
        }


class IOGStatusSensor(IOGChargerSensor):
    """Overall integration status."""

    _attr_icon = "mdi:information-outline"

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_status"
        self._attr_name = "IOG Manager Status"
        self.entity_id = "sensor.iog_manager_status"

    @property
    def native_value(self) -> str | None:
        return self.coordinator.data.get("reason") if self.coordinator.data else None


# ---------------------------------------------------------------------------
# Per-vehicle sensors
# ---------------------------------------------------------------------------

class IOGVehicleBaseSensor(IOGBaseSensor):
    def __init__(
        self,
        coordinator: OctopusIOGCoordinator,
        entry_id: str,
        vehicle_name: str,
    ) -> None:
        super().__init__(coordinator, entry_id)
        self._vehicle_name = vehicle_name
        self._slug = vehicle_slug(vehicle_name)
        self._attr_device_info = vehicle_device_info(entry_id, vehicle_name)

    def _vehicle_summary(self) -> dict | None:
        data = self.coordinator.data
        if not data:
            return None
        for v in data.get("vehicle_summaries", []):
            if v["name"] == self._vehicle_name:
                return v
        return None


class IOGSessionStateSensor(IOGVehicleBaseSensor):
    """Session state machine state: idle / waiting / target_set."""

    _attr_icon = "mdi:state-machine"

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_session_state_{self._slug}"
        self._attr_name = "Session State"

    @property
    def native_value(self) -> str | None:
        v = self._vehicle_summary()
        return v.get("session_state") if v else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._vehicle_summary()
        if not v:
            return {}
        return {
            "plugged_in_at_home": v.get("plugged_in"),
            "location": v.get("location"),
        }


class IOGWaitTimerSensor(IOGVehicleBaseSensor):
    """Seconds remaining in stabilisation wait period."""

    _attr_icon = "mdi:timer-sand"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.DURATION

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_wait_timer_{self._slug}"
        self._attr_name = "Wait Timer"

    @property
    def native_value(self) -> int | None:
        v = self._vehicle_summary()
        return v.get("remaining_wait_seconds") if v else None


class IOGVehicleSocSensor(IOGVehicleBaseSensor):
    """Current SoC as read by the integration for a vehicle."""

    _attr_icon = "mdi:battery"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.BATTERY

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_soc_{self._slug}"
        self._attr_name = "SoC"

    @property
    def native_value(self) -> float | None:
        v = self._vehicle_summary()
        return v.get("current_soc") if v else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._vehicle_summary()
        if not v:
            return {}
        return {
            "source": v.get("soc_source"),
            "has_soc_sensor": v.get("has_soc_sensor"),
        }


class IOGDesiredSocInUseSensor(IOGVehicleBaseSensor):
    """
    The desired SoC in force, whether flat or from the calendar.

    One place for automations and dashboards to read it. Unknown until the user's
    values are restored at start-up, so that nothing acts on a default.
    """

    _attr_icon = "mdi:battery-check"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_desired_soc_in_use_{self._slug}"
        self._attr_name = "Desired SoC In Use"

    @property
    def native_value(self) -> float | None:
        v = self._vehicle_summary()
        return v.get("desired_soc") if v and self.coordinator.entities_restored else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._vehicle_summary()
        return {"source": v.get("desired_soc_source")} if v else {}


class IOGEnergyRequiredSensor(IOGVehicleBaseSensor):
    """
    Estimated gross grid energy required to reach this vehicle's desired SoC.

    Deliberately has no state_class. Home Assistant only accepts None, 'total'
    or 'total_increasing' alongside device_class 'energy', because that class is
    intended for meters that accumulate. This is a forward-looking estimate that
    rises and falls as the SoC and desired target change — it never accumulates,
    so 'total_increasing' would be untrue and 'total' would imply a meter with
    resets. None is the honest option; the sensor keeps its kWh unit and energy
    formatting, and simply isn't fed into long-term statistics.
    """

    _attr_icon = "mdi:lightning-bolt"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_energy_required_{self._slug}"
        self._attr_name = "Energy Required"

    @property
    def native_value(self) -> float | None:
        v = self._vehicle_summary()
        if not v:
            return None
        calc = v.get("calculation") or {}
        return calc.get("gross_kwh")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._vehicle_summary()
        if not v:
            return {}
        calc = v.get("calculation") or {}
        return {
            "net_kwh": calc.get("net_kwh"),
            "loss_kwh": calc.get("loss_kwh"),
            "soc_delta_percent": calc.get("soc_delta_percent"),
        }


class IOGWouldBeTargetSensor(IOGVehicleBaseSensor):
    """
    The Intelligent Charge Target % that would be set for this vehicle.

    Continuously updated when the vehicle has a SoC sensor; updated on
    Recalculate button press for manual-SoC vehicles. This is informational —
    it shows what the integration *would* write, independent of whether the
    vehicle is plugged in or dry-run is active.
    """

    _attr_icon = "mdi:target"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_would_be_target_{self._slug}"
        self._attr_name = "Would-be Charge Target"

    @property
    def native_value(self) -> int | None:
        v = self._vehicle_summary()
        return v.get("would_be_target") if v else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._vehicle_summary()
        if not v:
            return {}
        return {
            "soc_source": v.get("soc_source"),
            "current_soc_percent": v.get("current_soc"),
            "desired_soc_percent": v.get("desired_soc"),
            "desired_soc_source": v.get("desired_soc_source"),
            "registered_battery_kwh": (self.coordinator.data or {}).get("registered_battery_kwh"),
            "note": "What would be written to Octopus. Actual write only happens when plugged in and dry run is off.",
        }


class IOGEstimatedChargingTimeSensor(IOGVehicleBaseSensor):
    """
    Estimated wall-clock time to charge this vehicle from its current SoC to
    its desired SoC.

    Uses a two-phase model: full charger power up to the vehicle's rate-limit
    knee, then the reduced rate above it, with charging losses lengthening the
    time. The state is a human-readable "Hh Mm Ss" string; numeric forms (total
    seconds/minutes/hours) and per-phase detail are in the attributes for use in
    automations and graphs.
    """

    _attr_icon = "mdi:clock-outline"

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str, vehicle_name: str) -> None:
        super().__init__(coordinator, entry_id, vehicle_name)
        self._attr_unique_id = f"{entry_id}_estimated_charging_time_{self._slug}"
        self._attr_name = "Estimated Charging Time"

    @staticmethod
    def _format_hms(total_hours: float) -> str:
        """Format decimal hours as 'Hh Mm Ss' (omitting leading zero units)."""
        total_seconds = int(round(total_hours * 3600))
        h, rem = divmod(total_seconds, 3600)
        m, s = divmod(rem, 60)
        if h > 0:
            return f"{h}h {m}m {s}s"
        if m > 0:
            return f"{m}m {s}s"
        return f"{s}s"

    @property
    def native_value(self) -> str | None:
        v = self._vehicle_summary()
        if not v:
            return None
        ct = v.get("charge_time") or {}
        hours = ct.get("total_hours")
        if hours is None:
            return None
        return self._format_hms(hours)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self._vehicle_summary()
        if not v:
            return {}
        ct = v.get("charge_time") or {}
        hours = ct.get("total_hours")
        knee = ct.get("knee_soc_percent")
        tapered = knee is not None and knee < 100
        total_seconds = int(round(hours * 3600)) if hours is not None else None
        return {
            "total_seconds": total_seconds,
            "total_minutes": round(hours * 60.0, 1) if hours is not None else None,
            "total_hours": ct.get("total_hours"),
            "phase1_hours_full_power": ct.get("phase1_hours"),
            "phase2_hours_reduced": ct.get("phase2_hours"),
            "rate_limit_knee_percent": knee,
            "rate_limited": tapered,
            "current_soc_percent": v.get("current_soc"),
            "desired_soc_percent": v.get("desired_soc"),
        }


# ---------------------------------------------------------------------------
# The same per-vehicle sensors, for whichever vehicle is plugged in
# ---------------------------------------------------------------------------

class _ConnectedVehicleMixin:
    """Points a per-vehicle sensor at the connected vehicle, on the charger's device."""

    _key: str
    _name: str

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "")
        self._attr_unique_id = f"{entry_id}_connected_ev_{self._key}"
        self._attr_name = self._name
        self._attr_device_info = charger_device_info(entry_id)

    def _vehicle_summary(self) -> dict | None:
        if not self.coordinator.data or not self.coordinator.entities_restored:
            return None
        return self.coordinator.data["connected_vehicle"]


class IOGConnectedWouldBeTargetSensor(_ConnectedVehicleMixin, IOGWouldBeTargetSensor):
    """Follows the SoC, so falls during a charge. See IOGTargetSensor."""

    _key = "would_be_target"
    _name = "Would-be Charge Target"


class IOGConnectedEnergyRequiredSensor(_ConnectedVehicleMixin, IOGEnergyRequiredSensor):
    _key = "energy_required"
    _name = "EV Energy Required"


class IOGConnectedChargingTimeSensor(_ConnectedVehicleMixin, IOGEstimatedChargingTimeSensor):
    _key = "estimated_charging_time"
    _name = "EV Estimated Charging Time"


class IOGConnectedWaitTimerSensor(_ConnectedVehicleMixin, IOGWaitTimerSensor):
    _key = "wait_timer"
    _name = "Wait Timer"
