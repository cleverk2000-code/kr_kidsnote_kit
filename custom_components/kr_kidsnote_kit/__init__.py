"""KR Kidsnote Kit — native Home Assistant Kidsnote archive & viewer integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .client import BackupError
from .const import CONF_ARCHIVE_DIR, DOMAIN
from .coordinator import KidsnoteCoordinator, resolve_archive_dir
from .panel import async_remove_panel, async_setup_panel
from .views import async_register_views

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.CALENDAR, Platform.BUTTON]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up KR Kidsnote Kit from a config entry."""
    # Path.resolve() touches the disk, so resolve the archive folder in the executor.
    try:
        archive_root = await hass.async_add_executor_job(
            resolve_archive_dir,
            hass,
            entry.options.get(CONF_ARCHIVE_DIR, entry.data.get(CONF_ARCHIVE_DIR)),
        )
    except BackupError as err:
        # A stored folder outside the allowed roots will not fix itself by
        # retrying, so fail with a clear message instead of an unexpected error.
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_archive_dir",
        ) from err
    coordinator = KidsnoteCoordinator(hass, entry, archive_root)
    await coordinator.async_prepare_archive()
    coordinator.async_set_updated_data(coordinator.startup_metrics())

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "coordinator": coordinator,
    }

    async_register_views(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_setup_panel(hass)

    def _on_stop(_event: Event) -> None:
        coordinator.stop_worker()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    # Start the background worker last: if anything above fails, setup is
    # retried and no orphaned worker thread is left talking to Kidsnote.
    await coordinator.async_start_worker()
    # Large NAS scans can exceed HA's whole-startup deadline. The panel and
    # backup state are ready; populate non-critical statistics off the startup path.
    entry.async_create_background_task(hass, coordinator.async_refresh(), f'{DOMAIN}_archive_metrics')
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration cleanly when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry and stop the backup worker cleanly."""
    ed = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if ed and "coordinator" in ed:
        await hass.async_add_executor_job(ed["coordinator"].stop_worker)

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)

    if not hass.data.get(DOMAIN):
        await async_remove_panel(hass)

    return unload_ok
