"""Support for Gree Cloud select entities."""

from __future__ import annotations

import logging
from typing import NamedTuple

from greeclimate_davo22.device import Device, Props

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DISPATCH_DEVICE_DISCOVERED,
    DRY_MODES,
    DRY_MODES_REVERSE,
    POWER_LIMIT_LEVELS,
    PROP_POWER_REDUCE_GEAR,
    PROP_POWER_REDUCE_TYPE,
)
from .coordinator import (
    CloudDeviceDataUpdateCoordinator,
    GreeCloudConfigEntry,
    is_hwhp_device,
    is_pool_device,
    is_heatpump_device,
)
from .entity import GreeCloudEntity
from .pool import GreeCloudPoolFunctionSelect
from .heatpump import MODE_NAMES

_LOGGER = logging.getLogger(__name__)


class _RawProp(NamedTuple):
    """Stand-in for a ``Props`` member, for keys the library enum lacks.

    ``Device.set_property`` only reads ``name.value``, so this is enough to
    stage a raw property for the next ``push_state_update()``.
    """

    value: str


_POWER_REDUCE_GEAR = _RawProp(PROP_POWER_REDUCE_GEAR)
_GEAR_TO_OPTION = {gear: option for option, gear in POWER_LIMIT_LEVELS.items()}

POWER_LIMIT_DESCRIPTION = SelectEntityDescription(
    key="Power limit",
    translation_key="power_limit",
    entity_category=EntityCategory.CONFIG,
    options=list(POWER_LIMIT_LEVELS),
)


def _supports_power_limit(device: Device) -> bool:
    """Return True if the unit offers the compressor power limit.

    Units with the feature report a non-zero ``PowReduceType``; the rest answer
    0 or leave the key out.
    """
    return bool(device.raw_properties.get(PROP_POWER_REDUCE_TYPE))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeCloudConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Gree Cloud select entities from a config entry."""

    @callback
    def init_device(coordinator: CloudDeviceDataUpdateCoordinator) -> None:
        """Register the device."""
        if is_heatpump_device(coordinator):
            if coordinator.device_kind != "heatpump":
                return
            policy = coordinator.device.write_policy
            if "Mod" in policy.approved and policy.modes:
                async_add_entities([HeatPumpMode(coordinator)])
            return
        if is_hwhp_device(coordinator):
            return
        if is_pool_device(coordinator):
            async_add_entities([GreeCloudPoolFunctionSelect(coordinator)])
            return
        entities: list[SelectEntity] = []
        # cb: the dry attribute (Dmod) select, wherever the unit reports Dmod.
        if coordinator.device.get_property(Props.DEHUMIDIFIER_MODE) is not None:
            entities.append(GreeCloudDryModeSelect(coordinator))
        if _supports_power_limit(coordinator.device):
            entities.append(GreeCloudPowerLimitSelect(coordinator))
        else:
            _LOGGER.debug(
                "%s does not report %s, skipping power limit select",
                coordinator.device.device_info.name,
                PROP_POWER_REDUCE_TYPE,
            )
        if entities:
            async_add_entities(entities)

    for coordinator in entry.runtime_data.coordinators:
        init_device(coordinator)

    entry.async_on_unload(
        async_dispatcher_connect(hass, DISPATCH_DEVICE_DISCOVERED, init_device)
    )


class GreeCloudPowerLimitSelect(GreeCloudEntity, SelectEntity):
    """Compressor power limit (Gree+ "power reduce": off / A1 / A2)."""

    entity_description = POWER_LIMIT_DESCRIPTION

    def __init__(self, coordinator: CloudDeviceDataUpdateCoordinator) -> None:
        """Initialize the select."""
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{coordinator.device.device_info.mac}_{self.entity_description.key}"
        )

    @property
    def current_option(self) -> str | None:
        """Return the current level, or None for a value we do not know."""
        gear = self.coordinator.device.raw_properties.get(PROP_POWER_REDUCE_GEAR)
        return _GEAR_TO_OPTION.get(gear)

    @property
    def extra_state_attributes(self) -> dict[str, int | None]:
        """Expose the raw level so unknown values are still visible."""
        props = self.coordinator.device.raw_properties
        return {
            "raw_gear": props.get(PROP_POWER_REDUCE_GEAR),
            "raw_type": props.get(PROP_POWER_REDUCE_TYPE),
        }

    async def async_select_option(self, option: str) -> None:
        """Set the power limit level."""
        self.coordinator.device.set_property(
            _POWER_REDUCE_GEAR, POWER_LIMIT_LEVELS[option]
        )
        await self.coordinator.push_state_update()
        self.async_write_ha_state()


class HeatPumpMode(GreeCloudEntity, SelectEntity):
    """Exact combined mode; selecting it never toggles global PAC power."""

    _attr_translation_key = "versati_mode"

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{coordinator.device.device_info.mac}_versati_mode_control"
        )
        self._attr_options = [
            MODE_NAMES[mode]
            for mode in sorted(coordinator.device.write_policy.modes)
            if mode in MODE_NAMES
        ]

    @property
    def current_option(self):
        return MODE_NAMES.get((self.coordinator.data or {}).get("Mod"))

    async def async_select_option(self, option):
        if option not in self.options:

            raise HomeAssistantError("Unsupported mode")
        await self.coordinator.async_heatpump_command(
            "Mod", next(key for key, value in MODE_NAMES.items() if value == option)
        )


class GreeCloudDryModeSelect(GreeCloudEntity, SelectEntity):
    """The dry attribute (Dmod): off, normal, continuous or smart.

    The unit decides which values apply in which mode (Gree+ offers Smart in
    Cool, Normal and Continuous in Dry); this entity writes what it is given.
    Normal in Dry forces the setpoint to 16 C on the units observed.
    """

    _attr_name = "Dry mode"
    _attr_options = list(DRY_MODES)

    def __init__(self, coordinator: CloudDeviceDataUpdateCoordinator) -> None:
        """Initialize the select."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.device_info.mac}_dry_mode"

    @property
    def current_option(self) -> str | None:
        """Return the unit's dry attribute."""
        raw = self.coordinator.device.get_property(Props.DEHUMIDIFIER_MODE)
        return DRY_MODES_REVERSE.get(raw)

    async def async_select_option(self, option: str) -> None:
        """Write the dry attribute."""
        _LOGGER.debug(
            "Setting dry mode to %s for %s",
            option,
            self.coordinator.device.device_info.name,
        )
        self.coordinator.device.set_property(
            Props.DEHUMIDIFIER_MODE, DRY_MODES[option]
        )
        await self.coordinator.push_state_update()
        self.async_write_ha_state()
