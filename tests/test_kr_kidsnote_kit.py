"""Unit, security, Hassfest, and service tests for KR Kidsnote Kit."""
from __future__ import annotations

from datetime import date
import importlib.util
import json
from pathlib import Path
import py_compile
import sys
import types
import zipfile

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parent.parent
CC = ROOT / "custom_components" / "kr_kidsnote_kit"


def _load_pkg_module(mod_name: str):
    """Load pure-Python module from kr_kidsnote_kit without importing Home Assistant."""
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


def test_manifest_hassfest_order_and_requirements() -> None:
    manifest = json.loads((CC / "manifest.json").read_text(encoding="utf-8"))
    keys = list(manifest.keys())
    assert keys[0] == "domain"
    assert keys[1] == "name"
    assert keys[2:] == sorted(keys[2:]), "manifest keys after domain/name must be alphabetical"
    assert manifest["domain"] == "kr_kidsnote_kit"
    assert manifest["config_flow"] is True
    assert manifest["codeowners"] == ["@redchupa"]
    reqs = manifest.get("requirements", [])
    assert not any(r.lower().startswith("requests") for r in reqs), "Built-in requests must not be listed"
    assert any(r.startswith("pypdf") for r in reqs)
    assert any(r.startswith("olefile") for r in reqs)


def test_translations_10_languages_parity() -> None:
    def flat_keys(obj, prefix=""):
        out = set()
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                out |= flat_keys(v, p)
            else:
                out.add(p)
        return out

    strings = json.loads((CC / "strings.json").read_text(encoding="utf-8"))
    en = json.loads((CC / "translations" / "en.json").read_text(encoding="utf-8"))
    assert strings == en, "translations/en.json must exactly match strings.json"

    expected = {"de", "en", "es", "fr", "it", "ja", "ko", "nl", "pt", "zh-Hans"}
    actual = {p.stem for p in (CC / "translations").glob("*.json")}
    assert actual == expected

    base_keys = flat_keys(strings)
    for lang in expected:
        data = json.loads((CC / "translations" / f"{lang}.json").read_text(encoding="utf-8"))
        assert flat_keys(data) == base_keys, f"Key mismatch in {lang}.json"


def test_security_and_no_pii() -> None:
    cf = (CC / "config_flow.py").read_text(encoding="utf-8")
    assert "TextSelectorType.PASSWORD" in cf
    assert "async_step_reauth" in cf
    assert "async_step_reauth_confirm" in cf
    assert "def __init__(self, config_entry" not in cf

    diag = (CC / "diagnostics.py").read_text(encoding="utf-8")
    assert "async_redact_data" in diag
    assert "CONF_PASSWORD" in diag
    assert "CONF_SESSION_COOKIE" in diag

    # Zero private IPs or personal URLs anywhere in repo
    forbidden = ("192" + ".168.", "10.0." + "0.", "ha.red" + "chupa.com")
    for p in ROOT.rglob("*"):
        if p.resolve() == Path(__file__).resolve():
            continue
        if p.is_file() and p.suffix in {".py", ".json", ".md", ".js", ".html", ".css", ".yml"}:
            if ".git" in p.parts:
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for bad in forbidden:
                assert bad not in text, f"Forbidden string {bad!r} found in {p}"


def test_all_python_modules_compile() -> None:
    for py in CC.glob("*.py"):
        py_compile.compile(str(py), doraise=True)


def test_brand_assets_rgba() -> None:
    icon = Image.open(CC / "brand" / "icon.png")
    icon2x = Image.open(CC / "brand" / "icon@2x.png")
    logo = Image.open(CC / "brand" / "logo.png")
    assert icon.mode == "RGBA" and icon.size == (256, 256)
    assert icon2x.mode == "RGBA" and icon2x.size == (512, 512)
    assert logo.mode == "RGBA" and logo.size[1] == 256


def test_pacer_and_auth_normalization() -> None:
    pacing = _load_pkg_module("pacing")
    auth = _load_pkg_module("kidsnote_auth")

    pacer = pacing.RequestPacer()
    with pytest.raises(pacing.RequestDeferred) as exc_info:
        pacer.check_response(429, "120")
    assert exc_info.value.status == 429
    assert pacer.cooldown_until > 0

    assert auth.normalize_username("  TestUser ") == "testuser"
    assert auth.normalize_password("ab cd한글12") == "abcd12"
    assert auth.normalize_cookie("sessionid=abc123XYZ; Path=/") == "abc123XYZ"
    assert auth.normalize_cookie("invalid!cookie") == ""


