"""
Binary sensor platform for Octopus EVSE IOG Manager.

On the charger's device, so about whichever vehicle is plugged in:
  binary_sensor.iog_charger_ev_connected      — a vehicle is plugged in at home
  binary_sensor.iog_charger_charge_target_set — and its target has been written
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import OctopusIOGCoordinator
from .entity import charger_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OctopusIOGCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            IOGEVConnectedSensor(coordinator, entry.entry_id),
            IOGChargeTargetSetSensor(coordinator, entry.entry_id),
        ]
    )


class IOGChargerBinarySensor(CoordinatorEntity[OctopusIOGCoordinator], BinarySensorEntity):
    """Unknown until the manual switches are restored at start-up."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator)
        self._attr_device_info = charger_device_info(entry_id)

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and self.coordinator.data is not None

    def _is_true(self, data: dict) -> bool:
        raise NotImplementedError

    @property
    def is_on(self) -> bool | None:
        if not self.coordinator.data or not self.coordinator.entities_restored:
            return None
        return self._is_true(self.coordinator.data)


class IOGEVConnectedSensor(IOGChargerBinarySensor):
    """A vehicle is plugged in at home, whether or not its target is written yet."""

    _attr_device_class = BinarySensorDeviceClass.PLUG
    _attr_name = "EV Connected"

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_ev_connected"

    def _is_true(self, data: dict) -> bool:
        return data["connected_vehicle"] is not None


class IOGChargeTargetSetSensor(IOGChargerBinarySensor):
    """
    The connected vehicle's target has been written to Octopus.

    Off while one is being worked out: after a plug-in, a recalculate, or a
    ready-by time with the calendar on, and for as long as a write is failing.
    """

    _attr_icon = "mdi:target"
    _attr_name = "Charge Target Set"

    def __init__(self, coordinator: OctopusIOGCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_charge_target_set"

    def _is_true(self, data: dict) -> bool:
        return data["target_set"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"dry_run": (self.coordinator.data or {}).get("dry_run")}
