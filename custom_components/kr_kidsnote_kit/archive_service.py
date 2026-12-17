"""Pure-Python archive query, state management, and ZIP streaming service."""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import zipfile
from calendar import monthrange
from dataclasses import asdict
from datetime import date, timedelta
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from typing import Any

from . import doc_text, stats, supplies
from .archive import write_json

GROUPS = {
    "reports": "children",
    "albums": "children",
    "notices": "centers",
    "menus": "centers",
    "schedules": "centers",
    "medications": "children",
    "return_homes": "children",
    "temperatures": "children",
}
ID_RE = re.compile(r"[0-9]{1,30}")
MONTH_RE = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
MENU_ID_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:_[0-9]{1,30})?")
SCHEDULE_ID_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_(?:[0-9]{1,30}|e[a-f0-9]{12})")
FILENAME_RE = re.compile(r"[a-zA-Z0-9_-]+\.[a-zA-Z0-9]{1,10}")
DAY_RE = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")

DEFAULT_TITLE = "키즈노트 보관함"
THEMES = ("auto", "white", "black", "blue", "ivory", "cute", "futuristic")
TABS = (
    "reports",
    "albums",
    "notices",
    "menus",
    "supplies",
    "calendar",
    "schedules",
    "medications",
    "return_homes",
    "temperatures",
    "stats",
)
MAX_CHECKED_SUPPLIES = 500
STAT_PERIODS = {"30": 30, "90": 90, "180": 180, "365": 365, "all": None}
MAX_REVIEWED = 2000
MAX_NOTES = 3000
MAX_MEMO = 1000
MAX_NOTE_LIST = 200
HOME_FLAGS = {
    "bruise": "멍·상처",
    "mood": "기분 변화",
    "sleep": "잠 변화",
    "meal": "식사 변화",
    "fear": "무서워함·놀람",
    "avoid": "등원 거부",
    "sick": "아픔",
}

STATE_LOCK = Lock()
STATS_LOCK = Lock()
STORAGE_LOCK = Lock()
STORAGE_TTL = 600
CATALOG_TTL = 3600
MEDIA_KINDS = (("albums", "앨범"), ("reports", "알림장"))
ZIP_CHUNK = 1024 * 1024

IMAGE_MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
}
VIDEO_MIMES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".m4v": "video/mp4",
}
LIFE_LABELS = {
    "meal_status": "식사",
    "sleep_hour": "수면",
    "bowel_status": "배변",
    "temperature_status": "체온 상태",
    "temperature": "체온",
    "mood_status": "기분",
    "health_status": "건강",
    "outdoor_activity_status": "야외활동",
    "bath_status": "목욕",
    "nail_status": "손톱",
    "activity_rate": "활동",
    "food": "식사 기록",
    "sleep": "수면 기록",
    "bowel": "배변 기록",
    "nursing": "수유 기록",
}
MENU_LABELS = {
    "morning": "아침",
    "morning_snack": "오전 간식",
    "lunch": "점심",
    "afternoon_snack": "오후 간식",
    "dinner": "저녁",
}
STATUS_LABELS = {
    "good": "좋음",
    "average": "보통",
    "bad": "나쁨",
    "normal": "정상",
    "high": "고열",
    "low": "낮음",
    "slight": "미열",
    "active": "활발",
    "calm": "차분",
    "fixed": "정량",
    "more": "많이",
    "less": "적게",
    "none": "안 했어요",
    "no_sleep": "잠을 안 잤어요",
    "below_1": "1시간 미만",
    "under_30m": "30분 이내",
    "30m_to_1": "30분~1시간",
    "1_to_1.5": "1시간~1시간 30분",
    "1.5_to_2": "1시간 30분~2시간",
    "over_2": "2시간 이상",
    "sleep_well": "잠을 푹 잤어요",
    "sleep_hardly": "잠을 설쳤어요",
    "sleep_late": "늦잠 잤어요",
    "slp_good": "단잠",
    "slp_normal": "보통",
    "slp_bad": "부족",
    "ml_free": "자율배식",
    "ml_one": "1회",
    "ml_two": "2회",
    "bw_no": "안 했어요",
    "bw_one": "1회",
    "bw_two": "2회",
    "soft": "묽음",
    "watery": "묽음",
    "hard": "딱딱함",
    "diarrhea": "설사",
    "sick": "아픔",
    "fine": "양호",
    "bath": "목욕",
    "shower": "샤워",
    "cut": "자름",
    "ok": "양호",
    "trimmed": "정리됨",
    "needs_trim": "정리 필요",
}
DETAIL_KEYS = {
    "time_meal": "시간",
    "name": "내용",
    "time_start": "시작",
    "time_end": "종료",
    "time_bowel": "시간",
    "status": "상태",
    "time_nursing": "시간",
    "volume": "양",
    "body_temp_am": "오전",
    "body_temp_pm": "오후",
    "am": "오전",
    "pm": "오후",
}


