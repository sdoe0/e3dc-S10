"""my-PV heating elements (AC ELWA, AC THOR) that are controlled by the E3DC.

The E3DC talks to these devices on its own and feeds them with PV surplus. The RSCP
namespace MYPV gives access to the settings which the E3DC shows on its display under
"Smart-Funktionen > Smart Home > my-PV":

- MYPV_REQ_LIST_DEVICES reads all devices including their settings.
- MYPV_REQ_WRITE_DEVICES writes the settings. It is not documented by E3DC. The devices
  are sent back exactly as they have been read, except for the changed setting.
- MYPV_REQ_INSTANT_BOOST starts or stops a boost. It is part of E3DC's tag list.

This module must not import Home Assistant, so that it can be used stand-alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Any, Final

from e3dc._rscpTags import RscpTag, RscpType

from .rscp_item import RscpItem

# The lowest bit is Monday. This is not documented but assumed, because the idle periods
# of the E3DC count from Monday as well.
WEEKDAYS: Final = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Names and numbers of the surplus modes. E3DC does not document them. They are taken from
# the texts of the portal my.e3dc.com, which contain two sets of numbers. The number that
# the E3DC reports tells which of them applies.
_CONTROL_MODES: Final[tuple[dict[str, int], ...]] = (
    {"feed_in": 64, "curtailed": 80, "no_surplus": 96},
    {"feed_in": 2, "curtailed": 1, "no_surplus": 0},
)

# Values that are determined by the device itself, they cannot be set
_MEASUREMENTS: Final = (
    RscpTag.MYPV_DEVICE_TEMPERATURE_CURRENT.value,
    RscpTag.MYPV_DEVICE_TEMPERATURE_MAXIMUM.value,
    RscpTag.MYPV_DEVICE_POWER.value,
    RscpTag.MYPV_DEVICE_STATUS.value,
    RscpTag.MYPV_DEVICE_TIMESPAN_IBOOST.value,
)


def _value(item: RscpItem, tag: RscpTag) -> Any:
    """Return the value of a child or None if it is missing."""
    child = item.find(tag.value)
    return None if child is None or child.error else child.value


def _changed(item: RscpItem, tag: RscpTag, value: Any) -> RscpItem:
    """Return a copy with a changed value, the data type is kept."""
    child = item.find(tag.value)
    if child is None:
        raise ValueError(f"the E3DC does not report {tag.name}")
    return item.with_child(RscpItem.plain(child.tag, child.type, value))


def _time_of_day(seconds: int | None) -> str | None:
    """Convert seconds since midnight to a readable time."""
    if seconds is None:
        return None
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}"


@dataclass(frozen=True)
class MyPvDevice:
    """A my-PV device as reported by the E3DC."""

    item: RscpItem

    @property
    def serial(self) -> str:
        """Return the serial number, it identifies the device."""
        return _value(self.item, RscpTag.MYPV_DEVICE_SERIAL) or ""

    @property
    def url(self) -> str | None:
        """Return the address of the web interface."""
        try:
            address = IPv4Address(_value(self.item, RscpTag.MYPV_DEVICE_IP))
        except ValueError:
            return None
        return f"http://{address}"

    @property
    def enabled(self) -> bool | None:
        """Return whether the E3DC controls the device."""
        return _value(self.item, RscpTag.MYPV_DEVICE_ENABLED)

    @property
    def control_modes(self) -> dict[str, int]:
        """Return the numbers of all surplus modes by name.

        A number with unknown meaning is its own name and the only mode in this case.
        """
        number = _value(self.item, RscpTag.MYPV_DEVICE_CONTROL_MODE)
        if number is None:
            return {}
        for modes in _CONTROL_MODES:
            if number in modes.values():
                return modes
        return {str(number): number}

    @property
    def control_mode(self) -> str | None:
        """Return the name of the surplus which is used."""
        number = _value(self.item, RscpTag.MYPV_DEVICE_CONTROL_MODE)
        for name, value in self.control_modes.items():
            if value == number:
                return name
        return None

    @property
    def temperature(self) -> float | None:
        """Return the current water temperature in °C."""
        return _value(self.item, RscpTag.MYPV_DEVICE_TEMPERATURE_CURRENT)

    @property
    def temperature_max(self) -> float | None:
        """Return the maximum temperature in °C, it is set on the device itself."""
        return _value(self.item, RscpTag.MYPV_DEVICE_TEMPERATURE_MAXIMUM)

    @property
    def power(self) -> float | None:
        """Return the current power in W."""
        return _value(self.item, RscpTag.MYPV_DEVICE_POWER)

    @property
    def status(self) -> int | None:
        """Return the status code."""
        return _value(self.item, RscpTag.MYPV_DEVICE_STATUS)

    @property
    def windows(self) -> list[dict[str, Any]]:
        """Return the time windows in which a minimum temperature is guaranteed."""
        windows: list[dict[str, Any]] = []
        for number, item in enumerate(self._window_items, 1):
            weekdays = _value(item, RscpTag.MYPV_DEVICE_BOOST_WEEKDAYS) or 0
            windows.append(
                {
                    "window": number,
                    "name": _value(item, RscpTag.MYPV_DEVICE_BOOST_NAME),
                    "active": _value(item, RscpTag.MYPV_DEVICE_BOOST_ACTIVE),
                    "weekdays": [
                        day for bit, day in enumerate(WEEKDAYS) if weekdays & 1 << bit
                    ],
                    "start": _time_of_day(
                        _value(item, RscpTag.MYPV_DEVICE_BOOST_START)
                    ),
                    "stop": _time_of_day(_value(item, RscpTag.MYPV_DEVICE_BOOST_STOP)),
                    "temperature": _value(item, RscpTag.MYPV_DEVICE_BOOST_TEMPERATURE),
                }
            )
        return windows

    @property
    def _window_items(self) -> tuple[RscpItem, ...]:
        """Return the containers of all time windows."""
        boost_list = self.item.find(RscpTag.MYPV_DEVICE_BOOST_LIST.value)
        return boost_list.children if boost_list else ()

    def with_setting(self, tag: RscpTag, value: Any) -> MyPvDevice:
        """Return a copy of the device with a changed setting."""
        return MyPvDevice(_changed(self.item, tag, value))

    def with_window(self, number: int, settings: dict[RscpTag, Any]) -> MyPvDevice:
        """Return a copy of the device with changed settings of a time window."""
        items = list(self._window_items)
        if not 1 <= number <= len(items):
            raise ValueError(f"the E3DC only reports {len(items)} time window(s)")
        for tag, value in settings.items():
            items[number - 1] = _changed(items[number - 1], tag, value)
        return MyPvDevice(
            self.item.with_child(
                RscpItem.container(RscpTag.MYPV_DEVICE_BOOST_LIST.value, items)
            )
        )


def parse_devices(answer: RscpItem) -> dict[str, MyPvDevice]:
    """Return all devices of an answer to MYPV_REQ_LIST_DEVICES by serial number."""
    devices = (
        MyPvDevice(child)
        for child in answer.children
        if child.tag == RscpTag.MYPV_DEVICE.value
    )
    return {device.serial: device for device in devices if device.serial}


def write_request(
    devices: Iterable[MyPvDevice], with_measurements: bool = True
) -> RscpItem:
    """Create the request to write the settings of all devices."""
    return RscpItem.container(
        RscpTag.MYPV_REQ_WRITE_DEVICES.value,
        (
            RscpItem.container(
                device.item.tag,
                (
                    child
                    for child in device.item.children
                    if with_measurements or child.tag not in _MEASUREMENTS
                ),
            )
            for device in devices
        ),
    )


def boost_request(serial: str, seconds: int) -> RscpItem:
    """Create the request to heat with full power for the given time, 0 stops it."""
    return RscpItem.container(
        RscpTag.MYPV_REQ_INSTANT_BOOST.value,
        [
            RscpItem.container(
                RscpTag.MYPV_DEVICE.value,
                [
                    RscpItem.plain(
                        RscpTag.MYPV_DEVICE_SERIAL.value,
                        RscpType.CString.value,
                        serial,
                    ),
                    RscpItem.plain(
                        RscpTag.MYPV_DEVICE_TIMESPAN_IBOOST.value,
                        RscpType.Uint32.value,
                        seconds,
                    ),
                ],
            )
        ],
    )
