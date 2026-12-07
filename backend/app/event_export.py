"""Event export by local date range or month: bounds, CSV rows, preview numbers and the streamed ZIP.

Dates are calendar days in the SITE zone (`EventStore.zone()`), inclusive: `from` 00:00 local → `to + 1 day` 00:00 local, both
converted to UTC (so a DST day is 23 or 25 hours long and nothing is lost or doubled). The ZIP is produced by a generator
(`zipfile` on a non-seekable sink, so entries carry data descriptors): images and clips are copied in 1 MiB chunks, the CSV is
spooled (memory up to 4 MiB, then a temp file) and added last, deflated. Memory stays bounded whatever the range.
"""
from __future__ import annotations

import calendar
import csv
import io
import os
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone, tzinfo
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Iterator

from .events import CSV_COLUMNS, EventStore, csv_cell, iso

EXPORT_MAX_EVENTS = 100_000
EXTRA_COLUMNS = ["camera_name", "zone_name", "department", "utc_offset", "acknowledged_at", "image", "clip"]
COLUMNS = CSV_COLUMNS + EXTRA_COLUMNS
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
OFFSET_RE = re.compile(r"^[+-]\d{2}:\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
CHUNK = 1 << 20
FLUSH_AT = 256 << 10               # hand bytes to the client in pieces of at least this size (except the last)
CSV_EST_BYTES = 300                 # deflated CSV bytes per event, for the size estimate only


class ExportError(ValueError):
    """Bad range parameters → HTTP 422 VALIDATION_ERROR (`fields` names the offending parameters)."""

    def __init__(self, message: str, **fields: str) -> None:
        super().__init__(message)
        self.fields = fields


@dataclass(frozen=True)
class Range:
    start: datetime          # UTC, inclusive
    end: datetime            # UTC, exclusive
    first: date
    last: date
    tz: str
    month: str | None = None

    @property
    def since(self) -> str:
        return iso(self.start.timestamp())

    @property
    def before(self) -> str:
        return iso(self.end.timestamp())

    @property
    def filename(self) -> str:
        return f"events_{self.first.isoformat()}_{self.last.isoformat()}.zip"


def is_date_mode(from_: str | None, to: str | None, month: str | None) -> bool:
    """True when the caller uses local dates / a month (export.csv keeps its old ISO-timestamp meaning otherwise)."""
    return bool(month) or any(v and DATE_RE.match(v) for v in (from_, to))


def parse_instant(value: str | None, name: str) -> str | None:
    """An ISO-8601 instant (any offset, 'Z', or naive = UTC) -> the store's canonical UTC string, so it compares correctly with `ts`."""
    if not value:
        return None
    v = value.strip()
    try:
        d = datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith(("Z", "z")) else v)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return iso(d.timestamp())
    except (ValueError, OverflowError, OSError):
        raise ExportError(f"`{name}` must be an ISO-8601 timestamp or YYYY-MM-DD", **{name: "expected ISO-8601"}) from None