class ServiceError(ValueError):
    """Error carrying an HTTP status code for API handlers."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or f"HTTP {status}")
        self.status = status


class PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "li"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    if not re.search(r"</?(?:p|div|br|li|ul|ol|span|strong|a|img|table)\b", value, re.I):
        return value.strip()
    parser = PlainText()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts).strip()


def body(item: dict[str, Any]) -> str:
    return plain(item.get("content") or item.get("body") or item.get("report"))


def display(value: Any, key: str = "") -> str:
    if isinstance(value, bool):
        return "했어요" if value else "안 했어요"
    if isinstance(value, list):
        return "\n".join(rendered for entry in value if (rendered := display(entry, key)))
    if isinstance(value, dict):
        return " · ".join(
            f"{DETAIL_KEYS.get(field, field)} {display(entry, key)}"
            for field, entry in value.items()
            if field != "id" and entry not in ("", None, [], {})
        )
    if value is None:
        return ""
    if key == "temperature":
        return f"{value} °C"
    if key == "activity_rate":
        return {"10": "적극적", "20": "보통", "30": "소극적"}.get(str(value), str(value))
    return STATUS_LABELS.get(str(value), str(value))


def author(item: dict[str, Any]) -> dict[str, Any]:
    value = item.get("author")
    return value if isinstance(value, dict) else {}


def comments(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in (item.get("_comments") or []) if isinstance(c, dict)]


def date_of(item: dict[str, Any]) -> date | None:
    return supplies.to_date(
        item.get("date_written")
        or item.get("date_menu")
        or item.get("date_event")
        or item.get("date_medicated")
        or item.get("datetime_requested")
        or item.get("created")
    )


def safe_path(path: Path, root: Path | None = None) -> bool:
    """Verify path is a regular non-symlink file (and stays inside root if given)."""
    try:
        resolved = path.resolve()
        if resolved != path or not path.is_file() or path.is_symlink():
            return False
        if root is not None:
            resolved.relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def read_json(path: Path, root: Path | None = None) -> dict[str, Any]:
    try:
        if safe_path(path, root):
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                return value
    except (OSError, ValueError):
        pass
    return {}


def meta_path(root: Path, key: str) -> Path | None:
    parts = key.split("/")
    if len(parts) != 3:
        return None
    kind, owner, item = parts
    if kind not in GROUPS or not ID_RE.fullmatch(owner):
        return None
    pattern = (
        MENU_ID_RE
        if kind == "menus"
        else SCHEDULE_ID_RE
        if kind == "schedules"
        else MONTH_RE
        if kind == "temperatures"
        else ID_RE
    )
    if not pattern.fullmatch(item):
        return None
    return root.resolve() / GROUPS[kind] / owner / kind / item / "meta.json"


def attachments(item: dict[str, Any], folder: Path, root: Path | None = None):
    for asset in item.get("_local_attachments") or []:
        filename = asset.get("file", "") if isinstance(asset, dict) else ""
        if not isinstance(filename, str) or not FILENAME_RE.fullmatch(filename):
            continue
        path = folder / filename
        if safe_path(path, root):
            yield path, plain(asset.get("original_name")) or filename


def asset_summary(path: Path, name: str) -> dict[str, str]:
    suffix = path.suffix.lower()
    kind = "image" if suffix in IMAGE_MIMES else "video" if suffix in VIDEO_MIMES else "file"
    return {"file": path.name, "name": name, "type": kind}


@lru_cache(maxsize=512)
def document_text(path: Path, mtime: int, size: int) -> str:
    if size > doc_text.MAX_INPUT_BYTES:
        return ""
    try:
        with path.open("rb") as handle:
            return doc_text.extract_text(handle.read(doc_text.MAX_INPUT_BYTES + 1), path.name)
    except OSError:
        return ""


def document(path: Path) -> str:
    if doc_text.can_extract(path.name):
        try:
            st = path.stat()
            return document_text(path, st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    return ""


def previous_month_day(day: date) -> date:
    """Subtract one calendar month, clamping for shorter months."""
    year, month = (day.year, day.month - 1) if day.month > 1 else (day.year - 1, 12)
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def records(root: Path, kind: str):
    root_resolved = root.resolve()
    base = root_resolved / GROUPS[kind]
    if not base.is_dir():
        return
    for path in base.glob(f"*/{kind}/*/meta.json"):
        key = f"{kind}/{path.parents[2].name}/{path.parent.name}"
        if meta_path(root_resolved, key) == path:
            yield key, path


@lru_cache(maxsize=4096)
def summary(path: Path, mtime: int, size: int) -> dict[str, Any] | None:
    item = read_json(path)
    if not item:
        return None
    return record_summary(item, path)


def record_summary(item: dict[str, Any], path: Path, *, check_media: bool = True) -> dict[str, Any]:
    def files(entry):
        if check_media:
            yield from attachments(entry, path.parent)
            return
        # The viewer may read thousands of catalog entries. Validate actual
        # paths when serving media, not during a catalog scan.
        for asset in entry.get("_local_attachments") or []:
            name = asset.get("file") if isinstance(asset, dict) else None
            if isinstance(name, str) and FILENAME_RE.fullmatch(name):
                yield path.parent / name, ""

    text = body(item)
    title = plain(item.get("title"))
    day = date_of(item)
    cover = next(
        (p.name for p, _ in files(item) if p.suffix.lower() in IMAGE_MIMES),
        "",
    )
    has_video = any(
        p.suffix.lower() in VIDEO_MIMES
        for entry in (item, *comments(item))
        for p, _ in files(entry)
    )
    doc_files = tuple(
        p
        for entry in (item, *comments(item))
        for p, _ in files(entry)
        if doc_text.can_extract(p.name)
    )
    menu = "\n".join(plain(item.get(key)) for key in MENU_LABELS)
    extra_parts = []
    if item.get("symptom"):
        extra_parts.append(plain(item.get("symptom")))
    if item.get("method") or item.get("guardian_name"):
        extra_parts.append(
            " · ".join(
                p for p in (plain(item.get("method")), plain(item.get("guardian_name"))) if p
            )
        )
    if item.get("address_summary"):
        extra_parts.append(plain(item.get("address_summary")))
    extra = " ".join(extra_parts)
    fallback_title = (text.splitlines() or [""])[0][:66] or extra[:66]
    return {
        "title": title or fallback_title,
        "date": day.isoformat() if day else "",
        "excerpt": " ".join((text or menu or extra).split())[:130],
        "cover": cover,
        "has_video": has_video,
        "doc_files": doc_files,
        "search": "\n".join(
            [title, text, menu, extra] + [body(comment) for comment in comments(item)]
        ).casefold(),
    }


def make_board(root: Path, archived=None, *, today=None, request_from=None) -> dict[str, Any]:
    today = today or supplies.today_kst()
    oldest = today - timedelta(days=supplies.EVENT_LOOKBACK_DAYS)
    if request_from is not None:
        oldest = min(oldest, request_from)
    posts = []
    for kind, label in (("reports", "알림장"), ("notices", "공지")):
        inputs = ((key, path, read_json(path, root)) for key, path in records(root, kind)) if archived is None else archived(kind)
        for key, path, item in inputs:
            day = date_of(item)
            if day is None or day < oldest or day > today:
                continue
            item_id = int(path.parent.name)
            title = plain(item.get("title"))
            for entry, entry_label, entry_date in [
                (item, label, day),
                *((comment, "선생님 댓글", date_of(comment) or day) for comment in comments(item)),
            ]:
                if str(author(entry).get("type", "")).lower() not in supplies.TEACHER_TYPES:
                    continue
                text = body(entry)
                if entry is item and kind == "notices" and title:
                    text = f"{title}\n{text}"
                posts.append(supplies.Post(entry_label, item_id, entry_date, text, title, key))
                for attachment, name in attachments(entry, path.parent, root):
                    if extracted := document(attachment):
                        posts.append(
                            supplies.Post(f"첨부 · {name}", item_id, entry_date, extracted, title, key)
                        )
    return asdict(supplies.build_board(posts, today=today, request_from=request_from))


def serialize_asset(path: Path, name: str) -> dict[str, str]:
    return {**asset_summary(path, name), "text": document(path)}


def serialize_board(root: Path, archived=None, **options) -> dict[str, Any]:
    data = make_board(root, archived, **options)
    data["today"] = data["today"].isoformat()
    for entry in data["events"] + data["requests"]:
        for key in ("start", "end", "posted"):
            if key in entry:
                entry[key] = entry[key].isoformat()
    return data


def read_settings(root: Path) -> dict[str, str]:
    raw = read_json(root.resolve() / "ui_settings.json", root)
    title = raw.get("title")
    title = " ".join(title.split())[:40] if isinstance(title, str) and title.strip() else DEFAULT_TITLE
    theme = raw.get("theme") if raw.get("theme") in THEMES else "auto"
    default_tab = raw.get("default_tab") if raw.get("default_tab") in TABS else "reports"
    return {"title": title, "theme": theme, "default_tab": default_tab}


def save_settings(root: Path, payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise ServiceError(400)
    with STATE_LOCK:
        current = read_settings(root)
        if "title" in payload:
            title = payload["title"]
            if not isinstance(title, str):
                raise ServiceError(400)
            cleaned = " ".join(title.split())[:40]
            current["title"] = cleaned or DEFAULT_TITLE
        if "theme" in payload:
            if payload["theme"] not in THEMES:
                raise ServiceError(400)
            current["theme"] = payload["theme"]
        if "default_tab" in payload:
            if payload["default_tab"] not in TABS:
                raise ServiceError(400)
            current["default_tab"] = payload["default_tab"]
        write_json(root.resolve() / "ui_settings.json", current)
    return current


def read_checked_supplies(root: Path) -> list[str]:
    raw = read_json(root.resolve() / "checked_supplies.json", root)
    items = raw.get("checked")
    if not isinstance(items, list):
        return []
    return [entry for entry in items if isinstance(entry, str) and 0 < len(entry) <= 300]


def update_checked_supplies(root: Path, item_id: str, checked: bool) -> list[str]:
    with STATE_LOCK:
        items = read_checked_supplies(root)
        if checked:
            if item_id in items:
                items.remove(item_id)
            items.append(item_id)
            items = items[-MAX_CHECKED_SUPPLIES:]
        else:
            items = [entry for entry in items if entry != item_id]
        write_json(root.resolve() / "checked_supplies.json", {"checked": items})
    return items


def read_reviewed(root: Path) -> list[str]:
    items = read_json(root.resolve() / "reviewed_reports.json", root).get("reviewed")
    if not isinstance(items, list):
        return []
    return [entry for entry in items if isinstance(entry, str) and 0 < len(entry) <= 100]


def update_reviewed(root: Path, key: str, reviewed: bool) -> list[str]:
    with STATE_LOCK:
        items = [entry for entry in read_reviewed(root) if entry != key]
        if reviewed:
            items = (items + [key])[-MAX_REVIEWED:]
        write_json(root.resolve() / "reviewed_reports.json", {"reviewed": items})
    return items


def read_notes(root: Path) -> dict[str, dict[str, dict[str, Any]]]:
    raw = read_json(root.resolve() / "home_notes.json", root).get("notes")
    notes: dict[str, dict[str, dict[str, Any]]] = {}
    if not isinstance(raw, dict):
        return notes
    for owner, days in raw.items():
        if not (isinstance(owner, str) and ID_RE.fullmatch(owner) and isinstance(days, dict)):
            continue
        for day, note in days.items():
            if not (isinstance(day, str) and DAY_RE.fullmatch(day) and isinstance(note, dict)):
                continue
            flags = [flag for flag in note.get("flags") or [] if flag in HOME_FLAGS]
            memo = note.get("memo") if isinstance(note.get("memo"), str) else ""
            if flags or memo:
                notes.setdefault(owner, {})[day] = {"flags": flags, "memo": memo[:MAX_MEMO]}
    return notes


def note_view(day: str, note: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": day,
        "flags": note["flags"],
        "labels": [HOME_FLAGS[flag] for flag in note["flags"]],
        "memo": note["memo"],
    }


def save_note(root: Path, payload: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ServiceError(400)
    owner, day = payload.get("owner"), payload.get("date")
    flags, memo = payload.get("flags", []), payload.get("memo", "")
    if (
        not isinstance(owner, str)
        or not ID_RE.fullmatch(owner)
        or not isinstance(day, str)
        or not DAY_RE.fullmatch(day)
        or not isinstance(flags, list)
        or not isinstance(memo, str)
        or any(flag not in HOME_FLAGS for flag in flags)
        or len(memo) > MAX_MEMO
    ):
        raise ServiceError(400)
    try:
        if date.fromisoformat(day) > supplies.today_kst():
            raise ServiceError(400)
    except ValueError as exc:
        raise ServiceError(400) from exc
    memo = memo.strip()
    with STATE_LOCK:
        notes = read_notes(root)
        days = notes.setdefault(owner, {})
        if flags or memo:
            days[day] = {
                "flags": sorted(set(flags), key=list(HOME_FLAGS).index),
                "memo": memo,
            }
        else:
            days.pop(day, None)
        if sum(len(entries) for entries in notes.values()) > MAX_NOTES:
            raise ServiceError(413)
        write_json(root.resolve() / "home_notes.json", {"notes": notes})
    return notes.get(owner, {})


def photo_days(root: Path, owner: str) -> set[date]:
    days: set[date] = set()
    for kind in ("albums", "reports"):
        for key, path in records(root, kind):
            if key.split("/")[1] != owner:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            record = summary(path, st.st_mtime_ns, st.st_size)
            if record and record["cover"] and record["date"]:
                days.add(date.fromisoformat(record["date"]))
    return days


def safe_zip_name(label: str, fallback: str, used: set[str]) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(label or fallback).name).strip(" .") or fallback
    stem, suffix = Path(cleaned).stem or "file", Path(cleaned).suffix
    candidate = cleaned
    index = 2
    while candidate.casefold() in used:
        candidate = f"{stem}_{index}{suffix}"
        index += 1
    used.add(candidate.casefold())
    return candidate


def scan_storage(root: Path) -> dict[str, Any]:
    counts = {"photos": 0, "videos": 0, "files": 0}
    total = 0
    if root.is_dir():
        for folder, _, names in os.walk(root):
            for name in names:
                suffix = Path(name).suffix.lower()
                try:
                    total += (Path(folder) / name).stat().st_size
                except OSError:
                    continue
                counts[
                    "photos"
                    if suffix in IMAGE_MIMES
                    else "videos"
                    if suffix in VIDEO_MIMES
                    else "files"
                ] += 1
    try:
        free = shutil.disk_usage(root if root.exists() else root.parent).free
    except OSError:
        free = None
    return {**counts, "bytes": total, "free": free}


def media_entries(root: Path, owner: str):
    for kind, label in MEDIA_KINDS:
        for key, path in records(root, kind):
            if key.split("/")[1] != owner:
                continue
            item = read_json(path, root)
            day = date_of(item) if item else None
            if day is None:
                continue
            for entry in (item, *comments(item)):
                for attachment, name in attachments(entry, path.parent, root):
                    suffix = attachment.suffix.lower()
                    if suffix in IMAGE_MIMES or suffix in VIDEO_MIMES:
                        yield day, label, attachment, name


def media_months(root: Path, owner: str) -> list[dict[str, Any]]:
    months: dict[str, dict[str, int]] = {}
    for day, _, attachment, _ in media_entries(root, owner):
        month = months.setdefault(day.strftime("%Y-%m"), {"photos": 0, "videos": 0, "bytes": 0})
        month["videos" if attachment.suffix.lower() in VIDEO_MIMES else "photos"] += 1
        try:
            month["bytes"] += attachment.stat().st_size
        except OSError:
            pass
    return [{"month": month, **values} for month, values in sorted(months.items(), reverse=True)]


class ZipSink:
    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        data = b"".join(self.parts)
        self.parts.clear()
        return data


def stream_zip(files):
    sink = ZipSink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
        for path, arcname, day in files:
            try:
                source = path.open("rb")
            except OSError:
                continue
            with source:
                info = zipfile.ZipInfo(arcname, date_time=(day.year, day.month, day.day, 12, 0, 0))
                info.compress_type = zipfile.ZIP_STORED
                info.file_size = os.fstat(source.fileno()).st_size
                with bundle.open(info, "w") as target:
                    while chunk := source.read(ZIP_CHUNK):
                        target.write(chunk)
                        if data := sink.drain():
                            yield data
            if data := sink.drain():
                yield data
    if data := sink.drain():
        yield data


def item_fields(kind: str, data: dict[str, Any]) -> list[dict[str, str]]:
    if kind in ("menus", "reports"):
        values = MENU_LABELS if kind == "menus" else LIFE_LABELS
        return [
            {"label": label, "value": display(data[field], field)}
            for field, label in values.items()
            if data.get(field) not in (None, "", [], {})
        ]
    fields: list[dict[str, str]] = []
    if kind == "schedules":
        for key, label in (("class_name", "반"), ("address_summary", "장소"), ("author_name", "작성자")):
            if data.get(key):
                fields.append({"label": label, "value": plain(str(data[key]))})
    elif kind == "medications":
        if data.get("class_name"):
            fields.append({"label": "반", "value": plain(str(data["class_name"]))})
        if data.get("symptom"):
            fields.append({"label": "증상", "value": plain(str(data["symptom"]))})
        med_items = data.get("items") or []
        if isinstance(med_items, list) and med_items:
            pres_map = {"room": "실온", "refrigerated": "냉장", "cold": "냉장"}
            lines = []
            for entry in med_items:
                if not isinstance(entry, dict):
                    continue
                parts = []
                if entry.get("medicine_type"):
                    parts.append(str(entry["medicine_type"]))
                if entry.get("dosage"):
                    parts.append(f"용량 {entry['dosage']}")
                if entry.get("frequency"):
                    parts.append(f"{entry['frequency']}회")
                if entry.get("medication_time"):
                    parts.append(f"시간 {entry['medication_time']}")
                if entry.get("preservation"):
                    parts.append(
                        f"보관 {pres_map.get(str(entry['preservation']), entry['preservation'])}"
                    )
                if entry.get("special_note"):
                    parts.append(f"특이사항 {entry['special_note']}")
                if parts:
                    lines.append(" · ".join(parts))
            if lines:
                fields.append({"label": "투약 내용", "value": "\n".join(lines)})
        report = data.get("report")
        if isinstance(report, dict):
            rep_parts = []
            if report.get("reporter_name"):
                rep_parts.append(f"담당 {report['reporter_name']}")
            if report.get("special_note"):
                rep_parts.append(str(report["special_note"]))
            if rep_parts:
                fields.append({"label": "투약 완료 보고", "value": " · ".join(rep_parts)})
    elif kind == "return_homes":
        for key, label in (
            ("class_name", "반"),
            ("datetime_requested", "귀가 요청 일시"),
            ("method", "귀가 방법"),
            ("guardian_name", "보호자/인계자"),
        ):
            if data.get(key):
                fields.append({"label": label, "value": plain(str(data[key]))})
        if "is_confirmed" in data:
            fields.append(
                {"label": "원 확인", "value": "확인 완료" if data.get("is_confirmed") else "미확인"}
            )
        if data.get("date_confirmed"):
            fields.append({"label": "확인 시각", "value": plain(str(data["date_confirmed"]))})
    elif kind == "temperatures":
        for idx, entry in enumerate(data.get("records") or [], 1):
            if isinstance(entry, dict):
                rendered = display(entry)
                if rendered:
                    fields.append({"label": f"기록 {idx}", "value": rendered})
    return fields


class ArchiveService:
    """Thread-safe query/state facade over a local Kidsnote archive directory."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._stats_cache: dict[Any, Any] = {}
        self._storage_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._catalog_locks = {kind: Lock() for kind in GROUPS}
        self._catalog_cache: dict[str, tuple[float, tuple, list, dict]] = {}

    def _catalog_snapshot(self, kind: str, generation: tuple):
        """Keep per-kind metadata in HA memory, not on the archive drive.

        A backup completion changes the generation. The TTL also catches edits
        made directly on disk, outside the backup worker.
        """
        with self._catalog_locks[kind]:
            cached = self._catalog_cache.get(kind)
            if cached and cached[1] == generation and time.monotonic() - cached[0] < CATALOG_TTL:
                return cached[2], cached[3]
            rows, names = [], {}
            for key, path in records(self.root, kind):
                try:
                    st = path.stat()
                except OSError:
                    continue
                record = summary(path, st.st_mtime_ns, st.st_size)
                if not record:
                    continue
                group_id = key.split("/")[1]
                if group_id not in names:
                    profile = self.root / GROUPS[kind] / group_id / "profile.json"
                    names[group_id] = plain(read_json(profile, self.root).get("name"))
                rows.append((key, group_id, record))
            rows.sort(key=lambda row: (row[2]["date"], row[0]), reverse=True)
            self._catalog_cache[kind] = (time.monotonic(), generation, rows, names)
            return rows, names

    def catalog(
        self,
        *,
        kind: str = "reports",
        owner: str = "",
        q: str = "",
        month: str = "",
        only_video: bool = False,
        page: int = 1,
        scope: str = "all",
        today: date | None = None,
    ) -> dict[str, Any]:
        if (kind not in GROUPS or (owner and not ID_RE.fullmatch(owner))
                or (month and not MONTH_RE.fullmatch(month)) or scope not in ("recent", "all")):
            raise ServiceError(400)
        query = q[:200].casefold().split()
        page = max(1, page)
        status = read_json(self.root / "status.json", self.root)
        generation = (status.get("started_at"), status.get("finished_at"), status.get("state"))
        rows, names = self._catalog_snapshot(kind, generation)
        date_range = None
        if scope == "recent" and not month:
            # The range is recomputed on every request (including across midnight).
            end_day = today or date.today()
            date_range = (previous_month_day(end_day).isoformat(), end_day.isoformat())
        matches, months = [], set()
        for key, group_id, record in rows:
            if owner and owner != group_id:
                continue
            day = record["date"]
            if day:
                months.add(day[:7])
            if month and not day.startswith(month):
                continue
            if date_range:
                # Temperature archives are one bundle per calendar month.
                # Include a bundle that overlaps the window, even when its
                # synthetic first-of-month date precedes the cutoff.
                if kind == "temperatures":
                    if not (date_range[0][:7] <= day[:7] <= date_range[1][:7]):
                        continue
                elif not (date_range[0] <= day <= date_range[1]):
                    continue
            if only_video and not record["has_video"]:
                continue
            if query and not all(word in record["search"] for word in query):
                if not record["doc_files"]:
                    continue
                combined = record["search"] + "\n" + "\n".join(
                    document(p) for p in record["doc_files"]
                ).casefold()
                if not all(word in combined for word in query):
                    continue
            matches.append((key, record))
        items = [
            {"key": key, **{field: value for field, value in record.items()
                            if field not in ("search", "doc_files")}}
            for key, record in matches[(page - 1) * 12 : page * 12]
        ]
        result = {
            "items": items,
            "total": len(matches),
            "owners": [{"id": value, "name": names[value]} for value in sorted(names)],
            "months": sorted(months, reverse=True),
            "status": status,
        }
        if date_range:
            result["date_range"] = {"from": date_range[0], "to": date_range[1]}
        return result

    def get_item(self, key: str) -> dict[str, Any]:
        path = meta_path(self.root, key)
        data = read_json(path, self.root) if path else {}
        if not data or path is None:
            raise ServiceError(404)
        day = date_of(data)
        kind = key.split("/")[0]
        fields = item_fields(kind, data)
        home_note = None
        if kind == "reports" and day:
            note = read_notes(self.root).get(key.split("/")[1], {}).get(day.isoformat())
            home_note = note_view(day.isoformat(), note) if note else None
        return {
            "home_note": home_note,
            "title": plain(data.get("title")),
            "body": body(data),
            "date": day.isoformat() if day else "",
            "author": plain(author(data).get("name") or data.get("author_name")),
            "fields": fields,
            "attachments": [
                serialize_asset(p, n) for p, n in attachments(data, path.parent, self.root)
            ],
            "comments": [
                {
                    "body": body(comment),
                    "name": plain(author(comment).get("name") or comment.get("author_name")),
                    "date": cday.isoformat() if (cday := date_of(comment)) else "",
                    "attachments": [
                        serialize_asset(p, n)
                        for p, n in attachments(comment, path.parent, self.root)
                    ],
                }
                for comment in comments(data)
            ],
        }

    def get_board(self) -> dict[str, Any]:
        data = serialize_board(self.root)
        data["checked"] = read_checked_supplies(self.root)
        return data

    def get_calendar(self, month: str = "", owner: str = "") -> dict[str, Any]:
        today = supplies.today_kst()
        today_iso = today.isoformat()
        month = month or today.strftime("%Y-%m")
        if not MONTH_RE.fullmatch(month) or (owner and not ID_RE.fullmatch(owner)):
            raise ServiceError(400)
        month_start = f"{month}-01"
        month_end = f"{month}-31"
        events = []
        if month_end >= today_iso:
            board_data = serialize_board(self.root)
            events = [
                entry
                for entry in board_data["events"]
                if entry["start"] <= month_end
                and entry["end"] >= month_start
                and (
                    not owner
                    or not entry.get("page_id", "").startswith("reports/")
                    or entry.get("page_id", "").split("/")[1:2] == [owner]
                )
            ]
        child_names: dict[str, str] = {}
        child_ids: set[str] = set()
        for kind in ("reports", "albums"):
            for key, _ in records(self.root, kind):
                child_ids.add(key.split("/")[1])
        for child_id in sorted(child_ids):
            child_names[child_id] = plain(
                read_json(self.root / "children" / child_id / "profile.json", self.root).get("name")
            )
        items = []
        for kind in (
            "reports",
            "albums",
            "notices",
            "menus",
            "schedules",
            "medications",
            "return_homes",
        ):
            for key, path in records(self.root, kind):
                group_id = key.split("/")[1]
                is_child_kind = GROUPS[kind] == "children"
                if owner and is_child_kind and group_id != owner:
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                record = summary(path, st.st_mtime_ns, st.st_size)
                if not record or not record["date"].startswith(month):
                    continue
                items.append(
                    {
                        "key": key,
                        "kind": kind,
                        "date": record["date"],
                        "title": record["title"],
                        "excerpt": record["excerpt"],
                        "cover": record["cover"],
                        "owner": group_id,
                        "owner_name": child_names.get(group_id, "") if is_child_kind else "",
                    }
                )
        items.sort(key=lambda entry: (entry["date"], entry["kind"], entry["key"]), reverse=True)
        return {
            "today": today_iso,
            "month": month,
            "owners": [{"id": cid, "name": child_names[cid]} for cid in sorted(child_ids)],
            "events": events,
            "records": items,
        }

    def get_stats(self, owner: str = "", period: str = "90") -> dict[str, Any]:
        if (owner and not ID_RE.fullmatch(owner)) or period not in STAT_PERIODS:
            raise ServiceError(400)
        by_owner: dict[str, list[tuple[str, Path]]] = {}
        for key, path in records(self.root, "reports"):
            by_owner.setdefault(key.split("/")[1], []).append((key, path))
        owners = [
            {
                "id": cid,
                "name": plain(
                    read_json(self.root / "children" / cid / "profile.json", self.root).get("name")
                ),
            }
            for cid in sorted(by_owner)
        ]
        if not owner and owners:
            owner = owners[0]["id"]
        name = next((entry["name"] for entry in owners if entry["id"] == owner), "")
        today = supplies.today_kst()
        files = []
        for kind in ("reports", "albums"):
            for key, path in (
                by_owner.get(owner, []) if kind == "reports" else records(self.root, kind)
            ):
                if key.split("/")[1] == owner:
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    files.append((key, st.st_mtime_ns, st.st_size))
        signature = (owner, period, name, today, tuple(sorted(files)))
        with STATS_LOCK:
            result = self._stats_cache.get(signature)
        if result is None:
            reports = []
            for key, path in by_owner.get(owner, []):
                item = read_json(path, self.root)
                if item:
                    reports.append((key, item, body(item), date_of(item)))
            result = stats.analyze(
                reports,
                child_name=name,
                today=today,
                days=STAT_PERIODS[period],
                photo_days=photo_days(self.root, owner) if owner else (),
            )
            with STATS_LOCK:
                if len(self._stats_cache) >= 8:
                    self._stats_cache.pop(next(iter(self._stats_cache)))
                self._stats_cache[signature] = result
        notes = read_notes(self.root).get(owner, {})
        return {
            "owners": owners,
            "owner": owner,
            "days": period,
            **result,
            "reviewed": read_reviewed(self.root),
            "home_flags": [{"id": flag, "label": label} for flag, label in HOME_FLAGS.items()],
            "notes": [
                note_view(day, note) for day, note in sorted(notes.items(), reverse=True)[:MAX_NOTE_LIST]
            ],
        }

    def get_storage(self) -> dict[str, Any]:
        now = time.monotonic()
        with STORAGE_LOCK:
            cached = self._storage_cache.get("scan")
            usage = cached[1] if cached and now - cached[0] < STORAGE_TTL else None
        if usage is None:
            usage = scan_storage(self.root)
            with STORAGE_LOCK:
                self._storage_cache["scan"] = (now, usage)
        owners = sorted(
            {key.split("/")[1] for kind, _ in MEDIA_KINDS for key, _ in records(self.root, kind)}
        )
        return {
            "folder": self.root.name,
            "container_path": str(self.root),
            "usage": usage,
            "owners": [
                {
                    "id": cid,
                    "name": plain(
                        read_json(self.root / "children" / cid / "profile.json", self.root).get(
                            "name"
                        )
                    ),
                }
                for cid in owners
            ],
        }

    def resolve_media(self, kind: str, owner: str, entry: str, name: str) -> tuple[Path, str, str]:
        path = meta_path(self.root, f"{kind}/{owner}/{entry}")
        data = read_json(path, self.root) if path else {}
        if not data or path is None or not FILENAME_RE.fullmatch(name):
            raise ServiceError(404)
        for item in (data, *comments(data)):
            for attachment, label in attachments(item, path.parent, self.root):
                if attachment.name == name:
                    suffix = attachment.suffix.lower()
                    mime = IMAGE_MIMES.get(suffix) or VIDEO_MIMES.get(suffix) or "application/octet-stream"
                    return attachment, mime, label
        raise ServiceError(404)

    def resolve_item_zip(self, kind: str, owner: str, entry: str) -> tuple[list[tuple[Path, str, date]], str]:
        path = meta_path(self.root, f"{kind}/{owner}/{entry}")
        data = read_json(path, self.root) if path else {}
        if not data or path is None:
            raise ServiceError(404)
        raw_files = [
            (attachment, label)
            for record in (data, *comments(data))
            for attachment, label in attachments(record, path.parent, self.root)
        ]
        if not raw_files:
            raise ServiceError(404)
        day = date_of(data) or supplies.today_kst()
        used: set[str] = set()
        files = [
            (attachment, safe_zip_name(label, attachment.name, used), day)
            for attachment, label in raw_files
        ]
        prefix = day.isoformat() if date_of(data) else entry
        title = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", plain(data.get("title"))).strip("_")[:30]
        zip_name = f"{prefix}_{title}.zip" if title else f"{prefix}_{kind}.zip"
        return files, zip_name

    def resolve_month_zip(self, owner: str, month: str) -> tuple[list[tuple[Path, str, date]], str]:
        if not ID_RE.fullmatch(owner) or not MONTH_RE.fullmatch(month):
            raise ServiceError(404)
        entries = sorted(
            (e for e in media_entries(self.root, owner) if e[0].strftime("%Y-%m") == month),
            key=lambda e: (e[0], e[1], e[2].parent.name, e[2].name),
        )
        if not entries:
            raise ServiceError(404)
        used: set[str] = set()
        files = [
            (path, safe_zip_name(f"{day.isoformat()}_{label}_{name}", path.name, used), day)
            for day, label, path, name in entries
        ]
        child = plain(
            read_json(self.root / "children" / owner / "profile.json", self.root).get("name")
        )
        child = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", child).strip("_")[:20]
        zip_name = f"{child + '_' if child else ''}{month}_사진영상.zip"
        return files, zip_name

    def summary_metrics(self) -> dict[str, Any]:
        """Compute lightweight summary stats for HA sensor/calendar entities."""
        total_records = 0
        counts_by_kind: dict[str, int] = {}
        for kind in GROUPS:
            c = sum(1 for _ in records(self.root, kind))
            counts_by_kind[kind] = c
            total_records += c
        status = read_json(self.root / "status.json", self.root)
        board = serialize_board(self.root)
        checked = set(read_checked_supplies(self.root))
        unchecked_requests = [
            r
            for r in board.get("requests", [])
            if f"{r.get('page_id') or r.get('item_id')}:{r.get('text', '')[:80]}" not in checked
        ]
        storage = self.get_storage().get("usage", {})
        return {
            "status": status,
            "total_records": total_records,
            "counts_by_kind": counts_by_kind,
            "upcoming_events": board.get("events", []),
            "unchecked_supplies": unchecked_requests,
            "total_supplies": len(board.get("requests", [])),
            "storage": storage,
        }
