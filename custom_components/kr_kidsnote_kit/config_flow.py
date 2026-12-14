"""Config flow, reauth flow, and options flow for KR Kidsnote Kit."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .client import BackupError, HttpError, KidsnoteClient, TransportError
from .const import (
    CONF_ARCHIVE_DIR,
    CONF_CHILD_IDS,
    CONF_INCLUDE_ALBUMS,
    CONF_INCLUDE_MEDICATIONS,
    CONF_INCLUDE_MENUS,
    CONF_INCLUDE_NOTICES,
    CONF_INCLUDE_RETURN_HOMES,
    CONF_INCLUDE_SCHEDULES,
    CONF_INCLUDE_TEMPERATURES,
    CONF_INTERVAL_HOURS,
    CONF_NOTIFY_EVENT,
    CONF_PASSWORD,
    CONF_SESSION_COOKIE,
    CONF_USERNAME,
    DEFAULT_INTERVAL_HOURS,
    DOMAIN,
    INTEGRATION_NAME,
    MAX_INTERVAL_HOURS,
    MIN_INTERVAL_HOURS,
)
from .coordinator import parse_child_ids, resolve_archive_dir
from .kidsnote_auth import (
    AuthError,
    login,
    normalize_cookie,
    normalize_password,
    normalize_username,
)


# Collapsed section on the first setup screen. Only ID and password are shown
# up front; the 2FA session cookie and the archive folder live in here.
SECTION_ADVANCED = "advanced"
# Kept out of strings.json: hassfest rejects URLs in translation strings.
_PLACEHOLDERS = {"kidsnote_url": "www.kidsnote.com"}


def _flatten_sections(user_input: dict[str, Any]) -> dict[str, Any]:
    """Merge section sub-dicts into one flat dict of field values."""
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if key == SECTION_ADVANCED and isinstance(value, Mapping):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def _validate_credentials_sync(
    username: str, password: str, session_cookie: str
) -> str | None:
    """Validate Kidsnote credentials or session cookie; returns error key or None."""
    norm_cookie = normalize_cookie(session_cookie)
    norm_user = normalize_username(username)
    norm_pass = normalize_password(password)

    with KidsnoteClient() as client:
        if norm_cookie:
            client.token = norm_cookie
            try:
                list(client.items("/api/v1/me/children/", alternate="children"))
                return None
            except HttpError as exc:
                if exc.status in (401, 403):
                    return "invalid_auth"
                if exc.status == 429:
                    return "rate_limited"
                return "cannot_connect"
            except (TransportError, BackupError):
                return "cannot_connect"

        if norm_user and norm_pass:
            try:
                token = login(norm_user, norm_pass)
                client.token = token
                list(client.items("/api/v1/me/children/", alternate="children"))
                return None
            except AuthError as exc:
                if exc.reason == "2fa_enabled":
                    return "2fa_enabled"
                if exc.reason in ("invalid_credentials", "blocked"):
                    return "invalid_auth"
                if exc.reason == "rate_limited":
                    return "rate_limited"
                return "cannot_connect"
            except (HttpError, TransportError, BackupError):
                return "cannot_connect"

    return "missing_credentials"


class KidsnoteKitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for KR Kidsnote Kit."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """First setup: Kidsnote ID and password only; everything else has defaults.

        Backup interval, child selection and backup items start at their
        defaults and can be changed later in the options flow ("Configure").
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = _flatten_sections(user_input)
            username = str(user_input.get(CONF_USERNAME, "") or "").strip()
            password = str(user_input.get(CONF_PASSWORD, "") or "")
            session_cookie = str(user_input.get(CONF_SESSION_COOKIE, "") or "").strip()
            archive_dir = str(user_input.get(CONF_ARCHIVE_DIR, "") or "").strip()

            # Path.resolve()/is_dir() touch the disk, so keep them off the event loop.
            try:
                resolved = await self.hass.async_add_executor_job(
                    resolve_archive_dir, self.hass, archive_dir
                )
            except BackupError:
                # The field sits inside a collapsed section, so report it at
                # the top of the form where it is always visible.
                errors["base"] = "invalid_archive_dir"
                resolved = None
            archive_exists = bool(
                archive_dir
                and resolved
                and await self.hass.async_add_executor_job(resolved.is_dir)
            )

            if not errors:
                if session_cookie and not normalize_cookie(session_cookie):
                    errors["base"] = "invalid_session_cookie"
                elif (username and password) or session_cookie:
                    err = await self.hass.async_add_executor_job(
                        _validate_credentials_sync, username, password, session_cookie
                    )
                    if err:
                        errors["base"] = err
                elif username and not password:
                    errors["base"] = "missing_password"
                elif not archive_exists:
                    # Allow offline viewer mode if an existing archive folder is given,
                    # otherwise require login or session_cookie.
                    errors["base"] = "missing_credentials"

            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                data = {
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                    CONF_SESSION_COOKIE: normalize_cookie(session_cookie),
                    CONF_INTERVAL_HOURS: DEFAULT_INTERVAL_HOURS,
                    CONF_CHILD_IDS: "",
                    CONF_ARCHIVE_DIR: archive_dir,
                    CONF_INCLUDE_ALBUMS: True,
                    CONF_INCLUDE_NOTICES: True,
                    CONF_INCLUDE_MENUS: True,
                    CONF_INCLUDE_SCHEDULES: True,
                    CONF_INCLUDE_MEDICATIONS: True,
                    CONF_INCLUDE_RETURN_HOMES: True,
                    CONF_INCLUDE_TEMPERATURES: True,
                    CONF_NOTIFY_EVENT: True,
                }
                return self.async_create_entry(title=INTEGRATION_NAME, data=data)

        previous = _flatten_sections(user_input or {})
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_USERNAME, default=str(previous.get(CONF_USERNAME, "") or "")
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
                ),
                vol.Optional(CONF_PASSWORD, default=""): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.PASSWORD, autocomplete="current-password"
                    )
                ),
                vol.Required(SECTION_ADVANCED): section(
                    vol.Schema(
                        {
                            vol.Optional(CONF_SESSION_COOKIE, default=""): TextSelector(
                                TextSelectorConfig(type=TextSelectorType.PASSWORD)
                            ),
                            vol.Optional(
                                CONF_ARCHIVE_DIR,
                                default=str(previous.get(CONF_ARCHIVE_DIR, "") or ""),
                            ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders=_PLACEHOLDERS,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when credentials or session expire."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            username = str(user_input.get(CONF_USERNAME, "") or "").strip()
            password = str(user_input.get(CONF_PASSWORD, "") or "")
            session_cookie = str(user_input.get(CONF_SESSION_COOKIE, "") or "").strip()

            err = await self.hass.async_add_executor_job(
                _validate_credentials_sync, username, password, session_cookie
            )
            if err:
                errors["base"] = err
            else:
                updated = {
                    **reauth_entry.data,
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                    CONF_SESSION_COOKIE: normalize_cookie(session_cookie),
                }
                # The options flow also stores credentials, and options override
                # data when the coordinator merges them. Drop the stale copies so
                # the new credentials actually take effect.
                options = {
                    k: v
                    for k, v in reauth_entry.options.items()
                    if k not in (CONF_USERNAME, CONF_PASSWORD, CONF_SESSION_COOKIE)
                }
                if options != dict(reauth_entry.options):
                    self.hass.config_entries.async_update_entry(
                        reauth_entry, options=options
                    )
                return self.async_update_reload_and_abort(reauth_entry, data=updated)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_USERNAME, default=reauth_entry.data.get(CONF_USERNAME, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(CONF_PASSWORD, default=""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_SESSION_COOKIE, default=""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders=_PLACEHOLDERS,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return KidsnoteKitOptionsFlow()


class KidsnoteKitOptionsFlow(OptionsFlow):
    """Options flow for KR Kidsnote Kit (never prefills stored passwords or cookies)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}

        if user_input is not None:
            new_password = str(user_input.get(CONF_PASSWORD, "") or "")
            new_cookie = str(user_input.get(CONF_SESSION_COOKIE, "") or "").strip()
            child_ids_raw = str(user_input.get(CONF_CHILD_IDS, "") or "").strip()
            archive_dir = str(user_input.get(CONF_ARCHIVE_DIR, "") or "").strip()

            try:
                parse_child_ids(child_ids_raw)
            except BackupError:
                errors[CONF_CHILD_IDS] = "invalid_child_ids"

            try:
                await self.hass.async_add_executor_job(
                    resolve_archive_dir, self.hass, archive_dir
                )
            except BackupError:
                errors[CONF_ARCHIVE_DIR] = "invalid_archive_dir"

            new_username = str(user_input.get(CONF_USERNAME, "") or "").strip()
            login_changed = bool(new_password or new_cookie) or new_username != str(
                current.get(CONF_USERNAME, "") or ""
            ).strip()
            if not errors and login_changed:
                # Only check with Kidsnote when the login actually changed, so
                # editing other options never sends extra requests.
                # Check whichever login was just changed: a new cookie on its own,
                # otherwise the ID/password pair.
                if new_cookie:
                    check = ("", "", new_cookie)
                else:
                    check = (new_username, new_password or current.get(CONF_PASSWORD, ""), "")
                if check[2] or (check[0] and check[1]):
                    err = await self.hass.async_add_executor_job(
                        _validate_credentials_sync, *check
                    )
                    if err:
                        errors["base"] = err

            if not errors:
                # Preserve existing secret values if left blank in options form
                final_opts = {
                    CONF_USERNAME: str(user_input.get(CONF_USERNAME, "") or "").strip(),
                    CONF_PASSWORD: new_password if new_password else current.get(CONF_PASSWORD, ""),
                    CONF_SESSION_COOKIE: normalize_cookie(new_cookie)
                    if new_cookie
                    else current.get(CONF_SESSION_COOKIE, ""),
                    CONF_INTERVAL_HOURS: max(
                        MIN_INTERVAL_HOURS,
                        int(user_input.get(CONF_INTERVAL_HOURS, DEFAULT_INTERVAL_HOURS)),
                    ),
                    CONF_CHILD_IDS: child_ids_raw,
                    CONF_ARCHIVE_DIR: archive_dir,
                    CONF_INCLUDE_ALBUMS: bool(user_input.get(CONF_INCLUDE_ALBUMS, True)),
                    CONF_INCLUDE_NOTICES: bool(user_input.get(CONF_INCLUDE_NOTICES, True)),
                    CONF_INCLUDE_MENUS: bool(user_input.get(CONF_INCLUDE_MENUS, True)),
                    CONF_INCLUDE_SCHEDULES: bool(user_input.get(CONF_INCLUDE_SCHEDULES, True)),
                    CONF_INCLUDE_MEDICATIONS: bool(user_input.get(CONF_INCLUDE_MEDICATIONS, True)),
                    CONF_INCLUDE_RETURN_HOMES: bool(user_input.get(CONF_INCLUDE_RETURN_HOMES, True)),
                    CONF_INCLUDE_TEMPERATURES: bool(user_input.get(CONF_INCLUDE_TEMPERATURES, True)),
                    CONF_NOTIFY_EVENT: bool(user_input.get(CONF_NOTIFY_EVENT, True)),
                }
                return self.async_create_entry(title="", data=final_opts)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_USERNAME, default=current.get(CONF_USERNAME, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(CONF_PASSWORD, default=""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_SESSION_COOKIE, default=""): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_INTERVAL_HOURS,
                    default=int(current.get(CONF_INTERVAL_HOURS, DEFAULT_INTERVAL_HOURS)),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_INTERVAL_HOURS,
                        max=MAX_INTERVAL_HOURS,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="h",
                    )
                ),
                vol.Optional(
                    CONF_CHILD_IDS, default=current.get(CONF_CHILD_IDS, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_ARCHIVE_DIR, default=current.get(CONF_ARCHIVE_DIR, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_INCLUDE_ALBUMS, default=bool(current.get(CONF_INCLUDE_ALBUMS, True))
                ): BooleanSelector(),
                vol.Optional(
                    CONF_INCLUDE_NOTICES, default=bool(current.get(CONF_INCLUDE_NOTICES, True))
                ): BooleanSelector(),
                vol.Optional(
                    CONF_INCLUDE_MENUS, default=bool(current.get(CONF_INCLUDE_MENUS, True))
                ): BooleanSelector(),
                vol.Optional(
                    CONF_INCLUDE_SCHEDULES, default=bool(current.get(CONF_INCLUDE_SCHEDULES, True))
                ): BooleanSelector(),
                vol.Optional(
                    CONF_INCLUDE_MEDICATIONS,
                    default=bool(current.get(CONF_INCLUDE_MEDICATIONS, True)),
                ): BooleanSelector(),
                vol.Optional(
                    CONF_INCLUDE_RETURN_HOMES,
                    default=bool(current.get(CONF_INCLUDE_RETURN_HOMES, True)),
                ): BooleanSelector(),
                vol.Optional(
                    CONF_INCLUDE_TEMPERATURES,
                    default=bool(current.get(CONF_INCLUDE_TEMPERATURES, True)),
                ): BooleanSelector(),
                vol.Optional(
                    CONF_NOTIFY_EVENT, default=bool(current.get(CONF_NOTIFY_EVENT, True))
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders=_PLACEHOLDERS,
        )
