"""E3DC Button platform."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import E3DCCoordinator
from .mypv_entity import BUTTONS, MyPvBoostButton, async_add_mypv_entities


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Initialize Button Platform."""
    assert isinstance(entry.unique_id, str)
    coordinator: E3DCCoordinator = hass.data[DOMAIN][entry.unique_id]
    async_add_mypv_entities(
        entry,
        coordinator,
        async_add_entities,
        lambda coordinator, serial: [
            MyPvBoostButton(coordinator, serial, description) for description in BUTTONS
        ],
    )
