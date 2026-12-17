"""Constants for KR Kidsnote Kit."""
from __future__ import annotations

DOMAIN = "kr_kidsnote_kit"
INTEGRATION_NAME = "KR Kidsnote Kit"
APP_VERSION = "1.0.19"

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_SESSION_COOKIE = "session_cookie"
CONF_INTERVAL_HOURS = "interval_hours"
CONF_CHILD_IDS = "child_ids"
CONF_ARCHIVE_DIR = "archive_dir"

CONF_INCLUDE_ALBUMS = "include_albums"
CONF_INCLUDE_NOTICES = "include_notices"
CONF_INCLUDE_MENUS = "include_menus"
CONF_INCLUDE_SCHEDULES = "include_schedules"
CONF_INCLUDE_MEDICATIONS = "include_medications"
CONF_INCLUDE_RETURN_HOMES = "include_return_homes"
CONF_INCLUDE_TEMPERATURES = "include_temperatures"
CONF_NOTIFY_EVENT = "notify_event"

DEFAULT_INTERVAL_HOURS = 24
MIN_INTERVAL_HOURS = 6
MAX_INTERVAL_HOURS = 168

BACKUP_SPREAD_SECONDS = 30 * 60
STARTUP_STAGGER_SECONDS = 30 * 60
INITIAL_STAGGER_SECONDS = 30
MANUAL_GAP_SECONDS = 15 * 60

EVENT_BACKUP_COMPLETED = "kr_kidsnote_kit_backup_completed"
ISSUE_AUTH_EXPIRED = "auth_expired"

PANEL_URL = "kr-kidsnote-kit"
PANEL_TITLE = "키즈노트 보관함"
PANEL_ICON = "mdi:book-open-page-variant"
API_PREFIX = "/api/kr_kidsnote_kit"
# Under /api/ on purpose: the HA frontend service worker answers navigations
# outside /api, /static, /auth, /local ... with its cached app shell when the
# network is slow (3 s) or returns 404/5xx. Inside the panel iframe that shell
# boots a second HA frontend, which redirects to /auth/authorize (login page).
STATIC_PANEL_URL = f"{API_PREFIX}/panel"
# The panel module is imported by the HA frontend, not navigated to, so it
# keeps the plain static path; only pages inside the iframe need /api.
STATIC_MODULE_URL = "/kr_kidsnote_kit_panel"

DEFAULT_ARCHIVE_SUBDIR = ".storage/kr_kidsnote_kit/archive"
MEDIA_TOKEN_TTL_SECONDS = 900
