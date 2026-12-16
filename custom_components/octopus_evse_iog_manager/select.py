"""
Select platform for Octopus EVSE IOG Manager.

Per vehicle:
  select.iog_<name>_desired_soc_mode — whether the desired SoC is the one flat
  value, or comes from the 7-day calendar. Persists across restarts.
"""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CONF_VEHICLE_NAME,
    CONF_VEHICLES,
    DESIRED_SOC_MODES,
    DOMAIN,
    MODE_FLAT,
)
from .coordinator import OctopusIOGCoordinator
from .entity import vehicle_device_info, vehicle_slug


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: OctopusIOGCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        IOGDesiredSocModeSelect(coordinator, v.get(CONF_VEHICLE_NAME, "EV"), entry.entry_id)
        for v in entry.data.get(CONF_VEHICLES, [])
    )


class IOGDesiredSocModeSelect(SelectEntity, RestoreEntity):
    """Flat desired SoC, or the 7-day calendar."""

    _attr_icon = "mdi:calendar-sync"
    _attr_has_entity_name = True
    _attr_name = "Desired SoC Mode"
    _attr_translation_key = "desired_soc_mode"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(DESIRED_SOC_MODES)

    def __init__(
        self, coordinator: OctopusIOGCoordinator, vehicle_name: str, entry_id: str
    ) -> None:
        self._coordinator = coordinator
        self._vehicle_name = vehicle_name
        self._attr_current_option = MODE_FLAT
        self._attr_unique_id = f"{entry_id}_desired_soc_mode_select_{vehicle_slug(vehicle_name)}"
        self._attr_device_info = vehicle_device_info(entry_id, vehicle_name)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in DESIRED_SOC_MODES:
            self._attr_current_option = last.state
        self._coordinator.set_desired_soc_mode(self._vehicle_name, self._attr_current_option)

    async def async_select_option(self, option: str) -> None:
        self._attr_current_option = option
        self._coordinator.set_desired_soc_mode(self._vehicle_name, option)
        self.async_write_ha_state()
