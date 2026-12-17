"""Authenticated Home Assistant HTTP views for the KR Kidsnote Kit archive viewer."""
from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .archive_service import (
    ID_RE,
    ServiceError,
    media_months,
    meta_path,
    note_view,
    read_json,
    read_settings,
    save_note,
    save_settings,
    stream_zip,
    update_checked_supplies,
    update_reviewed,
    MAX_NOTE_LIST,
)
from .const import API_PREFIX, DOMAIN
from .coordinator import KidsnoteCoordinator

# hass.data flag (outside hass.data[DOMAIN], whose keys are entry ids): views
# can only be registered once per Home Assistant run.
_VIEWS_KEY = f"{DOMAIN}_views_registered"
MAX_JSON_BODY = 16 * 1024


def _get_coordinator(hass: HomeAssistant) -> KidsnoteCoordinator | None:
    entries = hass.data.get(DOMAIN, {})
    for val in entries.values():
        if isinstance(val, dict) and "coordinator" in val:
            return val["coordinator"]
    return None


def _is_admin(request: web.Request) -> bool:
    user = request.get("hass_user")
    return bool(user and user.is_admin)


async def _read_json_body(request: web.Request) -> Any:
    raw = await request.read()
    if len(raw) > MAX_JSON_BODY:
        raise ServiceError(413)
    try:
        import json

        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ServiceError(400) from exc


def archive_share_location(root: Path, config_dir: Path) -> dict[str, str]:
    """Map the archive folder to the Samba share that exposes it.

    The Samba share app publishes the HA config folder as ``config`` and
    ``/media`` / ``/share`` under their own names, so the folder set in the
    integration options is reachable at ``<share>/<relative path>``.
    """
    for share, base in (("config", config_dir), ("media", Path("/media")), ("share", Path("/share"))):
        try:
            relative = root.relative_to(base.resolve())
        except ValueError:
            continue
        return {"share": share, "share_path": relative.as_posix()}
    return {"share": "", "share_path": ""}