def _day(value: str, name: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ExportError(f"`{name}` must be a calendar date YYYY-MM-DD", **{name: "expected YYYY-MM-DD"}) from None


def local_midnight_utc(d: date, zone: tzinfo) -> datetime:
    return datetime.combine(d, dtime(0, 0), tzinfo=zone).astimezone(timezone.utc)


def parse_range(zone: tzinfo, tz_name: str, from_: str | None, to: str | None, month: str | None) -> Range:
    if month:
        if from_ or to:
            raise ExportError("use either `month` or `from`/`to`, not both", month="conflicts with from/to")
        if not MONTH_RE.match(month):
            raise ExportError("`month` must be YYYY-MM", month="expected YYYY-MM")
        y, m = int(month[:4]), int(month[5:])
        first, last = date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    else:
        if not from_ or not to:
            raise ExportError("give both `from` and `to` (YYYY-MM-DD), or `month` (YYYY-MM)", **{"from": "required", "to": "required"})
        first, last = _day(from_, "from"), _day(to, "to")
        if first > last:
            raise ExportError("`from` must not be after `to`", **{"from": "after to"})
    return Range(local_midnight_utc(first, zone), local_midnight_utc(last + timedelta(days=1), zone), first, last, tz_name, month)


# ---------------------------------------------------------------- CSV
def csv_row(e: dict[str, Any], camera_name: str, department: str, image: str, clip: str) -> list[Any]:
    payload = e.get("payload") or {}
    off = e.get("utc_offset")
    cells = [csv_cell(e.get(c)) for c in CSV_COLUMNS] + [csv_cell(v) for v in (camera_name, payload.get("zone_name") if isinstance(payload, dict) else None, department)]
    # "+05:30" starts with "+" but is system-generated and strictly shaped: the guard would only corrupt it
    cells.append(off if isinstance(off, str) and OFFSET_RE.match(off) else csv_cell(off))
    return cells + [csv_cell(e.get("acknowledged_at")), csv_cell(image), csv_cell(clip)]


def _line(row: list[Any]) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(row)
    return out.getvalue()


def _department(hook: Callable[[dict[str, Any]], list[str]] | None, e: dict[str, Any]) -> str:
    try:
        return "; ".join(hook(e)) if hook else ""
    except Exception:  # noqa: BLE001 — a routing problem must not break an export
        return ""


def stream_csv(store: EventStore, filters: dict[str, Any], visible: Callable[[dict[str, Any]], bool] | None,
               camera_name: Callable[[str], str], departments: Callable[[dict[str, Any]], list[str]] | None) -> Iterator[bytes]:
    """CSV-only export: same columns as the ZIP's events.csv, image / clip empty."""
    yield _line(COLUMNS).encode()
    for e in store.iter_events(filters, visible, newest_first=True):
        yield _line(csv_row(e, camera_name(e.get("camera_id") or ""), _department(departments, e), "", "")).encode()


# ---------------------------------------------------------------- preview
def _size(p: Path | None) -> int | None:
    try:
        return p.stat().st_size if p else None
    except OSError:
        return None


def preview(store: EventStore, rng: Range, filters: dict[str, Any], visible: Callable[[dict[str, Any]], bool] | None,
            clip_path: Callable[[str], Path | None], include_clips: bool = False) -> dict[str, Any]:
    f = {**filters, "since": rng.since, "before": rng.before}
    count = store.count(f, visible, stop_at=EXPORT_MAX_EVENTS + 1)
    too_large = count > EXPORT_MAX_EVENTS
    images = image_bytes = clips = clip_bytes = scanned = 0
    for e in islice(store.iter_events(f, visible), 500 if too_large else None):      # too large: sample, never scan 100k+ files
        scanned += 1
        n = _size(store.snap_dir / f"{e['id']}.jpg")
        if n is not None:
            images, image_bytes = images + 1, image_bytes + n
        c = _size(clip_path(e["id"]))
        if c is not None:
            clips, clip_bytes = clips + 1, clip_bytes + c
    if too_large and scanned:                           # extrapolate the sample
        k = count / scanned
        images, image_bytes, clips, clip_bytes = (int(v * k) for v in (images, image_bytes, clips, clip_bytes))
    estimated = count * CSV_EST_BYTES + image_bytes + (clip_bytes if include_clips else 0)
    return {"count": count, "images": images, "image_bytes": image_bytes, "clips": clips, "clip_bytes": clip_bytes,
            "estimated_bytes": estimated, "from_utc": rng.since, "to_utc": rng.before, "tz": rng.tz,
            "too_large": too_large, "max_events": EXPORT_MAX_EVENTS}


# ---------------------------------------------------------------- ZIP
class _Sink(io.RawIOBase):
    """Write-only, non-seekable: zipfile then streams entries with data descriptors; `drain()` hands out what accumulated."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._pending = 0
        self._pos = 0

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        data = bytes(b)
        self._chunks.append(data)
        self._pending += len(data)
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    def seekable(self) -> bool:
        return False

    def drain(self, at_least: int = 0) -> bytes:
        """What accumulated since the last call; b"" while it is smaller than `at_least` (few tiny chunks → fewer network writes)."""
        if self._pending < max(at_least, 1):
            return b""
        out, self._chunks, self._pending = b"".join(self._chunks), [], 0
        return out


def _zinfo(name: str, mtime: float, method: int, size: int = 0) -> zipfile.ZipInfo:
    t = time.localtime(max(mtime, 315532800))           # zip dates start in 1980
    zi = zipfile.ZipInfo(name, t[:6])
    zi.compress_type, zi.file_size, zi.external_attr = method, size, 0o600 << 16
    return zi


def stream_zip(store: EventStore, rng: Range, filters: dict[str, Any], visible: Callable[[dict[str, Any]], bool] | None,
               clip_path: Callable[[str], Path | None], include_clips: bool, camera_name: Callable[[str], str],
               departments: Callable[[dict[str, Any]], list[str]] | None) -> Iterator[bytes]:
    sink = _Sink()
    f = {**filters, "since": rng.since, "before": rng.before}
    spool = tempfile.SpooledTemporaryFile(max_size=4 << 20, mode="w+b")
    try:
        spool.write(b"\xef\xbb\xbf" + _line(COLUMNS).encode())            # UTF-8 BOM: Excel opens it as UTF-8
        with zipfile.ZipFile(sink, "w", allowZip64=True) as zf:
            def add(path: Path, arc: str) -> Iterator[bytes]:
                """Stored (JPEG / MP4 do not compress); False when the file vanished (retention) before we could open it."""
                with path.open("rb") as src:
                    st = os.fstat(src.fileno())
                    with zf.open(_zinfo(arc, st.st_mtime, zipfile.ZIP_STORED, st.st_size), "w") as dest:
                        while chunk := src.read(CHUNK):
                            dest.write(chunk)
                            if (d := sink.drain(FLUSH_AT)):
                                yield d
                if (d := sink.drain(FLUSH_AT)):
                    yield d

            for e in store.iter_events(f, visible, newest_first=True):
                eid, image, clip = e["id"], "", ""
                try:
                    yield from add(store.snap_dir / f"{eid}.jpg", f"images/{eid}.jpg")
                    image = f"images/{eid}.jpg"
                except FileNotFoundError:                                    # event without a snapshot
                    pass
                cp = clip_path(eid) if include_clips else None
                if cp:
                    try:
                        yield from add(cp, f"clips/{eid}.mp4")
                        clip = f"clips/{eid}.mp4"
                    except FileNotFoundError:
                        pass
                spool.write(_line(csv_row(e, camera_name(e.get("camera_id") or ""), _department(departments, e), image, clip)).encode())
            size = spool.tell()
            spool.seek(0)
            with zf.open(_zinfo("events.csv", time.time(), zipfile.ZIP_DEFLATED, size), "w") as dest:
                while chunk := spool.read(CHUNK):
                    dest.write(chunk)
                    if (d := sink.drain(FLUSH_AT)):
                        yield d
        if (tail := sink.drain()):                                           # central directory
            yield tail
    finally:
        spool.close()
