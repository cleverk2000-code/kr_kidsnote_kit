"""Read-only archive projection for the web panel, isolated from backup/PhotoFrame."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import RLock
from time import monotonic

from . import archive_service as a
from .archive import write_json

INDEX_VERSION = 2
REVALIDATE = 3600
CALENDAR_KINDS = tuple(kind for kind in a.GROUPS if kind != "temperatures")


def _named_id(value):
    if isinstance(value, dict):
        value = value.get("id")
    value = str(value or "")
    return value if a.ID_RE.fullmatch(value) else ""


def _center(meta):
    return _named_id(meta.get("center_id") or meta.get("center"))


class ViewerArchive:
    """Cache only NAS metadata locally, never change an archived record or schedule."""

    def __init__(self, root, storage):
        self.root = Path(root)
        self.storage = Path(storage) / sha256(str(root).encode()).hexdigest()[:24]
        self.service = a.ArchiveService(self.root)
        self.lock = RLock()
        self.snapshots = {}
        self.derived = {}
        self.revision = 0
        self.last_status = (float("-inf"), {})

    def status(self):
        now = monotonic()
        if now - self.last_status[0] >= 3:
            self.last_status = (now, a.read_json(self.root / "status.json", self.root))
        return self.last_status[1]

    def snapshot(self, kind):
        group = a.GROUPS[kind]
        state = self.status()
        generation = [state.get("finished_at"), state.get("last_success_at"), state.get("state")]
        now = monotonic()
        current = self.snapshots.get(kind)
        if current and current["generation"] == generation and now < current["expires"]:
            return current
        path = self.storage / (kind + ".json")
        old = current if current else self._read_index(path)
        if not state and old and old["generation"][:2] != [None, None]:
            # A detached mount must not look like a new empty archive.
            self.snapshots[kind] = old
            return old
        if not current and state and old and old["generation"] == generation:
            old["expires"] = now + REVALIDATE
            self.snapshots[kind] = old
            return old

        names, indexed = {}, {}
        previous = old["index"] if old else {}
        for key, meta_path in a.records(self.root, kind):
            try:
                st = meta_path.stat()
            except OSError:
                continue
            fingerprint = [st.st_mtime_ns, st.st_size]
            cached = previous.get(key)
            if cached and cached[0] == fingerprint:
                meta = cached[1]
            else:
                meta = a.read_json(meta_path, self.root)
            if not meta:
                continue
            owner = key.split("/")[1]
            if owner not in names:
                names[owner] = a.plain(a.read_json(self.root / group / owner / "profile.json", self.root).get("name"))
            indexed[key] = [fingerprint, meta]
        center_ids = {value for _, meta in indexed.values() if (value := _center(meta))}
        center_names = {cid: a.plain(a.read_json(self.root / "centers" / cid / "profile.json", self.root).get("name"))
                        for cid in center_ids}
        fresh = {"version": INDEX_VERSION, "generation": generation, "index": indexed, "names": names,
                 "center_names": center_names}
        if state and (not old or any(fresh[k] != old.get(k) for k in fresh)):
            try:
                self.storage.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_json(path, fresh)
                path.chmod(0o600)
            except OSError:
                pass  # HA local cache is optional.
        fresh["expires"] = now + REVALIDATE
        self.snapshots[kind] = fresh
        self.revision += 1
        self.derived.clear()
        self.summary.cache_clear()
        return fresh

    @staticmethod
    def _read_index(path):
        old = a.read_json(path)
        return old if old.get("version") == INDEX_VERSION else None

    def archived(self, kind):
        for key, (_, meta) in self.snapshot(kind)["index"].items():
            yield key, a.meta_path(self.root, key), meta

    @lru_cache(maxsize=4096)
    def summary(self, key):
        kind = key.split("/")[0]
        meta = self.snapshots[kind]["index"][key][1]
        return a.record_summary(meta, a.meta_path(self.root, key), check_media=False)

    def records(self, kind):
        self.snapshot(kind)
        for key, _, meta in self.archived(kind):
            yield key, meta, self.summary(key)

    def directory(self, kinds):
        pairs, child_names, center_names, classes = defaultdict(set), {}, {}, defaultdict(set)
        for kind in dict.fromkeys(("reports", *kinds)):
            snap = self.snapshot(kind)
            center_names.update({cid: name for cid, name in snap.get("center_names", {}).items() if name})
            if a.GROUPS[kind] == "children":
                child_names.update({key: value for key, value in snap["names"].items() if value or key not in child_names})
            else:
                center_names.update({key: value for key, value in snap["names"].items() if value or key not in center_names})
            for key, (_, meta) in snap["index"].items():
                owner = key.split("/")[1]
                center = owner if a.GROUPS[kind] == "centers" else _center(meta)
                if not center:
                    continue
                node = meta.get("center")
                name = a.plain(node.get("name")) if isinstance(node, dict) else a.plain(meta.get("center_name"))
                if name:
                    center_names.setdefault(center, name)
                    center_names[center] = center_names[center] or name
                else:
                    center_names.setdefault(center, "")
                if a.GROUPS[kind] == "children":
                    pairs[owner].add(center)
                    cls = _named_id(meta.get("belong_to_class") or meta.get("cls") or meta.get("class_id"))
                    if cls:
                        classes[(center, cls)].add(owner)
        return pairs, child_names, center_names, classes

    def labels(self, key, meta, context):
        pairs, children, centers, classes = context
        kind, owner, _ = key.split("/")
        if a.GROUPS[kind] == "children":
            center = _center(meta)
            if not center and len(pairs[owner]) == 1:
                center = next(iter(pairs[owner]))
            child_ids = [owner]
        else:
            center = owner
            cls = _named_id(meta.get("belong_to_class") or meta.get("cls") or meta.get("class_id"))
            child_ids = sorted(classes.get((center, cls), ())) if cls else sorted(cid for cid in pairs if center in pairs[cid])
        return {
            "center_id": center,
            "center_name": centers.get(center, ""),
            "child_ids": child_ids,
            "child_names": [children[cid] for cid in child_ids if children.get(cid)],
        }

    @staticmethod
    def matches(labels, child, center):
        return (not child or child in labels.get("child_ids", ())) and (not center or center == labels.get("center_id"))

    @staticmethod
    def options(ctx):
        pairs, children, centers, _ = ctx
        return {
            "children": [{"id": cid, "name": name, "centers": sorted(pairs[cid])} for cid, name in sorted(children.items())],
            "centers": [{"id": cid, "name": name} for cid, name in sorted(centers.items())],
        }

    @staticmethod
    def window(today, month, scope):
        return (a.previous_month_day(today).isoformat(), today.isoformat()) if scope == "recent" and not month else None

    @staticmethod
    def includes(day, month, window, kind=""):
        if month:
            return day.startswith(month)
        if not window:
            return True
        if kind == "temperatures":
            return window[0][:7] <= day[:7] <= window[1][:7]
        return window[0] <= day <= window[1]

    @staticmethod
    def card(key, record, labels):
        return {"key": key, **{k: v for k, v in record.items() if k not in ("search", "doc_files")}, **labels}

    def catalog(self, kind, child, center, month, scope, query, video, page, today):
        context = self.directory((kind,))
        window = self.window(today, month, scope)
        words = query[:200].casefold().split()
        rows, months = [], set()
        for key, meta, record in self.records(kind):
            ident = self.labels(key, meta, context)
            if not self.matches(ident, child, center):
                continue
            day = record["date"]
            if day:
                months.add(day[:7])
            if not self.includes(day, month, window, kind) or (video and not record["has_video"]):
                continue
            if words and not all(word in record["search"] for word in words):
                if not record["doc_files"]:
                    continue
                text = record["search"] + "\n" + "\n".join(
                    a.document(p) for p in record["doc_files"] if a.safe_path(p, self.root)
                ).casefold()
                if not all(word in text for word in words):
                    continue
            rows.append((day, key, record, ident))
        rows.sort(key=lambda row: row[:2], reverse=True)
        return {
            **self.options(context), "months": sorted(months, reverse=True), "total": len(rows),
            "items": [self.card(k, r, ident) for _, k, r, ident in rows[(page - 1) * 12:page * 12]],
            "date_range": {"from": window[0], "to": window[1]} if window else None, "status": self.status(),
        }

    def board(self, context, today, request_from=None):
        for kind in ("reports", "notices"):
            self.snapshot(kind)
        key = ("board", today, self.revision, request_from)
        if key not in self.derived:
            if len(self.derived) >= 24:
                self.derived.pop(next(iter(self.derived)))
            self.derived[key] = a.serialize_board(self.root, self.archived, today=today, request_from=request_from)
        board = self.derived[key]
        return {
            **board,
            **{group: [self.identify(entry, context) for entry in board[group]] for group in ("requests", "events")},
        }

    def identify(self, entry, context):
        key = entry.get("page_id", "")
        kind = key.split("/")[0]
        snap = self.snapshots.get(kind)
        record = snap["index"].get(key) if snap else None
        return {**entry, **self.labels(key, record[1], context)} if record else entry

    def supplies(self, child, center, month, scope, today):
        context = self.directory(("notices",))
        window = self.window(today, month, scope)
        start = date.fromisoformat(month + "-01") if month else date.fromisoformat(window[0]) if window else date.min
        board = self.board(context, today, min(start, a.previous_month_day(today)))
        months = {day.strftime("%Y-%m") for kind in ("reports", "notices")
                  for _, _, meta in self.archived(kind) if (day := a.date_of(meta))}
        return {
            **self.options(context),
            "months": sorted(months, reverse=True),
            "requests": [r for r in board["requests"] if self.matches(r, child, center)
                         and self.includes(r["posted"], month, window)],
            "checked": a.read_checked_supplies(self.root),
        }

    def calendar(self, child, center, month, today):
        month = month or today.strftime("%Y-%m")
        context = self.directory(CALENDAR_KINDS)
        records = [
            {**self.card(key, record, ident), "kind": kind}
            for kind in CALENDAR_KINDS
            for key, meta, record in self.records(kind)
            if record["date"].startswith(month)
            for ident in (self.labels(key, meta, context),)
            if self.matches(ident, child, center)
        ]
        events = [entry for entry in self.board(context, today)["events"]
                  if entry["start"] <= f"{month}-31" and entry["end"] >= f"{month}-01"
                  and self.matches(entry, child, center)] if f"{month}-31" >= today.isoformat() else []
        records.sort(key=lambda r: (r["date"], r["kind"], r["key"]), reverse=True)
        return {**self.options(context), "today": today.isoformat(), "month": month,
                "records": records, "events": events}

    def stats(self, child, center, period, today):
        context = self.directory(("albums",))
        options = self.options(context)
        owners = [o for o in options["children"] if not center or center in o["centers"]]
        if not child and owners:
            child = owners[0]["id"]
        name = next((o["name"] for o in owners if o["id"] == child), "")
        key = ("stats", self.revision, today, child, center, period)
        result = self.derived.get(key)
        if result is None:
            reports, photos = [], set()
            for kind in ("reports", "albums"):
                for rec_key, meta, record in self.records(kind):
                    if rec_key.split("/")[1] != child or not self.matches(self.labels(rec_key, meta, context), child, center):
                        continue
                    day = a.date_of(meta)
                    if kind == "reports":
                        reports.append((rec_key, meta, a.body(meta), day))
                    if day and record["cover"]:
                        photos.add(day)
            result = a.stats.analyze(reports, child_name=name, today=today, days=a.STAT_PERIODS[period], photo_days=photos)
            if len(self.derived) >= 24:
                self.derived.pop(next(iter(self.derived)))
            self.derived[key] = result
        notes = a.read_notes(self.root).get(child, {})
        return {**options, "owners": owners, "owner": child, "days": period, **result,
                "reviewed": a.read_reviewed(self.root),
                "home_flags": [{"id": flag, "label": label} for flag, label in a.HOME_FLAGS.items()],
                "notes": [a.note_view(day, note) for day, note in sorted(notes.items(), reverse=True)[:a.MAX_NOTE_LIST]]}

    def query(self, kind, child, center, month, scope, query, video, page, period, today, key):
        if ((child and not a.ID_RE.fullmatch(child)) or (center and not a.ID_RE.fullmatch(center))
                or (month and not a.MONTH_RE.fullmatch(month)) or scope not in ("recent", "all")
                or period not in a.STAT_PERIODS):
            raise a.ServiceError(400)
        with self.lock:
            if kind in a.GROUPS:
                return self.catalog(kind, child, center, month, scope, query, video, page, today)
            if kind == "supplies":
                return self.supplies(child, center, month, scope, today)
            if kind == "stats":
                return self.stats(child, center, period, today)
            if kind == "calendar":
                return self.calendar(child, center, month, today)
            if kind == "item":
                result = self.service.get_item(key)
                group = key.split("/")[0]
                return {**result, **self.labels(key, a.read_json(a.meta_path(self.root, key), self.root), self.directory((group,)))}
            raise a.ServiceError(400)
