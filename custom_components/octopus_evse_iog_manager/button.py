"""
Button platform for Octopus EVSE IOG Manager.

Per vehicle:
  button.iog_recalculate_<name> — trigger a fresh charge target calculation.

The target is written once per session and not corrected, so this is how to have it
worked out again, e.g. from a SoC the car reported late.
"""
from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_VEHICLE_NAME,
    CONF_VEHICLES,
    DOMAIN,
)
from .coordinator import OctopusIOGCoordinator
from .entity import async_apply_enabled_rule, vehicle_device_info, vehicle_slug

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OctopusIOGCoordinator = hass.data[DOMAIN][entry.entry_id]
    vehicles = entry.data.get(CONF_VEHICLES, [])

    entities: list[IOGRecalculateButton] = []
    for vcfg in vehicles:
        slug = vehicle_slug(vcfg.get(CONF_VEHICLE_NAME, "EV"))
        # Disabled for some vehicles before 1.5.0
        async_apply_enabled_rule(
            hass, "button", f"{entry.entry_id}_recalculate_{slug}", True
        )
        entities.append(IOGRecalculateButton(coordinator, vcfg, entry.entry_id))
    async_add_entities(entities)


class IOGRecalculateButton(ButtonEntity):
    """
    Trigger a fresh charge target calculation, and a write if plugged in at home.
    """

    _attr_icon = "mdi:calculator-variant"
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: OctopusIOGCoordinator,
        vehicle_cfg: dict,
        entry_id: str,
    ) -> None:
        self._coordinator = coordinator
        self._vehicle_name = vehicle_cfg.get(CONF_VEHICLE_NAME, "EV")
        slug = vehicle_slug(self._vehicle_name)
        self._attr_unique_id = f"{entry_id}_recalculate_{slug}"
        self._attr_name = "Recalculate"
        self._attr_device_info = vehicle_device_info(entry_id, self._vehicle_name)

    async def async_press(self) -> None:
        _LOGGER.info("Recalculate pressed for '%s'", self._vehicle_name)
        self._coordinator.request_recalculate(self._vehicle_name)