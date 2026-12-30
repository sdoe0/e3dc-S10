"""Diagnostics support for E3DC RSCP."""
from __future__ import annotations

from collections.abc import Callable
from copy import copy
from functools import wraps
import logging
from threading import RLock
from typing import Any

from e3dc import E3DC, SendError, NotAvailableError, RSCPKeyError, AuthenticationError
from e3dc._e3dc_rscp_local import BUFFER_SIZE, E3DC_RSCP_local
from e3dc._RSCPEncryptDecrypt import BLOCK_SIZE
from e3dc._rscpLib import rscpFindTag, rscpFrame, rscpFrameDecode
from e3dc._rscpTags import RscpTag, RscpType, PowermeterType

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError

from .const import CONF_RSCPKEY
from .mypv import MyPvDevice, boost_request, parse_devices, write_request
from .rscp_item import RscpItem, RscpRequestError, frame_size

_LOGGER = logging.getLogger(__name__)


def e3dc_call(func):
    """Wrap e3dc call in boilerplate exception handling."""

    @wraps(func)
    def wrapper_handle_e3dc_ex(*args, **kwargs) -> Any:
        """Send a call to E3DC asynchronusly and do general exception handling."""
        try:
            # All calls share a single encrypted connection, they must not overlap.
            with args[0].lock:
                return func(*args, **kwargs)
        except NotAvailableError as ex:
            _LOGGER.debug("E3DC is unavailable: %s", ex, exc_info=True)
            raise HomeAssistantError(
                "Communication Failure: E3DC mot available"
            ) from ex
        except SendError as ex:
            _LOGGER.debug("Communication error with E3DC: %s", ex, exc_info=True)
            raise HomeAssistantError(
                "Communication Failure: Failed to send data"
            ) from ex
        except AuthenticationError as ex:
            _LOGGER.debug("Failed to authenticate with E3DC: %s", ex, exc_info=True)
            raise ConfigEntryAuthFailed("Failed to authenticate with E3DC") from ex
        except RSCPKeyError as ex:
            _LOGGER.debug("Encryption error with E3DC, key invalid: %s", ex, exc_info=True)
            raise ConfigEntryAuthFailed(
                "Encryption Error with E3DC, key invalid"
            ) from ex
        except RscpRequestError as ex:
            _LOGGER.debug("E3DC rejected a request: %s", ex, exc_info=True)
            raise HomeAssistantError(f"E3DC rejected the request, {ex}") from ex
        except (HomeAssistantError, ConfigEntryAuthFailed):
            raise
        except Exception as ex:
            _LOGGER.debug("Fatal error when talking to E3DC: %s", ex, exc_info=True)
            raise HomeAssistantError("Fatal error when talking to E3DC") from ex

    return wrapper_handle_e3dc_ex


