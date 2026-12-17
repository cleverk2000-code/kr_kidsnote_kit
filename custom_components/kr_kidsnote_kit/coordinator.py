"""Coordinator and background paced backup scheduler for KR Kidsnote Kit."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import math
from pathlib import Path
import random
import secrets
from threading import Event, Lock, Thread
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .archive import Archive, write_json
from .archive_service import ArchiveService, read_json
from .client import BackupError, HttpError, KidsnoteClient, identifier
from .const import (
    BACKUP_SPREAD_SECONDS,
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
    DEFAULT_ARCHIVE_SUBDIR,
    DEFAULT_INTERVAL_HOURS,
    DOMAIN,
    EVENT_BACKUP_COMPLETED,
    INITIAL_STAGGER_SECONDS,
    ISSUE_AUTH_EXPIRED,
    MANUAL_GAP_SECONDS,
    MEDIA_TOKEN_TTL_SECONDS,
    MIN_INTERVAL_HOURS,
    STARTUP_STAGGER_SECONDS,
)
from .kidsnote_auth import (
    AuthError,
    login,
    normalize_cookie,
    normalize_password,
    normalize_username,
)
from .pacing import RequestDeferred, RequestPacer, Stopping

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)
COMPLETED_STATES = ("success", "partial")


def parse_child_ids(raw: str | list[Any] | None) -> set[str]:
    if not raw:
        return set()
    tokens = raw if isinstance(raw, list) else str(raw).replace(" ", ",").split(",")
    result: set[str] = set()
    for tok in tokens:
        cleaned = str(tok).strip()
        if not cleaned:
            continue
        cid = identifier(cleaned)
        if cid.startswith("0"):
            raise BackupError("Child IDs must be positive integers.")
        result.add(cid)
    return result


# hass.data key (outside hass.data[DOMAIN], whose keys are entry ids) that maps
# an archive folder to the backup thread that last used it.
_WORKERS_KEY = f"{DOMAIN}_workers"


def resolve_archive_dir(hass: HomeAssistant, custom_dir: str | None) -> Path:
    """Resolve and validate archive directory inside HA-accessible safe roots."""
    default_root = Path(hass.config.path(DEFAULT_ARCHIVE_SUBDIR)).resolve()
    if not custom_dir or not custom_dir.strip():
        return default_root
    candidate = Path(custom_dir.strip()).resolve()
    allowed_roots = [
        Path(hass.config.config_dir).resolve(),
        Path("/media").resolve(),
        Path("/share").resolve(),
    ]
    for base in allowed_roots:
        try:
            candidate.relative_to(base)
            return candidate
        except ValueError:
            continue
    raise BackupError(
        "Archive directory must be inside Home Assistant config, /media, or /share."
    )


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _epoch(value: Any) -> float:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def effective_interval(hours: int) -> int:
    return max(int(hours), MIN_INTERVAL_HOURS)


def first_run_delay(
    status: dict[str, Any],
    interval_hours: int,
    now: float,
    *,
    resuming: bool,
    has_login: bool,
) -> float:
    if not has_login:
        return 0.0
    if resuming:
        return 5.0
    if not status.get("last_success_at"):
        return random.uniform(5, INITIAL_STAGGER_SECONDS)
    finished = _epoch(status.get("finished_at")) if status.get("state") in COMPLETED_STATES else 0.0
    due = finished + interval_hours * 3600 + random.uniform(0, BACKUP_SPREAD_SECONDS) if finished else 0.0
    if due > now:
        return due - now
    return random.uniform(60, STARTUP_STAGGER_SECONDS)


def write_status(path: Path, status: dict[str, Any]) -> None:
    previous = read_json(path)
    if status.get("state") == "success":
        status["last_success_at"] = status["finished_at"]
    else:
        status["last_success_at"] = previous.get("last_success_at")
    write_json(path, status)


class BackupController:
    """Thread-safe bridge between HA UI/buttons and the paced backup worker."""

    def __init__(self, pacer: RequestPacer, last_finished: float = 0.0) -> None:
        self.pacer = pacer
        self.wake = Event()
        self._lock = Lock()
        self.last_finished = last_finished
        self.running = False
        self.next_run = 0.0
        self.phase = ""
        self.records = 0
        self.unchanged = 0
        self.downloaded = 0
        self.phase_seen = 0
        self.phase_total: int | None = None
        self.eta_seconds: int | None = None

    def set_running(self, value: bool) -> None:
        with self._lock:
            self.running = value
            if not value:
                self.last_finished = time.time()
            else:
                self.phase = ""
                self.records = 0
                self.unchanged = 0
                self.downloaded = 0
                self.phase_seen = 0
                self.phase_total = None
                self.eta_seconds = None

    def set_progress(
        self,
        phase: str,
        records: int,
        unchanged: int,
        downloaded: int,
        phase_seen: int = 0,
        phase_total: int | None = None,
        eta_seconds: int | None = None,
    ) -> None:
        with self._lock:
            self.phase = phase
            self.records = records
            self.unchanged = unchanged
            self.downloaded = downloaded
            self.phase_seen = phase_seen
            self.phase_total = phase_total
            self.eta_seconds = eta_seconds

    def set_next_run(self, when: float) -> None:
        with self._lock:
            self.next_run = when

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "cooldown_until": self.pacer.cooldown_until,
                "next_run": self.next_run,
                "progress": {
                    "phase": self.phase,
                    "records": self.records,
                    "unchanged": self.unchanged,
                    "downloaded": self.downloaded,
                    "phase_seen": self.phase_seen,
                    "phase_total": self.phase_total,
                    "eta_seconds": self.eta_seconds,
                }
                if self.running
                else None,
            }

    def trigger(self) -> tuple[int, dict[str, Any]]:
        now = time.time()
        with self._lock:
            if self.running or self.wake.is_set():
                return 409, {
                    "accepted": False,
                    "reason": "already_running",
                    "message": "이미 백업이 진행 중입니다.",
                }
            if self.pacer.cooldown_until > now:
                remaining = max(1, int(math.ceil((self.pacer.cooldown_until - now) / 60)))
                return 429, {
                    "accepted": False,
                    "reason": "cooldown",
                    "cooldown_until": self.pacer.cooldown_until,
                    "message": f"키즈노트 서버 보호 대기 중입니다. 약 {remaining}분 후에 다시 시도할 수 있습니다.",
                }
            wait = self.last_finished + MANUAL_GAP_SECONDS - now
            if wait > 0:
                minutes = max(1, int(math.ceil(wait / 60)))
                return 429, {
                    "accepted": False,
                    "reason": "recent",
                    "message": f"방금 동기화를 마쳤어요. 약 {minutes}분 후에 다시 할 수 있어요.",
                }
            self.wake.set()
            return 202, {"accepted": True, "message": "동기화를 시작합니다."}


class KidsnoteCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Manages local archive metrics, signed media tokens, and paced background backup."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, archive_root: Path
    ) -> None:
        """archive_root comes from resolve_archive_dir, run in the executor."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=60),
        )
        self.entry = entry
        self.archive_root = archive_root
        self.service = ArchiveService(self.archive_root)
        self._stop = Event()
        self.pacer = RequestPacer(self._stop)
        self.controller = BackupController(self.pacer)
        self._worker: Thread | None = None
        self._media_secret = secrets.token_bytes(32)
        self._initial_status: dict[str, Any] | None = None

    def _effective_options(self) -> dict[str, Any]:
        merged = {**self.entry.data, **self.entry.options}
        hours = effective_interval(int(merged.get(CONF_INTERVAL_HOURS, DEFAULT_INTERVAL_HOURS)))
        try:
            child_ids = parse_child_ids(merged.get(CONF_CHILD_IDS))
        except BackupError:
            child_ids = set()
        return {
            "username": str(merged.get(CONF_USERNAME, "") or ""),
            "password": str(merged.get(CONF_PASSWORD, "") or ""),
            "session_cookie": str(merged.get(CONF_SESSION_COOKIE, "") or ""),
            "interval_hours": hours,
            "child_ids": child_ids,
            "include_albums": bool(merged.get(CONF_INCLUDE_ALBUMS, True)),
            "include_notices": bool(merged.get(CONF_INCLUDE_NOTICES, True)),
            "include_menus": bool(merged.get(CONF_INCLUDE_MENUS, True)),
            "include_schedules": bool(merged.get(CONF_INCLUDE_SCHEDULES, True)),
            "include_medications": bool(merged.get(CONF_INCLUDE_MEDICATIONS, True)),
            "include_return_homes": bool(merged.get(CONF_INCLUDE_RETURN_HOMES, True)),
            "include_temperatures": bool(merged.get(CONF_INCLUDE_TEMPERATURES, True)),
            "notify_event": bool(merged.get(CONF_NOTIFY_EVENT, True)),
        }

    def has_credentials(self) -> bool:
        opts = self._effective_options()
        return bool(
            (normalize_username(opts["username"]) and normalize_password(opts["password"]))
            or normalize_cookie(opts["session_cookie"])
        )

    def issue_media_token(self, user_id: str) -> str:
        exp = int(time.time()) + MEDIA_TOKEN_TTL_SECONDS
        payload = f"{user_id}:{exp}"
        sig = hmac.new(self._media_secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{exp}.{sig}"

    def verify_media_token(self, token: str, user_id: str | None = None) -> bool:
        if not token or "." not in token:
            return False
        exp_str, sig = token.split(".", 1)
        if not exp_str.isdecimal():
            return False
        exp = int(exp_str)
        if exp < int(time.time()):
            return False
        # When user_id is None (<img>/<video> direct browser GET), validate against issued signature set
        # by verifying with our per-instance bucket key ("viewer") or specific user_id.
        targets = [user_id] if user_id else ["viewer"]
        for uid in targets:
            expected = hmac.new(
                self._media_secret, f"{uid}:{exp}".encode("utf-8"), hashlib.sha256
            ).hexdigest()
            if hmac.compare_digest(sig, expected):
                return True
        return False

    def _prepare_archive_sync(self) -> dict[str, Any]:
        self.archive_root.mkdir(parents=True, exist_ok=True)
        status_now = read_json(self.archive_root / "status.json", self.archive_root)
        prev_cooldown = status_now.get("retry_not_before")
        if type(prev_cooldown) in (float, int) and math.isfinite(prev_cooldown):
            self.pacer.cooldown_until = float(prev_cooldown)
        if status_now.get("state") in COMPLETED_STATES:
            self.controller.last_finished = _epoch(status_now.get("finished_at"))
        return status_now

    async def async_prepare_archive(self) -> None:
        """Create the archive folder and restore pacing state (local disk only)."""
        self._initial_status = await self.hass.async_add_executor_job(
            self._prepare_archive_sync
        )

    def startup_metrics(self) -> dict[str, Any]:
        """Initialize the backup status without traversing the archive."""
        return {"status": self._initial_status or {}}

    async def async_start_worker(self) -> None:
        if self._initial_status is None:
            await self.async_prepare_archive()
        status_now = self._initial_status or {}
        if not self.has_credentials():
            _LOGGER.info("KR Kidsnote Kit started in offline archive viewer mode (no credentials configured).")
            return
        # A reload can start this worker while the previous one is still
        # finishing a request (stop_worker only waits 5 seconds). The new
        # thread waits for it first so two workers never write the same archive.
        workers: dict[str, Thread] = self.hass.data.setdefault(_WORKERS_KEY, {})
        worker_key = str(self.archive_root)
        previous = workers.get(worker_key)
        self._stop.clear()
        self._worker = Thread(
            target=self._worker_loop,
            args=(status_now, previous),
            name="kr_kidsnote_kit_backup",
            daemon=True,
        )
        workers[worker_key] = self._worker
        self._worker.start()

    def stop_worker(self) -> None:
        self._stop.set()
        self.controller.wake.set()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=5.0)

    def _notify_auth_issue(self, reason: str) -> None:
        def _create() -> None:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_AUTH_EXPIRED,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="auth_expired",
                translation_placeholders={"reason": reason},
            )
            self.entry.async_start_reauth(self.hass)

        self.hass.loop.call_soon_threadsafe(_create)

    def _clear_auth_issue(self) -> None:
        self.hass.loop.call_soon_threadsafe(
            ir.async_delete_issue, self.hass, DOMAIN, ISSUE_AUTH_EXPIRED
        )

    def _fire_backup_event(self, status: dict[str, Any]) -> None:
        payload = {
            "state": status.get("state"),
            "records": status.get("records", 0),
            "new_attachments": status.get("new_attachments", 0),
            "errors": status.get("errors", 0),
            "finished_at": status.get("finished_at"),
        }
        self.hass.loop.call_soon_threadsafe(
            self.hass.bus.async_fire, EVENT_BACKUP_COMPLETED, payload
        )

    def _list_children(self, client: KidsnoteClient, options: dict[str, Any]) -> list[dict[str, Any]]:
        if client.token:
            try:
                return list(client.items("/api/v1/me/children/", alternate="children"))
            except HttpError as exc:
                if exc.status not in (401, 403):
                    raise
                client.token = ""

        if not (normalize_username(options["username"]) and normalize_password(options["password"])):
            self._notify_auth_issue("session_expired")
            raise BackupError("Session cookie expired. Re-authenticate in Home Assistant.")
        try:
            client.token = login(options["username"], options["password"], pacer=client.pacer)
        except AuthError as exc:
            if exc.reason in ("2fa_enabled", "invalid_credentials", "blocked"):
                self._notify_auth_issue(exc.reason)
            raise BackupError(f"Kidsnote login failed ({exc.reason}).") from exc
        return list(client.items("/api/v1/me/children/", alternate="children"))

    def _run_once(self, client: KidsnoteClient, options: dict[str, Any]) -> str:
        started = _timestamp()
        archive = Archive(
            client,
            self.archive_root,
            self._stop,
            progress=self.controller.set_progress,
        )
        state = "failed"
        try:
            archive.check_stop()
            # Remove interrupted temp downloads only just before a real sync.
            for part in self.archive_root.rglob(".kidsnote-*.part"):
                archive.check_stop()
                if part.is_file():
                    part.unlink(missing_ok=True)
            children = self._list_children(client, options)
            self._clear_auth_issue()
            selected = options["child_ids"]
            available = {identifier(child.get("id")): child for child in children}
            if selected and selected - available.keys():
                raise BackupError("Some configured child IDs were not returned by the account.")
            children = [c for key, c in available.items() if not selected or key in selected]
            if not children:
                raise BackupError("Kidsnote returned no children for this account.")
            archive.run(children, options)
            state = "partial" if archive.errors else "success"
        except Stopping:
            state = "stopped"
        except RequestDeferred as exc:
            state = "deferred"
            _LOGGER.warning(
                "HTTP %d from Kidsnote. Pausing downloads for at least %.0f minutes.",
                exc.status,
                max(1.0, (client.pacer.cooldown_until - time.time()) / 60),
            )
        except (BackupError, OSError) as exc:
            archive.errors += 1
            if isinstance(exc, HttpError) and exc.status == 401:
                client.token = ""
                self._notify_auth_issue("session_expired")
            msg = str(exc) if isinstance(exc, BackupError) else type(exc).__name__
            _LOGGER.error("Kidsnote backup failed: %s", msg)
        except Exception:  # noqa: BLE001
            # An unexpected API shape or parser bug must not kill the worker
            # thread: record a failed run and try again at the next interval.
            archive.errors += 1
            _LOGGER.exception("Unexpected error during Kidsnote backup")
        try:
            status: dict[str, Any] = {
                "state": state,
                "started_at": started,
                "finished_at": _timestamp(),
                "records": archive.records,
                "unchanged_records": archive.unchanged,
                "new_attachments": archive.downloaded,
                "errors": archive.errors,
            }
            if state == "deferred":
                status["retry_not_before"] = client.pacer.cooldown_until
            if state == "success":
                (self.archive_root / "checkpoint.json").unlink(missing_ok=True)
            write_status(self.archive_root / "status.json", status)
            if options.get("notify_event") and state in COMPLETED_STATES and archive.records > 0:
                self._fire_backup_event(status)
        except OSError as exc:
            _LOGGER.error("Could not write backup status: %s", type(exc).__name__)
            state = "failed"
        self.hass.loop.call_soon_threadsafe(
            self.hass.async_create_task, self.async_request_refresh()
        )
        return state

    def _worker_loop(
        self, status_now: dict[str, Any], previous: Thread | None = None
    ) -> None:
        while previous is not None and previous.is_alive():
            if self._stop.is_set():
                return
            previous.join(timeout=1.0)
        try:
            opts = self._effective_options()
            resuming = (self.archive_root / "checkpoint.json").is_file()
            first_delay = first_run_delay(
                status_now,
                opts["interval_hours"],
                time.time(),
                resuming=resuming,
                has_login=self.has_credentials(),
            )
            next_run = time.time() + first_delay
            with KidsnoteClient(self.pacer) as client:
                client.token = normalize_cookie(opts["session_cookie"])
                while not self._stop.is_set():
                    target_time = max(next_run, self.pacer.cooldown_until)
                    self.controller.set_next_run(target_time)
                    self.pacer.wait_until(target_time, wake=self.controller.wake)
                    opts = self._effective_options()
                    if not client.token and opts["session_cookie"]:
                        client.token = normalize_cookie(opts["session_cookie"])
                    self.controller.set_running(True)
                    try:
                        state = self._run_once(client, opts)
                    except Stopping:
                        raise
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("Kidsnote backup run crashed; will retry later")
                        state = "failed"
                    finally:
                        self.controller.set_running(False)
                    if state == "deferred":
                        next_run = self.pacer.cooldown_until
                    else:
                        next_run = (
                            time.time()
                            + opts["interval_hours"] * 3600
                            + random.uniform(0, BACKUP_SPREAD_SECONDS)
                        )
        except Stopping:
            return

    async def _async_update_data(self) -> dict[str, Any]:
        """Refresh local archive summary metrics in executor (zero network I/O)."""
        return await self.hass.async_add_executor_job(self.service.summary_metrics)