def _json_resp(payload: Any, status: int = 200) -> web.Response:
    return web.json_response(
        payload,
        status=status,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


class KidsnoteMediaTokenView(HomeAssistantView):
    url = f"{API_PREFIX}/media-token"
    name = "api:kr_kidsnote_kit:media_token"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        token = coord.issue_media_token("viewer")
        return _json_resp({"token": token})


class KidsnoteSettingsView(HomeAssistantView):
    url = f"{API_PREFIX}/settings"
    name = "api:kr_kidsnote_kit:settings"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        data = await hass.async_add_executor_job(read_settings, coord.archive_root)
        # Lets the viewer hide the settings button from non-admin users,
        # since saving the shared viewer settings is admin-only.
        return _json_resp({**data, "is_admin": _is_admin(request)})

    async def post(self, request: web.Request) -> web.Response:
        if not _is_admin(request):
            return _json_resp({"error": "admin_required"}, 403)
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        try:
            payload = await _read_json_body(request)
            data = await hass.async_add_executor_job(save_settings, coord.archive_root, payload)
            return _json_resp(data)
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteViewerView(HomeAssistantView):
    """Panel-only read route; do not change legacy consumers or backup entities."""

    url = f"{API_PREFIX}/viewer"
    name = "api:kr_kidsnote_kit:viewer"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        from .viewer_archive import ViewerArchive

        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        q = request.query
        try:
            page = min(max(int(q.get("page", "1")), 1), 100000)
        except ValueError:
            page = 1
        state_key = f"{DOMAIN}_viewer_projection"
        state = hass.data.get(state_key)
        if state is None or state[0] is not coord:
            state = (coord, ViewerArchive(coord.archive_root, hass.config.path(".storage", f"{DOMAIN}_viewer")), {})
            hass.data[state_key] = state
        _, projection, jobs = state
        args = (
            q.get("kind", "reports"), q.get("child", ""), q.get("center", ""),
            q.get("month", ""), q.get("scope", "recent"), q.get("q", "")[:200],
            q.get("video") == "1", page, q.get("days", "90"), dt_util.now().date(),
            q.get("key", "")[:120],
        )
        job = jobs.get(args)
        if job is None:
            # At most one disk-heavy viewer operation. A rapid tab switch
            # does not queue another NAS walk for each abandoned request.
            if any(not future.done() for future in jobs.values()):
                return _json_resp({"pending": True}, 202)
            if len(jobs) >= 6:
                jobs.pop(next(iter(jobs)))
            job = asyncio.ensure_future(hass.async_add_executor_job(projection.query, *args))
            # Observe failures even if the tab was closed during the scan.
            job.add_done_callback(lambda future: None if future.cancelled() else future.exception())
            jobs[args] = job
        try:
            data = await asyncio.wait_for(asyncio.shield(job), timeout=1.2)
            jobs.pop(args, None)
            return _json_resp(data)
        except TimeoutError:
            return _json_resp({"pending": True}, 202)
        except ServiceError as exc:
            jobs.pop(args, None)
            return _json_resp({"error": str(exc)}, exc.status)
        except Exception:
            jobs.pop(args, None)
            raise


class KidsnoteCatalogView(HomeAssistantView):
    url = f"{API_PREFIX}/catalog"
    name = "api:kr_kidsnote_kit:catalog"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        q = request.query
        try:
            page = int(q.get("page", "1"))
        except ValueError:
            page = 1
        try:
            data = await hass.async_add_executor_job(
                lambda: coord.service.catalog(
                    kind=q.get("kind", "reports"),
                    owner=q.get("owner", ""),
                    q=q.get("q", ""),
                    month=q.get("month", ""),
                    only_video=q.get("video", "").lower() in ("1", "true"),
                    page=page,
                    scope=q.get("scope", "all"),
                    today=dt_util.now().date(),
                )
            )
            return _json_resp(data)
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteItemView(HomeAssistantView):
    url = f"{API_PREFIX}/item"
    name = "api:kr_kidsnote_kit:item"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        key = request.query.get("key", "")
        try:
            data = await hass.async_add_executor_job(coord.service.get_item, key)
            return _json_resp(data)
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteBoardView(HomeAssistantView):
    url = f"{API_PREFIX}/board"
    name = "api:kr_kidsnote_kit:board"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        data = await hass.async_add_executor_job(coord.service.get_board)
        return _json_resp(data)


class KidsnoteSuppliesCheckView(HomeAssistantView):
    url = f"{API_PREFIX}/supplies/check"
    name = "api:kr_kidsnote_kit:supplies_check"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        try:
            payload = await _read_json_body(request)
            if not isinstance(payload, dict):
                raise ServiceError(400)
            item_id = payload.get("id")
            checked = payload.get("checked")
            if not isinstance(item_id, str) or not (0 < len(item_id) <= 300) or type(checked) is not bool:
                raise ServiceError(400)
            items = await hass.async_add_executor_job(
                update_checked_supplies, coord.archive_root, item_id, checked
            )
            hass.async_create_task(coord.async_request_refresh())
            return _json_resp({"checked": items})
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteCalendarView(HomeAssistantView):
    url = f"{API_PREFIX}/calendar"
    name = "api:kr_kidsnote_kit:calendar"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        q = request.query
        try:
            data = await hass.async_add_executor_job(
                coord.service.get_calendar, q.get("month", ""), q.get("owner", "")
            )
            return _json_resp(data)
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteStatsView(HomeAssistantView):
    url = f"{API_PREFIX}/stats"
    name = "api:kr_kidsnote_kit:stats"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        q = request.query
        try:
            data = await hass.async_add_executor_job(
                coord.service.get_stats, q.get("owner", ""), q.get("days", "90")
            )
            return _json_resp(data)
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteStatsReviewView(HomeAssistantView):
    url = f"{API_PREFIX}/stats/review"
    name = "api:kr_kidsnote_kit:stats_review"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        try:
            payload = await _read_json_body(request)
            if not isinstance(payload, dict):
                raise ServiceError(400)
            key, reviewed = payload.get("key"), payload.get("reviewed")
            if (
                not isinstance(key, str)
                or not key.startswith("reports/")
                or meta_path(coord.archive_root, key) is None
                or type(reviewed) is not bool
            ):
                raise ServiceError(400)
            items = await hass.async_add_executor_job(
                update_reviewed, coord.archive_root, key, reviewed
            )
            return _json_resp({"reviewed": items})
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteHomeNotesView(HomeAssistantView):
    url = f"{API_PREFIX}/home-notes"
    name = "api:kr_kidsnote_kit:home_notes"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        try:
            payload = await _read_json_body(request)
            notes = await hass.async_add_executor_job(save_note, coord.archive_root, payload)
            return _json_resp(
                {
                    "notes": [
                        note_view(day, note)
                        for day, note in sorted(notes.items(), reverse=True)[:MAX_NOTE_LIST]
                    ]
                }
            )
        except ServiceError as exc:
            return _json_resp({"error": str(exc)}, exc.status)


class KidsnoteStorageView(HomeAssistantView):
    url = f"{API_PREFIX}/storage"
    name = "api:kr_kidsnote_kit:storage"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        def _storage() -> dict[str, Any]:
            data = coord.service.get_storage()
            data.update(
                archive_share_location(coord.service.root, Path(hass.config.config_dir).resolve())
            )
            return data

        data = await hass.async_add_executor_job(_storage)
        return _json_resp(data)


class KidsnoteMediaMonthsView(HomeAssistantView):
    url = f"{API_PREFIX}/media-months"
    name = "api:kr_kidsnote_kit:media_months"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        owner = request.query.get("owner", "")
        if not ID_RE.fullmatch(owner):
            return _json_resp({"error": "invalid_owner"}, 400)
        months = await hass.async_add_executor_job(media_months, coord.archive_root, owner)
        return _json_resp({"owner": owner, "months": months})


class KidsnoteBackupStatusView(HomeAssistantView):
    url = f"{API_PREFIX}/backup/status"
    name = "api:kr_kidsnote_kit:backup_status"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return _json_resp({"error": "not_loaded"}, 503)
        status = await hass.async_add_executor_job(
            read_json, coord.archive_root / "status.json", coord.archive_root
        )
        return _json_resp(
            {
                "status": status,
                **coord.controller.snapshot(),
                # Manual sync is admin-only; hide the button for other users.
                "can_trigger": coord.has_credentials() and _is_admin(request),
            }
        )


class KidsnoteBackupTriggerView(HomeAssistantView):
    url = f"{API_PREFIX}/backup/trigger"
    name = "api:kr_kidsnote_kit:backup_trigger"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        if not _is_admin(request):
            return _json_resp({"accepted": False, "message": "관리자 권한이 필요합니다."}, 403)
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord or not coord.has_credentials():
            return _json_resp({"accepted": False, "message": "지금 동기화를 사용할 수 없습니다."}, 503)
        code, payload = coord.controller.trigger()
        return _json_resp(payload, code)


def _check_media_auth(request: web.Request, coord: KidsnoteCoordinator) -> bool:
    """Allow either HA authenticated request OR valid short-lived HMAC query token."""
    if request.get("hass_user") is not None:
        return True
    mt = request.query.get("mt", "")
    return coord.verify_media_token(mt)


class KidsnoteMediaView(HomeAssistantView):
    url = f"{API_PREFIX}/media/{{kind}}/{{owner}}/{{entry}}/{{name}}"
    name = "api:kr_kidsnote_kit:media"
    requires_auth = False  # Enforced via HA user OR short-lived HMAC media token

    async def get(
        self, request: web.Request, kind: str, owner: str, entry: str, name: str
    ) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return web.Response(status=503)
        if not _check_media_auth(request, coord):
            return web.Response(status=401)
        try:
            attachment, mime, label = await hass.async_add_executor_job(
                coord.service.resolve_media, kind, owner, entry, name
            )
        except ServiceError as exc:
            return web.Response(status=exc.status)
        headers = {
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Type": mime,
        }
        if "download" in request.query or mime == "application/octet-stream":
            headers["Content-Disposition"] = (
                f'attachment; filename="{attachment.name}"; filename*=UTF-8\'\'{quote(label)}'
            )
        return web.FileResponse(path=attachment, headers=headers)


async def _stream_zip_response(
    request: web.Request, hass: HomeAssistant, files: list, zip_name: str, fallback_name: str
) -> web.StreamResponse:
    response = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "application/zip",
            "Content-Disposition": (
                f'attachment; filename="{fallback_name}"; filename*=UTF-8\'\'{quote(zip_name)}'
            ),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )
    await response.prepare(request)
    gen = stream_zip(files)

    def _next_chunk():
        try:
            return next(gen)
        except StopIteration:
            return None

    while True:
        chunk = await hass.async_add_executor_job(_next_chunk)
        if chunk is None:
            break
        await response.write(chunk)
        await asyncio.sleep(0)
    await response.write_eof()
    return response


