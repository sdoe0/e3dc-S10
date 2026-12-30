"""Main Service interfaces, acts as proxy for actual execution."""

from datetime import time
import logging
from typing import Any

from e3dc._rscpTags import RscpTag
import voluptuous as vol

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import (
    DeviceEntry,
    DeviceRegistry,
    async_get,
)
from .const import (
    DOMAIN,
    SERVICE_SET_POWER_LIMITS,
    SERVICE_CLEAR_POWER_LIMITS,
    SERVICE_MANUAL_CHARGE,
    SERVICE_MYPV_BOOST,
    SERVICE_MYPV_SET_WINDOW,
    SERVICE_SEND_TELEGRAM,
)
from .coordinator import E3DCCoordinator
from .mypv import WEEKDAYS
from .rscp_item import build_request, is_base_namespace, is_plain_query

_LOGGER = logging.getLogger(__name__)

ATTR_DEVICEID = "device_id"
ATTR_MAX_CHARGE = "max_charge"
ATTR_MAX_DISCHARGE = "max_discharge"
ATTR_CHARGE_AMOUNT = "charge_amount"
ATTR_DURATION = "duration"
ATTR_WINDOW = "window"
ATTR_ACTIVE = "active"
ATTR_WEEKDAYS = "weekdays"
ATTR_START = "start"
ATTR_STOP = "stop"
ATTR_TEMPERATURE = "temperature"
ATTR_TAG = "tag"
ATTR_TYPE = "type"
ATTR_VALUE = "value"
ATTR_ALLOW_WRITE = "allow_write"

SCHEMA_CLEAR_POWER_LIMITS = vol.Schema(
    {
        vol.Required(ATTR_DEVICEID): str,
    }
)

SCHEMA_SET_POWER_LIMITS = vol.Schema(
    {
        vol.Required(ATTR_DEVICEID): str,
        vol.Optional(ATTR_MAX_CHARGE): vol.All(int, vol.Range(min=0)),
        vol.Optional(ATTR_MAX_DISCHARGE): vol.All(int, vol.Range(min=0)),
    }
)

SCHEMA_MANUAL_CHARGE = vol.Schema(
    {
        vol.Required(ATTR_DEVICEID): str,
        vol.Optional(ATTR_CHARGE_AMOUNT): vol.All(int, vol.Range(min=0)),
    }
)

SCHEMA_MYPV_BOOST = vol.Schema(
    {
        vol.Required(ATTR_DEVICEID): str,
        vol.Optional(ATTR_DURATION, default=15): vol.All(
            int, vol.Range(min=0, max=240)
        ),
    }
)

SCHEMA_MYPV_SET_WINDOW = vol.Schema(
    {
        vol.Required(ATTR_DEVICEID): str,
        vol.Required(ATTR_WINDOW): vol.All(int, vol.Range(min=1)),
        vol.Optional(ATTR_ACTIVE): cv.boolean,
        vol.Optional(ATTR_WEEKDAYS): cv.weekdays,
        vol.Optional(ATTR_START): cv.time,
        vol.Optional(ATTR_STOP): cv.time,
        # The portal of E3DC has the same limits
        vol.Optional(ATTR_TEMPERATURE): vol.All(
            vol.Coerce(float), vol.Range(min=35, max=65)
        ),
    }
)

SCHEMA_SEND_TELEGRAM = vol.Schema(
    {
        vol.Required(ATTR_DEVICEID): str,
        vol.Required(ATTR_TAG): vol.Any(int, str),
        vol.Optional(ATTR_TYPE): str,
        vol.Optional(ATTR_VALUE): cv.match_all,
        vol.Optional(ATTR_ALLOW_WRITE, default=False): cv.boolean,
    }
)


