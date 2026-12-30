"""Entities of my-PV heating elements which are controlled by the E3DC."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from e3dc._rscpTags import RscpTag

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfPower, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import E3DCCoordinator
from .mypv import MyPvDevice

# E3DC offers three modes but does not document their numbers. Other modes are shown if
# they are active, but cannot be selected.
_CONTROL_MODES: Final = (0, 1, 2)


@dataclass(frozen=True, kw_only=True)
class MyPvSensorEntityDescription(SensorEntityDescription):
    """Describes where a sensor gets its value from."""

    value_fn: Callable[[MyPvDevice], StateType]
    attributes_fn: Callable[[MyPvDevice], dict[str, Any]] | None = None


@dataclass(frozen=True, kw_only=True)
class MyPvButtonEntityDescription(ButtonEntityDescription):
    """Describes how long a button lets the device heat."""

    seconds: int


SENSORS: Final[tuple[MyPvSensorEntityDescription, ...]] = (
    MyPvSensorEntityDescription(
        key="temperature",
        translation_key="mypv-temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.temperature,
    ),
    MyPvSensorEntityDescription(
        key="temperature-max",
        translation_key="mypv-temperature-max",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.TEMPERATURE,
        value_fn=lambda device: device.temperature_max,
    ),
    MyPvSensorEntityDescription(
        key="power",
        translation_key="mypv-power",
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda device: device.power,
    ),
    MyPvSensorEntityDescription(
        key="status",
        translation_key="mypv-status",
        icon="mdi:information-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.status,
    ),
    MyPvSensorEntityDescription(
        key="windows",
        translation_key="mypv-windows",
        icon="mdi:calendar-clock",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: sum(bool(w["active"]) for w in device.windows),
        attributes_fn=lambda device: {"windows": device.windows},
    ),
)

SWITCH: Final = SwitchEntityDescription(
    key="enabled", translation_key="mypv-enabled", icon="mdi:water-boiler-auto"
)

CONTROL_MODE: Final = SelectEntityDescription(
    key="control-mode", translation_key="mypv-control-mode", icon="mdi:solar-power"
)

BUTTONS: Final[tuple[MyPvButtonEntityDescription, ...]] = (
    MyPvButtonEntityDescription(
        key="boost-start",
        translation_key="mypv-boost-start",
        icon="mdi:water-boiler",
        seconds=15 * 60,  # as on the display of the E3DC
    ),
    MyPvButtonEntityDescription(
        key="boost-stop",
        translation_key="mypv-boost-stop",
        icon="mdi:water-boiler-off",
        seconds=0,
    ),
)


@callback
def async_add_mypv_entities(
    entry: ConfigEntry,
    coordinator: E3DCCoordinator,
    async_add_entities: AddEntitiesCallback,
    create: Callable[[E3DCCoordinator, str], list[Entity]],
) -> None:
    """Add the entities of all my-PV devices, even if a device shows up later on."""
    known: set[str] = set()

    @callback
    def add_new_devices() -> None:
        for serial in coordinator.mypv_devices.keys() - known:
            known.add(serial)
            async_add_entities(create(coordinator, serial))

    add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(add_new_devices))


class MyPvEntity(CoordinatorEntity):
    """Common base of all my-PV entities."""

    coordinator: E3DCCoordinator
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: E3DCCoordinator, serial: str, description: EntityDescription
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._serial = serial
        self._attr_unique_id = f"{coordinator.uid}_mypv_{serial}_{description.key}"
        self._attr_device_info = coordinator.mypv_device_info(serial)

    @property
    def mypv(self) -> MyPvDevice | None:
        """Return the current data of the device."""
        return self.coordinator.mypv_devices.get(self._serial)

    @property
    def available(self) -> bool:
        """Return whether the E3DC currently reports the device."""
        return super().available and self.mypv is not None


class MyPvSensor(MyPvEntity, SensorEntity):
    """Value of a my-PV device."""

    entity_description: MyPvSensorEntityDescription

    @property
    def native_value(self) -> StateType:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.mypv) if self.mypv else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return details for some of the sensors."""
        if self.mypv is None or self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.mypv)


class MyPvSwitch(MyPvEntity, SwitchEntity):
    """Switch whether the E3DC controls the my-PV device."""

    @property
    def is_on(self) -> bool | None:
        """Return whether the E3DC controls the device."""
        return self.mypv.enabled if self.mypv else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Let the E3DC control the device."""
        await self._async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Do not let the E3DC control the device any longer."""
        await self._async_set_enabled(False)

    async def _async_set_enabled(self, enabled: bool) -> None:
        await self.coordinator.async_change_mypv_device(
            self._serial,
            lambda device: device.with_setting(RscpTag.MYPV_DEVICE_ENABLED, enabled),
        )


class MyPvControlModeSelect(MyPvEntity, SelectEntity):
    """Selection of the PV surplus which is used for the my-PV device."""

    @property
    def current_option(self) -> str | None:
        """Return the current mode."""
        if self.mypv is None or self.mypv.control_mode is None:
            return None
        return str(self.mypv.control_mode)

    @property
    def options(self) -> list[str]:
        """Return all known modes and the current one."""
        modes = {str(mode) for mode in _CONTROL_MODES}
        if self.current_option is not None:
            modes.add(self.current_option)
        return sorted(modes)

    async def async_select_option(self, option: str) -> None:
        """Change the mode."""
        await self.coordinator.async_change_mypv_device(
            self._serial,
            lambda device: device.with_setting(
                RscpTag.MYPV_DEVICE_CONTROL_MODE, int(option)
            ),
        )


class MyPvBoostButton(MyPvEntity, ButtonEntity):
    """Button to start or stop heating with full power."""

    entity_description: MyPvButtonEntityDescription

    async def async_press(self) -> None:
        """Start or stop the boost."""
        await self.coordinator.async_boost_mypv_device(
            self._serial, self.entity_description.seconds
        )