class KidsnoteMediaZipView(HomeAssistantView):
    url = f"{API_PREFIX}/media-zip/{{kind}}/{{owner}}/{{entry}}"
    name = "api:kr_kidsnote_kit:media_zip"
    requires_auth = False

    async def get(
        self, request: web.Request, kind: str, owner: str, entry: str
    ) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return web.Response(status=503)
        if not _check_media_auth(request, coord):
            return web.Response(status=401)
        try:
            files, zip_name = await hass.async_add_executor_job(
                coord.service.resolve_item_zip, kind, owner, entry
            )
        except ServiceError as exc:
            return web.Response(status=exc.status)
        return await _stream_zip_response(request, hass, files, zip_name, f"kidsnote_{entry}.zip")


class KidsnoteMediaMonthZipView(HomeAssistantView):
    url = f"{API_PREFIX}/media-month/{{owner}}/{{month}}"
    name = "api:kr_kidsnote_kit:media_month_zip"
    requires_auth = False

    async def get(self, request: web.Request, owner: str, month: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        coord = _get_coordinator(hass)
        if not coord:
            return web.Response(status=503)
        if not _check_media_auth(request, coord):
            return web.Response(status=401)
        running = coord.controller.snapshot().get("running")
        status = await hass.async_add_executor_job(
            read_json, coord.archive_root / "status.json", coord.archive_root
        )
        if running or not status.get("last_success_at"):
            msg = (
                "지금 동기화 중이에요. 동기화가 끝나면 사진·영상을 받을 수 있어요."
                if running
                else "첫 백업이 끝나면 사진·영상을 받을 수 있어요."
            )
            return _json_resp({"message": msg}, 409)
        try:
            files, zip_name = await hass.async_add_executor_job(
                coord.service.resolve_month_zip, owner, month
            )
        except ServiceError as exc:
            return web.Response(status=exc.status)
        return await _stream_zip_response(request, hass, files, zip_name, f"kidsnote_{month}.zip")


def async_register_views(hass: HomeAssistant) -> None:
    if hass.data.get(_VIEWS_KEY):
        return
    for view_cls in (
        KidsnoteMediaTokenView,
        KidsnoteSettingsView,
        KidsnoteCatalogView,
        KidsnoteViewerView,
        KidsnoteItemView,
        KidsnoteBoardView,
        KidsnoteSuppliesCheckView,
        KidsnoteCalendarView,
        KidsnoteStatsView,
        KidsnoteStatsReviewView,
        KidsnoteHomeNotesView,
        KidsnoteStorageView,
        KidsnoteMediaMonthsView,
        KidsnoteBackupStatusView,
        KidsnoteBackupTriggerView,
        KidsnoteMediaView,
        KidsnoteMediaZipView,
        KidsnoteMediaMonthZipView,
    ):
        hass.http.register_view(view_cls())
    hass.data[_VIEWS_KEY] = True
