"""Reauth precedence over options and backup worker resilience."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from threading import Event
import types
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
CC = ROOT / "custom_components" / "kr_kidsnote_kit"


def _load_pkg_module(mod_name: str):
    pkg = "kr_kidsnote_kit_testpkg"
    if pkg not in sys.modules:
        stub = types.ModuleType(pkg)
        stub.__path__ = [str(CC)]
        sys.modules[pkg] = stub
    full = f"{pkg}.{mod_name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, CC / f"{mod_name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio
async def test_reauth_drops_stale_credentials_from_options() -> None:
    pytest.importorskip("homeassistant")
    cf = _load_pkg_module("config_flow")
    const = _load_pkg_module("const")
    entry = MagicMock()
    entry.data = {const.CONF_USERNAME: "parent", const.CONF_PASSWORD: "old"}
    entry.options = {
        const.CONF_USERNAME: "parent",
        const.CONF_PASSWORD: "old",
        const.CONF_SESSION_COOKIE: "",
        const.CONF_INTERVAL_HOURS: 12,
    }
    flow = cf.KidsnoteKitConfigFlow()
    flow.hass = MagicMock()
    flow.hass.async_add_executor_job = AsyncMock(return_value=None)  # credentials valid
    flow._get_reauth_entry = lambda: entry
    flow.async_update_reload_and_abort = MagicMock(return_value={"type": "abort"})

    await flow.async_step_reauth_confirm(
        {const.CONF_USERNAME: "parent", const.CONF_PASSWORD: "new"}
    )

    new_options = flow.hass.config_entries.async_update_entry.call_args.kwargs["options"]
    assert new_options == {const.CONF_INTERVAL_HOURS: 12}
    data = flow.async_update_reload_and_abort.call_args.kwargs["data"]
    assert data[const.CONF_PASSWORD] == "new"
    # Coordinator merge order: options override data, so data must now win.
    assert {**data, **new_options}[const.CONF_PASSWORD] == "new"


def test_worker_loop_survives_unexpected_run_errors(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    coord_mod = _load_pkg_module("coordinator")
    pacing = _load_pkg_module("pacing")

    coord = coord_mod.KidsnoteCoordinator.__new__(coord_mod.KidsnoteCoordinator)
    coord._stop = Event()
    coord.pacer = pacing.RequestPacer(coord._stop)
    coord.controller = coord_mod.BackupController(coord.pacer)
    coord.archive_root = tmp_path
    coord._effective_options = lambda: {"interval_hours": 6, "session_cookie": ""}
    coord.has_credentials = lambda: True

    calls = []

    def _run_once(client, opts):
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("unexpected api shape")
        coord._stop.set()
        return "success"

    coord._run_once = _run_once
    # Skip waiting between runs.
    coord.pacer.wait_until = lambda deadline, wake=None: (_ for _ in ()).throw(
        pacing.Stopping()
    ) if coord._stop.is_set() else None

    coord._worker_loop({"last_success_at": None})

    assert len(calls) == 2  # the crash in run 1 did not end the loop
    assert coord.controller.running is False


def test_new_worker_waits_for_previous_thread(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    coord_mod = _load_pkg_module("coordinator")
    pacing = _load_pkg_module("pacing")
    from threading import Thread

    coord = coord_mod.KidsnoteCoordinator.__new__(coord_mod.KidsnoteCoordinator)
    coord._stop = Event()
    coord.pacer = pacing.RequestPacer(coord._stop)
    coord.controller = coord_mod.BackupController(coord.pacer)
    coord.archive_root = tmp_path
    coord._effective_options = lambda: {"interval_hours": 6, "session_cookie": ""}
    coord.has_credentials = lambda: True

    old_done = Event()
    order: list[str] = []

    def _old_worker() -> None:
        old_done.wait(2.0)
        order.append("old finished")

    previous = Thread(target=_old_worker, daemon=True)
    previous.start()

    def _run_once(client, opts):
        order.append("new run")
        coord._stop.set()
        return "success"

    coord._run_once = _run_once
    coord.pacer.wait_until = lambda deadline, wake=None: (_ for _ in ()).throw(
        pacing.Stopping()
    ) if coord._stop.is_set() else None

    new = Thread(target=coord._worker_loop, args=({}, previous), daemon=True)
    new.start()
    new.join(0.3)
    assert order == []  # still waiting for the old worker
    old_done.set()
    new.join(3.0)
    assert order == ["old finished", "new run"]


def test_waiting_worker_exits_when_stopped(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    coord_mod = _load_pkg_module("coordinator")
    from threading import Thread

    coord = coord_mod.KidsnoteCoordinator.__new__(coord_mod.KidsnoteCoordinator)
    coord._stop = Event()
    hold = Event()
    previous = Thread(target=lambda: hold.wait(5.0), daemon=True)
    previous.start()
    coord._stop.set()
    coord._worker_loop({}, previous)  # returns without touching the archive
    hold.set()


@pytest.mark.asyncio
async def test_sync_button_raises_when_deferred() -> None:
    pytest.importorskip("homeassistant")
    from homeassistant.exceptions import HomeAssistantError

    button = _load_pkg_module("button")
    coord = MagicMock()
    coord.has_credentials.return_value = True
    coord.controller.trigger.return_value = (429, {"message": "cooldown"})
    coord.async_request_refresh = AsyncMock()
    entry = MagicMock()
    entry.entry_id = "e1"
    btn = button.KidsnoteSyncNowButton(coord, entry)
    with pytest.raises(HomeAssistantError) as err:
        await btn.async_press()
    assert err.value.translation_key == "sync_deferred"
    coord.async_request_refresh.assert_not_awaited()

    coord.has_credentials.return_value = False
    with pytest.raises(HomeAssistantError) as err:
        await btn.async_press()
    assert err.value.translation_key == "no_credentials"


def _options_flow(current: dict):
    cf = _load_pkg_module("config_flow")
    flow = cf.KidsnoteKitOptionsFlow.__new__(cf.KidsnoteKitOptionsFlow)
    entry = MagicMock()
    entry.data = current
    entry.options = {}
    type(flow).config_entry = property(lambda self: entry)
    flow.hass = MagicMock()
    calls = []

    async def executor(func, *args):
        calls.append(func.__name__)
        if func.__name__ == "_validate_credentials_sync":
            return "invalid_auth"
        return func(*args) if func.__name__ != "resolve_archive_dir" else None

    flow.hass.async_add_executor_job = executor
    flow.async_create_entry = MagicMock(return_value={"type": "create_entry"})
    flow.async_show_form = MagicMock(side_effect=lambda **kw: {"type": "form", **kw})
    return flow, calls


@pytest.mark.asyncio
async def test_options_only_check_login_when_it_changes() -> None:
    pytest.importorskip("homeassistant")
    const = _load_pkg_module("const")
    current = {const.CONF_USERNAME: "parent", const.CONF_PASSWORD: "pw"}

    flow, calls = _options_flow(current)
    res = await flow.async_step_init({const.CONF_USERNAME: "parent", const.CONF_INTERVAL_HOURS: 12})
    assert res["type"] == "create_entry"
    assert "_validate_credentials_sync" not in calls

    flow, calls = _options_flow(current)
    res = await flow.async_step_init({const.CONF_USERNAME: "parent", const.CONF_PASSWORD: "wrong"})
    assert res["type"] == "form"
    assert res["errors"]["base"] == "invalid_auth"


def test_kidsnote_panel_ships_static_files() -> None:
    assert (CC / "frontend" / "js" / "panel.js").is_file()
    src = (CC / "panel.py").read_text(encoding="utf-8")
    assert "open(" not in src and "_REGISTERED_HASS_IDS" not in src
    assert "_REGISTERED_HASS_IDS" not in (CC / "views.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_setup_fails_clearly_for_disallowed_archive_dir(tmp_path: Path) -> None:
    pytest.importorskip("homeassistant")
    from homeassistant.exceptions import ConfigEntryError

    init = _load_pkg_module("__init__")
    const = _load_pkg_module("const")
    hass = MagicMock()
    hass.config.path = lambda *p: str(tmp_path.joinpath(*p))
    hass.config.config_dir = str(tmp_path)

    async def executor(func, *args):
        return func(*args)

    hass.async_add_executor_job = executor
    entry = MagicMock()
    entry.data = {}
    entry.options = {const.CONF_ARCHIVE_DIR: "/etc"}
    with pytest.raises(ConfigEntryError) as err:
        await init.async_setup_entry(hass, entry)
    assert err.value.translation_key == "invalid_archive_dir"


def _user_flow(validate_result=None):
    cf = _load_pkg_module("config_flow")
    flow = cf.KidsnoteKitConfigFlow()
    flow.hass = MagicMock()
    calls = []

    async def executor(func, *args):
        calls.append((func.__name__, args))
        if func.__name__ == "_validate_credentials_sync":
            return validate_result
        if func.__name__ == "resolve_archive_dir":
            return Path("/nonexistent-kidsnote-archive")
        return func(*args)

    flow.hass.async_add_executor_job = executor
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    flow.async_create_entry = MagicMock(side_effect=lambda **kw: {"type": "create_entry", **kw})
    flow.async_show_form = MagicMock(side_effect=lambda **kw: {"type": "form", **kw})
    return flow, calls


@pytest.mark.asyncio
async def test_first_setup_shows_only_id_and_password() -> None:
    pytest.importorskip("homeassistant")
    from homeassistant.data_entry_flow import section

    const = _load_pkg_module("const")
    flow, _ = _user_flow()
    res = await flow.async_step_user(None)
    top = {str(k): v for k, v in res["data_schema"].schema.items()}
    assert set(top) == {const.CONF_USERNAME, const.CONF_PASSWORD, "advanced"}
    adv = top["advanced"]
    assert isinstance(adv, section) and adv.options["collapsed"] is True
    assert {str(k) for k in adv.schema.schema} == {
        const.CONF_SESSION_COOKIE, const.CONF_ARCHIVE_DIR,
    }


@pytest.mark.asyncio
async def test_first_setup_with_id_and_password_uses_defaults() -> None:
    pytest.importorskip("homeassistant")
    const = _load_pkg_module("const")
    flow, calls = _user_flow(validate_result=None)
    res = await flow.async_step_user(
        {const.CONF_USERNAME: " parent ", const.CONF_PASSWORD: "pw", "advanced": {}}
    )
    assert res["type"] == "create_entry"
    data = res["data"]
    assert data[const.CONF_USERNAME] == "parent"
    assert data[const.CONF_INTERVAL_HOURS] == const.DEFAULT_INTERVAL_HOURS
    assert data[const.CONF_CHILD_IDS] == ""
    assert data[const.CONF_INCLUDE_ALBUMS] is True and data[const.CONF_NOTIFY_EVENT] is True
    assert ("_validate_credentials_sync", ("parent", "pw", "")) in calls


@pytest.mark.asyncio
async def test_first_setup_reads_cookie_from_advanced_section() -> None:
    pytest.importorskip("homeassistant")
    const = _load_pkg_module("const")
    cookie = "a" * 32
    flow, calls = _user_flow(validate_result=None)
    res = await flow.async_step_user(
        {"advanced": {const.CONF_SESSION_COOKIE: f"sessionid={cookie}; path=/"}}
    )
    assert res["type"] == "create_entry"
    assert res["data"][const.CONF_SESSION_COOKIE] == cookie


@pytest.mark.asyncio
async def test_first_setup_explains_missing_or_bad_input() -> None:
    pytest.importorskip("homeassistant")
    const = _load_pkg_module("const")

    flow, calls = _user_flow()
    res = await flow.async_step_user({const.CONF_USERNAME: "parent", "advanced": {}})
    assert res["errors"] == {"base": "missing_password"}
    assert not any(name == "_validate_credentials_sync" for name, _ in calls)

    flow, calls = _user_flow()
    res = await flow.async_step_user({"advanced": {const.CONF_SESSION_COOKIE: "not a cookie!"}})
    assert res["errors"] == {"base": "invalid_session_cookie"}
    assert not any(name == "_validate_credentials_sync" for name, _ in calls)

    flow, _ = _user_flow()
    res = await flow.async_step_user({"advanced": {}})
    assert res["errors"] == {"base": "missing_credentials"}