class E3DCProxy:
    """Proxies requests to pye3dc, takes care of error and async handling."""

    # TODO: move to readonly properties
    e3dc: E3DC = None
    e3dc_config: dict[str, Any] = None
    _hass: HomeAssistant = None
    _config: ConfigEntry = None
    _host: str
    _username: str
    _password: str
    _rscpkey: str

    def __init__(self, _hass: HomeAssistant, _config: ConfigEntry | dict[str, str]):
        """Initialize E3DC Proxy and connect."""
        self._hass = _hass
        self._config = _config
        self.e3dc_config = {}
        self.lock = RLock()

        if isinstance(_config, ConfigEntry):
            self._host = self._config.data.get(CONF_HOST)
            self._username = self._config.data.get(CONF_USERNAME)
            self._password = self._config.data.get(CONF_PASSWORD)
            self._rscpkey = self._config.data.get(CONF_RSCPKEY)
        else:
            self._host = _config[CONF_HOST]
            self._username = _config[CONF_USERNAME]
            self._password = _config[CONF_PASSWORD]
            self._rscpkey = _config[CONF_RSCPKEY]

    @e3dc_call
    def connect(self, config: dict[str, Any] | None = None):
        """Connect to E3DC with an optional device setup."""
        if config is None:
            config = {}

        self.e3dc = E3DC(
            E3DC.CONNECT_LOCAL,
            username=self._username,
            password=self._password,
            ipAddress=self._host,
            key=self._rscpkey,
            configuration=config,
        )

        self.e3dc_config = config

    @e3dc_call
    def disconnect(self):
        """Disconnect from E3DC if connected."""
        if self.e3dc is None:
            return
        if self.e3dc.rscp.isConnected():
            self.e3dc.disconnect()
        self.e3dc = None

    @e3dc_call
    def get_db_data(self, timestamp: int, timespan_seconds: int) -> dict[str, Any]:
        """Return the statics data for the specified timespan."""
        return self.e3dc.get_db_data_timestamp(timestamp, timespan_seconds, True)

    @e3dc_call
    def get_manual_charge(self) -> dict[str, Any]:
        """Poll manual charging state."""
        try:
            data = self.e3dc.sendRequest(
                (RscpTag.EMS_REQ_GET_MANUAL_CHARGE, RscpType.NoneType, None), keepAlive=True
            )

            result: dict[str, Any] = {}
            result["active"] = rscpFindTag(data, RscpTag.EMS_MANUAL_CHARGE_ACTIVE)[2]

            # These seem to be kAh per individual cell, so this is considered very strange.
            # To get this working for a start, we assume 3,65 V per cell, taking my own unit
            # as a base, but this obviously will need some real work to base this on
            # current voltages.
            # Round to Watts, this should prevent negative values in the magnitude of 10^-6,
            # which are probably floating point errors.
            tmp = rscpFindTag(data, RscpTag.EMS_MANUAL_CHARGE_ENERGY_COUNTER)[2]
            powerfactor = 3.65
            result["energy"] = round(tmp * powerfactor, 3)

            # The timestamp seem to correctly show the UTC Date when manual charging started
            # Not yet enabled, just for reference.
            # self._mydata["manual-charge-start"] = rscpFindTag(
            #     request_data, "EMS_MANUAL_CHARGE_LASTSTART"
            # )[2]
        except SendError:
            _LOGGER.debug("Failed to query manual charging data, might be related to a recent E3DC API change, ignoring the error, reverting to empty defaults.")
            result: dict[str, Any] = {}
            result["active"] = False
            result["energy"] = 0

        return result

    @e3dc_call
    def get_power_settings(self) -> dict[str, Any]:
        """Retrieve current power settings."""
        return self.e3dc.get_power_settings(keepAlive=True)

    @e3dc_call
    def get_powermeters(self) -> dict[str, Any]:
        """Load available powermeters from E3DC."""
        return self.e3dc.get_powermeters(keepAlive=True)

    @e3dc_call
    def get_powermeters_data(self) -> dict[str, Any]:
        """Poll all powermeters for their current readings."""
        data = self.e3dc.get_powermeters_data(keepAlive=True)
        result: dict[str, Any] = {}

        # Process and aggregate the data for each found powermeter
        for meter in data:
            # skip the root powermeter
            if meter["type"] == PowermeterType.PM_TYPE_ROOT.value:
                continue

            # TODO: Rewrite the config so that we can index into it.
            for config in self.e3dc_config["powermeters"]:
                if meter["index"] != config["index"]:
                    continue

                result[config["key"]] = (
                    meter["power"]["L1"] + meter["power"]["L2"] + meter["power"]["L3"]
                )

                # TODO: Store the total key in the config as well.
                result[config["key"] + "-total"] = (
                    meter["energy"]["L1"]
                    + meter["energy"]["L2"]
                    + meter["energy"]["L3"]
                )

                if config["negate-measure"]:
                    result[config["key"]] *= -1
                    result[config["key"] + "-total"] *= -1

        return result

    @e3dc_call
    def get_software_version(self) -> str:
        """Return the current software version of the E3DC."""
        return self.e3dc.sendRequestTag(RscpTag.INFO_REQ_SW_RELEASE, keepAlive=True)

    @e3dc_call
    def get_time(self) -> int:
        """Get current local timestamp."""
        return self.e3dc.sendRequestTag(RscpTag.INFO_REQ_TIME, keepAlive=True)

    @e3dc_call
    def get_timeutc(self) -> int:
        """Get current local timestamp."""
        return self.e3dc.sendRequestTag(RscpTag.INFO_REQ_UTC_TIME, keepAlive=True)

    @e3dc_call
    def get_timezone(self) -> str:
        """Load the E3DC Timezone."""
        return self.e3dc.sendRequestTag(RscpTag.INFO_REQ_TIME_ZONE, keepAlive=True)

    @e3dc_call
    def poll(self) -> dict[str, Any]:
        """Poll E3DC current state."""
        return self.e3dc.poll(keepAlive=True)

    @e3dc_call
    def start_manual_charge(self, charge_amount_wh: int) -> None:
        """Initiate the manual charging process, zero will stop charging."""
        result_data = self.e3dc.sendRequest(
            (RscpTag.EMS_REQ_START_MANUAL_CHARGE, RscpType.Uint32, charge_amount_wh),
            keepAlive=True,
        )
        result: bool = result_data[2]

        if not result:
            _LOGGER.warning("Manual charging could not be activated")

    @e3dc_call
    def set_power_limits(
        self,
        enable: bool,
        max_charge: int | None = None,
        max_discharge: int | None = None,
        discharge_start: int | None = None,
    ) -> None:
        """Set or clear power limits."""
        result: int = self.e3dc.set_power_limits(
            enable, max_charge, max_discharge, discharge_start, True
        )

        if result == -1:
            raise HomeAssistantError("Failed to clear power limits")
        if result == 1:
            _LOGGER.warning("The given power limits are not optimal, continuing anyway")

    @e3dc_call
    def set_powersave(self, enabled: bool):
        """Set powersaving flag."""
        # The call would normally return the new state, however, various e3dc's
        # react differently here, my E3DC does not work as the way e3dc lib is
        # implemented, so so far we ignore the return value. If the change was
        # unsuccessful, the next polling cycle will reset this to the actual
        # value.
        # TODO: Find a way to deal with the powersaving api
        self.e3dc.set_powersave(enabled, True)

    @e3dc_call
    def set_weather_regulated_charge(self, enabled: bool):
        """Set weather regulated charging flag."""
        # The call would normally return the new state, however, various e3dc's
        # react differently here, my E3DC does not work as the way e3dc lib is
        # implemented, so so far we ignore the return value. If the change was
        # unsuccessful, the next polling cycle will reset this to the actual
        # value.
        # TODO: Find a way to deal with the weather regulation api
        self.e3dc.set_weather_regulated_charge(enabled, True)

    @e3dc_call
    def send_telegram(self, request: RscpItem) -> RscpItem:
        """Send any RSCP request and return the answer."""
        return self._transfer(request)

    @e3dc_call
    def get_mypv_devices(self) -> dict[str, MyPvDevice]:
        """Load the my-PV devices controlled by the E3DC, indexed by serial number."""
        request = RscpItem(RscpTag.MYPV_REQ_LIST_DEVICES.value)
        return parse_devices(self._transfer(request, retries=1))

    @e3dc_call
    def change_mypv_device(
        self, serial: str, change: Callable[[MyPvDevice], MyPvDevice]
    ) -> None:
        """Change the settings of a my-PV device."""
        devices = self.get_mypv_devices()
        if serial not in devices:
            raise HomeAssistantError("The E3DC does not report this my-PV device")
        try:
            devices[serial] = change(devices[serial])
        except ValueError as ex:
            raise HomeAssistantError(f"Cannot change my-PV device: {ex}") from ex

        # Always send all devices, it is unknown what happens to omitted ones.
        try:
            answer = self._transfer(write_request(devices.values()))
        except RscpRequestError as ex:
            _LOGGER.debug("Writing my-PV devices again without measurements: %s", ex)
            answer = self._transfer(
                write_request(devices.values(), with_measurements=False)
            )
        _LOGGER.debug("Answer after writing my-PV devices: %s", answer.as_dict())

    @e3dc_call
    def boost_mypv_device(self, serial: str, seconds: int) -> None:
        """Heat with full power for the given time, zero will stop the boost."""
        answer = self._transfer(boost_request(serial, seconds))
        _LOGGER.debug("Answer to my-PV boost request: %s", answer.as_dict())

    def _transfer(self, request: RscpItem, retries: int = 0) -> RscpItem:
        """Exchange a telegram using the connection of pye3dc.

        In contrast to pye3dc, unknown tags are accepted and an error reported by the
        E3DC neither closes the connection nor is it mistaken for a failed login.
        Requests which are not idempotent must not be repeated, so this is opt-in.
        """
        if not self.e3dc.rscp.isConnected():
            # Any query makes pye3dc connect and log in.
            self.e3dc.sendRequestTag(RscpTag.INFO_REQ_UTC_TIME, keepAlive=True)

        rscp: E3DC_RSCP_local = self.e3dc.rscp
        try:
            rscp.socket.sendall(rscp.encdec.encrypt(rscpFrame(request.encode())))
            answer = RscpItem.decode(_receive_frame(rscp))
        except OSError as ex:
            rscp.disconnect()
            if retries > 0:
                return self._transfer(request, retries - 1)
            raise SendError(f"Connection lost: {ex}") from ex
        except Exception:
            rscp.disconnect()
            raise

        if answer.error:
            raise RscpRequestError(answer.tag, answer.error)
        return answer


def _receive_frame(rscp: E3DC_RSCP_local) -> bytes:
    """Receive a complete frame, which may arrive in several parts."""
    encrypted = b""
    while True:
        part = rscp.socket.recv(BUFFER_SIZE)
        if not part:
            raise ConnectionError("closed by E3DC")
        encrypted += part
        if len(encrypted) % BLOCK_SIZE != 0:
            continue

        # Decrypting alters the state of the cipher, so keep it only once the frame is
        # complete. pye3dc strips trailing zeros, although they may belong to the frame.
        cipher = copy(rscp.encdec)
        plain = cipher.decrypt(encrypted).ljust(len(encrypted), b"\0")
        size = frame_size(plain)
        if size is not None and size <= len(plain):
            rscp.encdec = cipher
            return rscpFrameDecode(plain[:size])[0]