async def async_setup_services(hass: HomeAssistant) -> None:
    """Central hook to register all services, called by component setup."""

    # hass.services.register(DOMAIN, "servicename", lambda, schema)
    async def async_call_set_power_limits(call: ServiceCall) -> None:
        await _async_set_power_limits(hass, call)

    hass.services.async_register(
        domain=DOMAIN,
        service=SERVICE_SET_POWER_LIMITS,
        service_func=async_call_set_power_limits,
        schema=SCHEMA_SET_POWER_LIMITS,
    )

    async def async_call_clear_power_limits(call: ServiceCall) -> None:
        await _async_clear_power_limits(hass, call)

    hass.services.async_register(
        domain=DOMAIN,
        service=SERVICE_CLEAR_POWER_LIMITS,
        service_func=async_call_clear_power_limits,
        schema=SCHEMA_CLEAR_POWER_LIMITS,
    )

    async def async_call_manual_charge(call: ServiceCall) -> None:
        await _async_manual_charge(hass, call)

    hass.services.async_register(
        domain=DOMAIN,
        service=SERVICE_MANUAL_CHARGE,
        service_func=async_call_manual_charge,
        schema=SCHEMA_MANUAL_CHARGE,
    )

    async def async_call_mypv_boost(call: ServiceCall) -> None:
        await _async_mypv_boost(hass, call)

    hass.services.async_register(
        domain=DOMAIN,
        service=SERVICE_MYPV_BOOST,
        service_func=async_call_mypv_boost,
        schema=SCHEMA_MYPV_BOOST,
    )

    async def async_call_mypv_set_window(call: ServiceCall) -> None:
        await _async_mypv_set_window(hass, call)

    hass.services.async_register(
        domain=DOMAIN,
        service=SERVICE_MYPV_SET_WINDOW,
        service_func=async_call_mypv_set_window,
        schema=SCHEMA_MYPV_SET_WINDOW,
    )

    async def async_call_send_telegram(call: ServiceCall) -> ServiceResponse:
        return await _async_send_telegram(hass, call)

    hass.services.async_register(
        domain=DOMAIN,
        service=SERVICE_SEND_TELEGRAM,
        service_func=async_call_send_telegram,
        schema=SCHEMA_SEND_TELEGRAM,
        supports_response=SupportsResponse.OPTIONAL,
    )


def _resolve_device_id(hass: HomeAssistant, devid: str) -> E3DCCoordinator:
    """Resolve a device ID to its coordinator."""
    dev_reg: DeviceRegistry = async_get(hass)
    dev: DeviceEntry = dev_reg.async_get(devid)
    if dev is None:
        raise HomeAssistantError(
            f"{SERVICE_SET_POWER_LIMITS}: Unkown device ID {devid}."
        )

    identifier: tuple(str, str)  # = next(iter(dev.identifiers))
    uid: str | None = None

    for identifier in dev.identifiers:
        domain: str = identifier[0]
        if domain == DOMAIN:
            uid = identifier[1]
            break

    if uid not in hass.data[DOMAIN]:
        raise HomeAssistantError(
            f"{SERVICE_SET_POWER_LIMITS}: Device {devid} is no E3DC."
        )

    return hass.data[DOMAIN][uid]


def _resolve_mypv_device_id(
    hass: HomeAssistant, devid: str
) -> tuple[E3DCCoordinator, str]:
    """Resolve the device ID of a my-PV device to its E3DC and its serial number."""
    dev = async_get(hass).async_get(devid)
    if dev is not None:
        coordinator: E3DCCoordinator
        for coordinator in hass.data[DOMAIN].values():
            for serial in coordinator.mypv_devices:
                if coordinator.mypv_identifier(serial) in dev.identifiers:
                    return coordinator, serial
    raise HomeAssistantError(
        f"Device {devid} is no my-PV device or it is not available at the moment."
    )


async def _async_set_power_limits(hass: HomeAssistant, call: ServiceCall) -> None:
    """Extract service information and relay to coordinator."""
    coordinator: E3DCCoordinator = _resolve_device_id(
        hass, call.data.get(ATTR_DEVICEID)
    )
    max_charge: int | None = call.data.get(ATTR_MAX_CHARGE)
    max_discharge: int | None = call.data.get(ATTR_MAX_DISCHARGE)
    if max_charge is None and max_discharge is None:
        raise HomeAssistantError(
            f"{SERVICE_SET_POWER_LIMITS}: Need to set at least one of {ATTR_MAX_CHARGE} or {ATTR_MAX_DISCHARGE}"
        )
    await coordinator.async_set_power_limits(
        max_charge=max_charge, max_discharge=max_discharge
    )


