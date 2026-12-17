from datetime import date
import json

from test_kr_kidsnote_kit import _load_pkg_module

ViewerArchive = _load_pkg_module("viewer_archive").ViewerArchive
archive = _load_pkg_module("archive_service")
TODAY = date(2026, 12, 17)


def put(root, rel, value):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def query(projection, kind, **options):
    args = dict(child="", center="", month="", scope="recent", query="", video=False,
                page=1, period="90", today=TODAY, key="")
    args.update(options)
    return projection.query(kind, **args)


def populate(root):
    put(root, "status.json", {"state": "success", "finished_at": "2026-12-16T03:00:00+00:00"})
    put(root, "children/1/profile.json", {"name": "아이 A"})
    put(root, "children/2/profile.json", {"name": "아이 B"})
    put(root, "centers/10/profile.json", {"name": "기관 A"})
    put(root, "centers/20/profile.json", {"name": "기관 B"})
    for child, center in ((1, 10), (2, 20)):
        report = {"date_written": "2026-12-16", "title": "알림장", "content": "내일 물통을 준비해 주세요.",
                  "author": {"type": "teacher"}, "center": {"id": center}, "cls": {"id": 100 + child}}
        put(root, f"children/{child}/reports/{child}/meta.json", report)
        put(root, f"children/{child}/albums/{child}/meta.json", {"date_written": "2026-12-16",
            "title": "앨범", "_local_attachments": [{"file": "frame.jpg"}]})
        put(root, f"centers/{center}/notices/{child}/meta.json", {"date_written": "2026-12-14",
            "title": "기관 공지", "author": {"type": "teacher"}, "content": "여벌옷을 챙겨 주세요."})
    put(root, "centers/10/notices/3/meta.json", {"date_written": "2026-10-01",
        "title": "예전 공지", "author": {"type": "teacher"}, "content": "여벌옷을 챙겨 주세요."})
    put(root, "centers/10/notices/4/meta.json", {"date_written": "2026-12-10",
        "title": "다른 반 전용", "cls": {"id": 999}})
    put(root, "children/1/temperatures/2026-11/meta.json", {"date_written": "2026-11-01", "title": "체온"})
    put(root, "centers/10/menus/2026-12-10/meta.json", {"date_menu": "2026-12-10", "title": "식단"})


def test_all_tabs_labels_filters_history_and_legacy(tmp_path):
    root = tmp_path / "nas"
    populate(root)
    v = ViewerArchive(root, tmp_path / "ha")
    before = archive.ArchiveService(root).get_board()
    for kind in (*archive.GROUPS, "supplies", "calendar", "stats"):
        assert query(v, kind)["children"], kind
    result = query(v, "albums", center="10")
    assert result["total"] == 1
    assert result["items"][0]["center_name"] == "기관 A"
    assert result["items"][0]["child_names"] == ["아이 A"]
    assert query(v, "notices", child="1")["total"] == 1  # no wrong institution or unrelated class
    assert query(v, "notices", month="2026-10")["total"] == 1
    assert query(v, "temperatures")["total"] == 1
    assert query(v, "calendar", center="10")["records"]
    assert query(v, "stats", center="20")["owner"] == "2"
    assert query(v, "item", key="notices/10/1")["child_names"] == ["아이 A"]
    assert query(v, "supplies", month="2026-10")["requests"]
    assert before == archive.ArchiveService(root).get_board()
    assert not list(root.glob("*viewer*"))


def test_persisted_index_skip_nas_walk_and_revalidate_on_backup(tmp_path, monkeypatch):
    root = tmp_path / "nas"
    storage = tmp_path / "ha"
    populate(root)
    cold = ViewerArchive(root, storage)
    assert query(cold, "albums")["total"] == 2
    assert list(storage.glob("*/*.json"))
    old_records = archive.records
    def bad_walk(*_):
        raise AssertionError("NAS record tree was walked for an unchanged index")
    monkeypatch.setattr(archive, "records", bad_walk)
    warm = ViewerArchive(root, storage)
    assert query(warm, "albums") == query(cold, "albums")
    monkeypatch.setattr(archive, "records", old_records)
    put(root, "children/2/albums/4/meta.json", {"date_written": "2026-12-17", "title": "새 앨범"})
    put(root, "status.json", {"state": "success", "finished_at": "2026-12-17T10:00:00+00:00"})
    warm.last_status = (float("-inf"), {})
    assert query(warm, "albums")["total"] == 3