def test_supplies_extraction() -> None:
    supplies = _load_pkg_module("supplies")
    posts = [
        supplies.Post(
            source="알림장",
            item_id=101,
            posted=date(2026, 11, 10),
            text="내일 소풍날입니다. 물통과 여벌옷 보내주세요.\n11월 15일(일) 가을 소풍\n응원과 격려 부탁드립니다.",
            title="소풍 안내",
            page_id="reports/1/101",
        )
    ]
    board = supplies.build_board(posts, today=date(2026, 11, 12))
    assert len(board.requests) == 1
    assert "물통" in board.requests[0].text
    assert len(board.events) == 1
    assert board.events[0].start == date(2026, 11, 15)


def test_archive_service_safe_path_and_roundtrip(tmp_path: Path) -> None:
    _load_pkg_module("doc_text")
    _load_pkg_module("supplies")
    _load_pkg_module("stats")
    _load_pkg_module("pacing")
    _load_pkg_module("kidsnote_auth")
    _load_pkg_module("client")
    _load_pkg_module("archive")
    svc_mod = _load_pkg_module("archive_service")

    # Create sample report & attachment
    rep_dir = tmp_path / "children" / "1001" / "reports" / "5001"
    rep_dir.mkdir(parents=True)
    img_path = rep_dir / "image_abc123.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xe0TESTJPG")
    meta = {
        "id": 5001,
        "title": "오늘의 놀이",
        "content": "블록 놀이를 했어요. 칫솔 보내주세요.",
        "date_written": "2026-11-28",
        "author": {"type": "teacher", "name": "선생님"},
        "_comments": [],
        "_local_attachments": [
            {"kind": "image", "file": "image_abc123.jpg", "original_name": "photo1.jpg"}
        ],
    }
    (rep_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    # Path traversal checks
    assert svc_mod.meta_path(tmp_path, "reports/../../etc/passwd") is None
    assert svc_mod.meta_path(tmp_path, "reports/1001/5001") == (rep_dir / "meta.json").resolve()
    assert svc_mod.safe_path(img_path.resolve(), tmp_path) is True

    svc = svc_mod.ArchiveService(tmp_path)
    cat = svc.catalog(kind="reports")
    assert cat["total"] == 1
    assert cat["items"][0]["key"] == "reports/1001/5001"

    item = svc.get_item("reports/1001/5001")
    assert item["title"] == "오늘의 놀이"
    assert len(item["attachments"]) == 1

    # Settings & checked supplies persistence
    saved = svc_mod.save_settings(tmp_path, {"title": "우리집 보관함", "theme": "ivory"})
    assert saved["title"] == "우리집 보관함" and saved["theme"] == "ivory"

    # Streaming ZIP check
    files, zip_name = svc.resolve_item_zip("reports", "1001", "5001")
    assert zip_name.endswith(".zip")
    buf = b"".join(svc_mod.stream_zip(files))
    import io

    with zipfile.ZipFile(io.BytesIO(buf), "r") as zf:
        assert zf.namelist() == ["photo1.jpg"]
        assert zf.read("photo1.jpg") == b"\xff\xd8\xff\xe0TESTJPG"


def test_class_notices_fetched_per_class(tmp_path: Path) -> None:
    """Issue #14: class-targeted notices need ``cls``; center-wide list stays too."""
    from collections import defaultdict

    archive_mod = _load_pkg_module("archive")
    calls: list[tuple[str, dict]] = []

    class FakeClient:
        last_count = None

        def items(self, path, *, alternate="", **params):
            calls.append((path, params))
            return iter(())

    children = [
        {"id": 1, "name": "a", "enrollment": [{"center": 10, "belong_to_class": 100}]},
        {"id": 2, "name": "b", "enrollment": [{"center": 10, "belong_to_class": 200}]},
    ]
    options = defaultdict(bool, include_notices=True)
    import threading

    archive_mod.Archive(FakeClient(), tmp_path, threading.Event()).run(children, options)

    notice_calls = [p for path, p in calls if path.endswith("/centers/10/notices/")]
    assert {} in notice_calls  # center-wide notices are still fetched
    assert sorted(p.get("cls") for p in notice_calls if "cls" in p) == ["100", "200"]


def test_viewer_never_sends_unauthenticated_api_requests() -> None:
    """Issue #15: no request without a token, and the panel refreshes expiring tokens."""
    viewer = (CC / "frontend" / "assets" / "viewer.js").read_text(encoding="utf-8")
    panel = (CC / "frontend" / "js" / "panel.js").read_text(encoding="utf-8")
    assert viewer.count("fetch(") == 1  # only inside _authFetch
    assert "AuthUnavailableError" in viewer
    assert "refreshAccessToken" in panel
    assert "visibilitychange" in panel
    assert "clearInterval" in panel


@pytest.mark.parametrize("kind", ["reports", "albums", "notices", "menus", "schedules",
                                  "medications", "return_homes", "temperatures"])
def test_catalog_rolling_month_across_month_boundary(tmp_path, kind):
    svc_mod = _load_pkg_module("archive_service")
    archive = svc_mod.ArchiveService(tmp_path)
    expected = []
    for n, day in enumerate(["2026-11-30", "2026-12-01", "2026-12-31", "2027-01-01",
                             "2027-01-02"], 1):
        if kind == "temperatures":
            # The monthly bundle is published with a synthetic first-of-month date.
            if day[-2:] != "01" and day != "2026-11-30":
                continue
            key = day[:7]
            measured_day = key + "-01"
        else:
            key = day if kind == "menus" else (day + "_1" if kind == "schedules" else str(n))
            measured_day = day
        path = tmp_path / svc_mod.GROUPS[kind] / "11" / kind / key / "meta.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"date_written": measured_day, "title": "기록"}))
        if "2026-12-01" <= day <= "2027-01-01":
            expected.append(measured_day)
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*.json")}
    result = archive.catalog(kind=kind, scope="recent", today=date(2027,1,1))
    assert result["date_range"] == {"from": "2026-12-01", "to": "2027-01-01"}
    assert [row["date"] for row in result["items"]] == expected[::-1]
    assert "2026-11" in result["months"]
    assert archive.catalog(kind=kind, month="2026-11", scope="recent",
                           today=date(2027,1,1))["total"] == 1
    assert archive.catalog(kind=kind, scope="all")["total"] == len(before)
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*.json")} == before


def test_catalog_cache_reuse_and_sync_invalidation(tmp_path, monkeypatch):
    svc_mod = _load_pkg_module("archive_service")
    archive = svc_mod.ArchiveService(tmp_path)
    original = svc_mod.records
    scans = []

    def count(root, kind):
        scans.append(kind)
        return original(root, kind)

    monkeypatch.setattr(svc_mod, "records", count)
    for day in [date(2024, 3, 31), date(2024, 4, 1)]:
        result = archive.catalog(kind="reports", scope="recent", today=day)
        assert result["date_range"]["to"] == day.isoformat()
        assert result["date_range"]["from"] == (
            "2024-02-29" if day.month == 3 else "2024-03-01"
        )
    archive.catalog(kind="reports", scope="all")
    assert scans == ["reports"]
    (tmp_path / "status.json").write_text(json.dumps({"finished_at": "next", "state": "success"}))
    archive.catalog(kind="reports", scope="recent")
    assert scans == ["reports", "reports"]


def test_recent_temperature_bundle_overlaps_cutoff(tmp_path):
    svc_mod = _load_pkg_module("archive_service")
    folder = tmp_path / "children" / "11" / "temperatures" / "2026-11"
    folder.mkdir(parents=True)
    (folder / "meta.json").write_text(json.dumps({"date_written": "2026-11-01"}))
    assert svc_mod.ArchiveService(tmp_path).catalog(
        kind="temperatures", scope="recent", today=date(2026,12,17)
    )["total"] == 1

def test_large_archive_catalog_not_blocking_home_assistant_startup():
    entry = (CC / "__init__.py").read_text()
    coordinator = (CC / "coordinator.py").read_text()
    assert "await coordinator.async_config_entry_first_refresh()" not in entry
    assert "coordinator.async_set_updated_data(coordinator.startup_metrics())" in entry
    assert "entry.async_create_background_task(hass, coordinator.async_refresh()" in entry
    prepare = coordinator.split("def _prepare_archive_sync", 1)[1].split("def async_start_worker", 1)[0]
    assert "rglob" not in prepare
    run = coordinator.split("def _run_once", 1)[1].split("def _worker_loop", 1)[0]
    assert '.rglob(".kidsnote-*.part")' in run