async def _async_clear_power_limits(hass: HomeAssistant, call: ServiceCall) -> None:
    """Extract service information and relay to coordinator."""
    coordinator: E3DCCoordinator = _resolve_device_id(
        hass, call.data.get(ATTR_DEVICEID)
    )
    await coordinator.async_clear_power_limits()


async def _async_manual_charge(hass: HomeAssistant, call: ServiceCall) -> None:
    """Extract service information and relay to coordinator."""
    coordinator: E3DCCoordinator = _resolve_device_id(
        hass, call.data.get(ATTR_DEVICEID)
    )
    charge_amount: int = call.data.get(ATTR_CHARGE_AMOUNT)
    await coordinator.async_manual_charge(charge_amount_wh=charge_amount)


async def _async_mypv_boost(hass: HomeAssistant, call: ServiceCall) -> None:
    """Extract service information and relay to coordinator."""
    coordinator, serial = _resolve_mypv_device_id(hass, call.data[ATTR_DEVICEID])
    await coordinator.async_boost_mypv_device(serial, call.data[ATTR_DURATION] * 60)


def _seconds(value: time) -> int:
    """Convert a time of day to seconds since midnight."""
    return value.hour * 3600 + value.minute * 60 + value.second


async def _async_mypv_set_window(hass: HomeAssistant, call: ServiceCall) -> None:
    """Extract service information and relay to coordinator."""
    coordinator, serial = _resolve_mypv_device_id(hass, call.data[ATTR_DEVICEID])

    settings: dict[RscpTag, Any] = {}
    if ATTR_ACTIVE in call.data:
        settings[RscpTag.MYPV_DEVICE_BOOST_ACTIVE] = call.data[ATTR_ACTIVE]
    if ATTR_WEEKDAYS in call.data:
        settings[RscpTag.MYPV_DEVICE_BOOST_WEEKDAYS] = sum(
            1 << WEEKDAYS.index(day) for day in set(call.data[ATTR_WEEKDAYS])
        )
    if ATTR_START in call.data:
        settings[RscpTag.MYPV_DEVICE_BOOST_START] = _seconds(call.data[ATTR_START])
    if ATTR_STOP in call.data:
        settings[RscpTag.MYPV_DEVICE_BOOST_STOP] = _seconds(call.data[ATTR_STOP])
    if ATTR_TEMPERATURE in call.data:
        settings[RscpTag.MYPV_DEVICE_BOOST_TEMPERATURE] = call.data[ATTR_TEMPERATURE]
    if not settings:
        raise HomeAssistantError(
            f"{SERVICE_MYPV_SET_WINDOW}: Need to change at least one setting"
        )

    window: int = call.data[ATTR_WINDOW]
    await coordinator.async_change_mypv_device(
        serial, lambda device: device.with_window(window, settings)
    )


async def _async_send_telegram(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    """Check the telegram, relay it to the coordinator and return the answer."""
    coordinator: E3DCCoordinator = _resolve_device_id(hass, call.data[ATTR_DEVICEID])
    try:
        request = build_request(
            call.data[ATTR_TAG], call.data.get(ATTR_TYPE), call.data.get(ATTR_VALUE)
        )
    except ValueError as ex:
        raise HomeAssistantError(f"{SERVICE_SEND_TELEGRAM}: {ex}") from ex

    if is_base_namespace(request):
        raise HomeAssistantError(
            f"{SERVICE_SEND_TELEGRAM}: Tags of the namespace RSCP are not allowed, they "
            "could lock you out of your E3DC"
        )
    if not call.data[ATTR_ALLOW_WRITE] and not is_plain_query(request):
        raise HomeAssistantError(
            f"{SERVICE_SEND_TELEGRAM}: This does not look like a mere query, set "
            f"{ATTR_ALLOW_WRITE} if you really want to send it"
        )
    answer = await coordinator.async_send_telegram(request)
    return answer.as_dict()
