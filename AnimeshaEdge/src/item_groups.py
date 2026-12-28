"""Count identical items coming off a conveyor belt -- without being told what they are.

    python -m src.item_groups run --source rtsp://... --delivery INV-1042
    python -m src.item_groups report --delivery INV-1042 --sheet groups.jpg
    python -m src.item_groups name 3 "Eppen MSG 25kg"
    python -m src.item_groups merge 5 --into 3
    python -m src.item_groups report                     # every group ever seen

    Camera -> item detect -> track -> line crossing -> fingerprint -> group -> count

Boxes, bags, anything: every item that crosses the line is counted once, and
items that are *identical* are counted together. Nobody lists the products in
advance. The first item of a kind starts a group ("Type 3"); every later item
that matches it joins it. At the end of a delivery the report says "Type 3: 38,
Type 5: 25", with pictures of each.

**This is the face pipeline's idea, applied to packaging.** A group is to an item
what an Unknown-NNN stranger is to a face: a stable id for something not yet
named. `name` is enrolment -- call group 3 "Eppen MSG 25kg" once, and every later
delivery recognises it by that name. `merge` is merge_strangers -- when one
product was split into two groups, fold one into the other.

**One product can start as two groups, and that is the expected mistake.** A sack
showing its printed face and the same sack showing its blank back are different
pictures; so are the six faces of a carton. The grouping leans towards splitting
rather than merging on purpose: a split costs one `merge`, while folding two
products into one group silently corrupts both counts.

**How "identical" is decided** is item_fingerprint.py's job: look, print colour
and size, each with a threshold below. Every count row stores the scores it was
decided on, so the thresholds can be re-measured on real deliveries.

**Size needs a fixed camera.** Box area is measured at the line, which keeps
perspective the same for every item -- but only if the camera never moves.
Pass `--size-tolerance 0` for handheld footage.

**It needs a detector.** `--detector model` (default) is a YOLOX trained on one
class -- "item", anything on the belt that is not belt -- read through
goods_detect.py. `--detector bright` is a stand-in until one exists: it first
learns where the belt is from how the picture moves, then takes anything bright
or colourful on it to be an item (see BrightItemDetector). On the two test clips
it counted every sack that rode alone; two sacks touching are one bright blob
and count as one, and a sack the colour of the belt is not seen at all. A trained
detector learns both.

This is its own program with its own database (data/belt_items.db). It shares
the tracker and the line crossing with the people counter, unchanged.
"""

from __future__ import annotations

import argparse
import json
import signal
import sqlite3
import sys
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from . import evidence as media_store

import cv2
import numpy as np

from .camera import (
    DEFAULT_RECONNECT_ATTEMPTS,
    DEFAULT_RECONNECT_DELAY,
    DEFAULT_RECONNECT_MAX_DELAY,
    DEFAULT_RTSP_TRANSPORT,
    CameraError,
    ResilientCapture,
    describe,
    mask_credentials,
)
from .count_stage import geometry_error, parse_line, parse_roi
from .crossing import (
    DEFAULT_BAND_FRACTION,
    DEFAULT_MIN_HITS,
    DEFAULT_MIN_SIDE_DWELL,
    CountingLine,
    CrossingCounter,
)
from .detect import DEFAULT_CONF_FLOOR, DEFAULT_INPUT_SIZE, Detection
from .draw import CYAN, FONT, draw_counting_line, draw_footer, draw_hud, draw_track
from .item_fingerprint import HUE_BINS, Fingerprint, colour_similarity, fingerprint
from .stream import FrameStreamer
from .tracker import MultiObjectTracker

DEFAULT_DB = "data/belt_items.db"
DEFAULT_PICTURES = "data/belt_items"
DEFAULT_MODEL = "belt_items.onnx"
DEFAULT_CLASSES = "belt_items.txt"
DEFAULT_CAMERA_ID = "belt-1"
DEFAULT_STREAM_PORT = 8781

# Look, against a group's average, at or above which an item *may* join it.
# Measured on the first belt clip: the 9 MSG sacks scored 0.89-0.96 against the
# average of the others; the closest other product (another brand's white woven
# sack) scored 0.87, and cartons, rice and green sacks 0.58-0.80. Look alone
# therefore cannot separate two white printed sacks -- this is a coarse gate,
# and print colour below does the separating.
DEFAULT_LOOK_MIN = 0.85

# Print colour, against a group's average, at or above which an item may join.
# Same clip: every other product scored 0.09 or less against the MSG group. MSG
# sacks scored 0.54-0.91 against the average of all the others, but counted live
# -- against a group still only five sacks old -- one scored 0.36. So this sits
# at 0.25, clear of both, rather than at the midpoint of the offline numbers.
DEFAULT_COLOUR_MIN = 0.25

# Largest relative difference in box area at the line, e.g. 0.30 lets a group
# with a typical 40,000 px item accept 31,000-52,000 px. 0 turns size off.
DEFAULT_SIZE_TOLERANCE = 0.30

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ref       TEXT    NOT NULL,
    camera_id TEXT    NOT NULL,
    started   TEXT    NOT NULL,
    ended     TEXT,
    expected  TEXT,
    UNIQUE (ref, camera_id)
);
CREATE TABLE IF NOT EXISTS item_groups (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT UNIQUE,
    created   TEXT    NOT NULL,
    n         INTEGER NOT NULL DEFAULT 0,
    look_sum  BLOB    NOT NULL,
    hue_sum   BLOB    NOT NULL,
    printed_n INTEGER NOT NULL DEFAULT 0,
    area_sum  REAL    NOT NULL DEFAULT 0,
    area_n    INTEGER NOT NULL DEFAULT 0,
    sample    TEXT
);
CREATE TABLE IF NOT EXISTS items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id  INTEGER NOT NULL REFERENCES deliveries(id),
    group_id     INTEGER NOT NULL REFERENCES item_groups(id),
    ts           TEXT    NOT NULL,
    camera_id    TEXT    NOT NULL,
    track_id     INTEGER NOT NULL,
    direction    TEXT    NOT NULL,
    provisional  INTEGER NOT NULL DEFAULT 0,
    look_score   REAL,
    colour_score REAL,
    size_ratio   REAL,
    area         REAL,
    printed      INTEGER,
    look         BLOB,
    hue          BLOB,
    image        TEXT,
    event_uuid   TEXT,
    counted_by   TEXT    NOT NULL DEFAULT 'line'
);
CREATE INDEX IF NOT EXISTS idx_items_delivery ON items(delivery_id);
CREATE INDEX IF NOT EXISTS idx_items_group ON items(group_id);
CREATE TABLE IF NOT EXISTS item_positions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id   INTEGER NOT NULL REFERENCES item_groups(id) ON DELETE CASCADE,
    position   TEXT NOT NULL DEFAULT 'front',
    created    TEXT NOT NULL,
    look       BLOB NOT NULL,
    hue        BLOB NOT NULL,
    printed    INTEGER NOT NULL DEFAULT 0,
    area       REAL NOT NULL DEFAULT 0,
    image      TEXT
);
CREATE INDEX IF NOT EXISTS idx_item_positions_group ON item_positions(group_id);
"""


# -- groups and the decision -----------------------------------------------------

@dataclass
class PositionVariant:
    id: int
    group_id: int
    position: str
    look: np.ndarray
    hue: np.ndarray
    printed: bool
    area: float
    image: str | None = None


@dataclass
class Group:
    """Running sums over every item that joined, so the average is one division away."""

    id: int
    name: str | None
    n: int
    look_sum: np.ndarray
    hue_sum: np.ndarray
    printed_n: int
    area_sum: float
    area_n: int = 0             # members measured at the line -- edge items have no size
    sample: str | None = None
    positions: list[PositionVariant] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.name or f"Type {self.id}"

    @property
    def look(self) -> np.ndarray:
        return self.look_sum / (np.linalg.norm(self.look_sum) or 1.0)

    @property
    def printed(self) -> bool:
        # Any member had print to read: the group's print colour is the average
        # over those, and a blank-side member does not dilute it.
        return self.printed_n > 0

    @property
    def hue(self) -> np.ndarray:
        return self.hue_sum / self.printed_n if self.printed_n else np.zeros(HUE_BINS)

    @property
    def area(self) -> float:
        return self.area_sum / self.area_n if self.area_n else 0.0


@dataclass
class Decision:
    group: Group | None         # None: nothing matched, start a new group
    look: float = 0.0           # scores against the chosen group, or the nearest one
    colour: float | None = None  # None: one side had no print to read, so colour was no evidence
    size_ratio: float = 1.0
    nearest: Group | None = None
    reason: str = ""            # why the nearest group was not good enough


def size_ratio(area: float, group_area: float) -> float:
    """Always >= 1: how many times bigger the larger of the two is."""
    if area <= 0 or group_area <= 0:
        return 1.0
    return max(area, group_area) / min(area, group_area)


def decide(
    fp: Fingerprint,
    groups: list[Group],
    look_min: float = DEFAULT_LOOK_MIN,
    colour_min: float = DEFAULT_COLOUR_MIN,
    size_tolerance: float = DEFAULT_SIZE_TOLERANCE,
) -> Decision:
    """The group this item belongs to, or why it belongs to none of them.

    An item joins the group with the best look among those it passes *every*
    gate for. If a group has enrolled positions (front, back, side, etc.),
    an incoming item can match any of those angles.
    """
    best: Decision | None = None
    nearest: Decision | None = None
    for group in groups:
        candidates: list[Decision] = []
        if group.n > 0 or not group.positions:
            look = float(fp.look @ group.look)
            colour = colour_similarity(fp.printed, fp.hue, group.printed, group.hue)
            ratio = size_ratio(fp.area, group.area)
            reasons = []
            if look < look_min:
                reasons.append(f"look {look:.2f} < {look_min}")
            if colour is not None and colour < colour_min:
                reasons.append(f"print colour {colour:.2f} < {colour_min}")
            if size_tolerance > 0 and ratio - 1 > size_tolerance:
                reasons.append(f"size x{ratio:.2f} > x{1 + size_tolerance:.2f}")
            candidates.append(Decision(group if not reasons else None, look, colour, ratio, group,
                                       "; ".join(reasons)))
        for pos in group.positions:
            if pos.look.shape != fp.look.shape:
                continue
            pos_look = float(fp.look @ pos.look)
            pos_colour = colour_similarity(fp.printed, fp.hue, pos.printed, pos.hue)
            pos_ratio = size_ratio(fp.area, pos.area) if pos.area > 0 and fp.area > 0 else 1.0
            reasons = []
            if pos_look < look_min:
                reasons.append(f"look {pos_look:.2f} < {look_min} ({pos.position})")
            if pos_colour is not None and pos_colour < colour_min:
                reasons.append(f"print colour {pos_colour:.2f} < {colour_min} ({pos.position})")
            if size_tolerance > 0 and pos_ratio - 1 > size_tolerance:
                reasons.append(f"size x{pos_ratio:.2f} > x{1 + size_tolerance:.2f} ({pos.position})")
            candidates.append(Decision(group if not reasons else None, pos_look, pos_colour, pos_ratio, group,
                                       "; ".join(reasons)))

        if not candidates:
            continue
        group_passing = [c for c in candidates if c.group is not None]
        cand = max(group_passing, key=lambda c: c.look) if group_passing else max(candidates, key=lambda c: c.look)

        if cand.group is not None and (best is None or cand.look > best.look):
            best = cand
        if nearest is None or cand.look > nearest.look:
            nearest = cand

    if best is not None:
        return best
    if nearest is not None:
        return nearest
    return Decision(None, reason="first item")


# -- storage ---------------------------------------------------------------------

def _blob(array: np.ndarray, dtype=np.float32) -> bytes:
    return np.asarray(array, dtype=dtype).tobytes()


def _unblob(data: bytes, dtype=np.float32) -> np.ndarray:
    if len(data) == 2560 and dtype == np.float32:
        return np.frombuffer(data, dtype=np.float16).astype(np.float64)
    return np.frombuffer(data, dtype=dtype).astype(np.float64)


def parse_expected(text: str) -> dict[str, int]:
    """"Eppen MSG 25kg=40, Type 3=25" -> {"eppen msg 25kg": 40, "type 3": 25}."""
    expected: dict[str, int] = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        name, sep, number = part.rpartition("=")
        name = " ".join(name.split()).lower()
        if not sep or not name:
            raise ValueError(f"expected wants name=count pairs, got {part!r}")
        try:
            count = int(number)
        except ValueError:
            raise ValueError(f"count for {name!r} must be a whole number, got {number.strip()!r}") from None
        if count < 0:
            raise ValueError(f"count for {name!r} cannot be negative")
        if name in expected:
            raise ValueError(f"{name!r} is given twice")
        expected[name] = count
    if not expected:
        raise ValueError("expected is empty; give name=count pairs")
    return expected


@dataclass
class GroupCount:
    group: Group
    received: int = 0
    returned: int = 0
    provisional: int = 0
    at_start: int = 0           # already past the line when the recording started
    at_end: int = 0             # still on its way in when the recording stopped

    @property
    def net(self) -> int:
        return self.received - self.returned


@dataclass
class Line:
    label: str
    expected: int | None
    counted: int

    @property
    def status(self) -> str:
        if self.expected is None:
            return "NOT EXPECTED"
        if self.counted == self.expected:
            return "ok"
        return "SHORT" if self.counted < self.expected else "OVER"


class GroupStore:
    """Deliveries, groups and the items counted into them, in one SQLite file."""

    def __init__(self, db_path: str | Path = DEFAULT_DB) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path))
        self.connection.executescript(SCHEMA)
        self._migrate()
        self.connection.commit()
        self.groups: dict[int, Group] = {}
        self.reload()

    def _migrate(self) -> None:
        """Columns added after the first version. Additive only: nothing is dropped."""
        items = {r[1] for r in self.connection.execute("PRAGMA table_info(items)")}
        if "counted_by" not in items:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN counted_by TEXT NOT NULL DEFAULT 'line'")
        groups = {r[1] for r in self.connection.execute("PRAGMA table_info(item_groups)")}
        if "area_n" not in groups:
            # Every item before this was counted at the line, so all of them had a size.
            self.connection.execute(
                "ALTER TABLE item_groups ADD COLUMN area_n INTEGER NOT NULL DEFAULT 0")
            self.connection.execute("UPDATE item_groups SET area_n = n")
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS item_positions (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id   INTEGER NOT NULL REFERENCES item_groups(id) ON DELETE CASCADE,
                position   TEXT NOT NULL DEFAULT 'front',
                created    TEXT NOT NULL,
                look       BLOB NOT NULL,
                hue        BLOB NOT NULL,
                printed    INTEGER NOT NULL DEFAULT 0,
                area       REAL NOT NULL DEFAULT 0,
                image      TEXT
            )
        """)
        self.connection.execute("CREATE INDEX IF NOT EXISTS idx_item_positions_group ON item_positions(group_id)")

    def reload(self) -> None:
        self.groups = {
            row[0]: Group(row[0], row[1], row[2], _unblob(row[3]), _unblob(row[4]),
                          row[5], row[6], row[7], row[8], [])
            for row in self.connection.execute(
                "SELECT id, name, n, look_sum, hue_sum, printed_n, area_sum, area_n, sample "
                "FROM item_groups ORDER BY id")
        }
        try:
            for r in self.connection.execute(
                "SELECT id, group_id, position, look, hue, printed, area, image "
                "FROM item_positions ORDER BY id"
            ):
                gid = r[1]
                if gid in self.groups:
                    self.groups[gid].positions.append(
                        PositionVariant(r[0], gid, r[2], _unblob(r[3]), _unblob(r[4]), bool(r[5]), float(r[6]), r[7])
                    )
        except sqlite3.OperationalError:
            pass

    def add_position(self, group_id: int, position: str, fp: Fingerprint, image: str | None = None) -> PositionVariant:
        if group_id not in self.groups:
            raise ValueError(f"there is no group {group_id}")
        cursor = self.connection.execute(
            "INSERT INTO item_positions (group_id, position, created, look, hue, printed, area, image) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (group_id, position, _now(), _blob(fp.look), _blob(fp.hue), int(fp.printed), fp.area, image)
        )
        self.connection.commit()
        variant = PositionVariant(cursor.lastrowid, group_id, position, fp.look, fp.hue, fp.printed, fp.area, image)
        self.groups[group_id].positions.append(variant)
        return variant

    def enrol_tag(self, tag: str, positions: list[tuple[str, Fingerprint, str | None]]) -> Group:
        """Enrol a product tag with multiple position variants (front, back, side, etc.)."""
        name = " ".join(tag.split())
        if not name:
            raise ValueError("Tag name cannot be empty")
        group = next((g for g in self.groups.values() if g.name and g.name.lower() == name.lower()), None)
        first_img = positions[0][2] if positions else None
        first_fp = positions[0][1] if positions else None
        if group is None:
            init_look = first_fp.look if first_fp else np.zeros(1280, dtype=np.float32)
            init_hue = first_fp.hue if first_fp else np.zeros(HUE_BINS, dtype=np.float32)
            cursor = self.connection.execute(
                "INSERT INTO item_groups (name, created, n, look_sum, hue_sum, printed_n, area_sum, area_n, sample) "
                "VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?)",
                (name, _now(), _blob(init_look), _blob(init_hue),
                 int(first_fp.printed) if first_fp else 0,
                 first_fp.area if first_fp else 0.0,
                 1 if first_fp and first_fp.area > 0 else 0,
                 first_img)
            )
            self.connection.commit()
            gid = cursor.lastrowid
            group = Group(gid, name, 0, init_look, init_hue,
                          int(first_fp.printed) if first_fp else 0,
                          first_fp.area if first_fp else 0.0,
                          1 if first_fp and first_fp.area > 0 else 0,
                          first_img, [])
            self.groups[gid] = group
        elif first_img and not group.sample:
            self.connection.execute("UPDATE item_groups SET sample = ? WHERE id = ?", (first_img, group.id))
            self.connection.commit()
            group.sample = first_img

        for pos_name, fp, img_path in positions:
            self.add_position(group.id, pos_name, fp, img_path)

        return group

    def delete_position(self, position_id: int) -> bool:
        row = self.connection.execute("SELECT group_id FROM item_positions WHERE id = ?", (position_id,)).fetchone()
        if not row:
            return False
        gid = row[0]
        self.connection.execute("DELETE FROM item_positions WHERE id = ?", (position_id,))
        self.connection.commit()
        if gid in self.groups:
            self.groups[gid].positions = [p for p in self.groups[gid].positions if p.id != position_id]
        return True

    # deliveries -- resuming one by (ref, camera) keeps a restart mid-unload from
    # splitting one truck across two rows, each of which would look short.

    def start_delivery(self, ref: str, camera_id: str,
                       expected: dict[str, int] | None = None) -> tuple[int, bool]:
        row = self.connection.execute(
            "SELECT id FROM deliveries WHERE ref = ? AND camera_id = ?", (ref, camera_id)).fetchone()
        encoded = json.dumps(expected) if expected else None
        if row is not None:
            if encoded is not None:
                self.connection.execute("UPDATE deliveries SET ended = NULL, expected = ? "
                                        "WHERE id = ?", (encoded, row[0]))
            else:
                self.connection.execute("UPDATE deliveries SET ended = NULL WHERE id = ?", (row[0],))
            self.connection.commit()
            return row[0], True
        cursor = self.connection.execute(
            "INSERT INTO deliveries (ref, camera_id, started, expected) VALUES (?, ?, ?, ?)",
            (ref, camera_id, _now(), encoded))
        self.connection.commit()
        return cursor.lastrowid, False

    def end_delivery(self, delivery_id: int) -> None:
        self.connection.execute("UPDATE deliveries SET ended = ? WHERE id = ?", (_now(), delivery_id))
        self.connection.commit()

    def expected(self, delivery_id: int) -> dict[str, int] | None:
        row = self.connection.execute(
            "SELECT expected FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def deliveries(self, ref: str | None = None, limit: int = 10) -> list[tuple]:
        if ref is not None:
            return self.connection.execute(
                "SELECT id, ref, camera_id, started, ended FROM deliveries WHERE ref = ? "
                "ORDER BY id", (ref,)).fetchall()
        return self.connection.execute(
            "SELECT id, ref, camera_id, started, ended FROM deliveries ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()

    # items

    def add_item(self, delivery_id: int, fp: Fingerprint, decision: Decision, *,
                 track_id: int, direction: str, camera_id: str, provisional: bool = False,
                 image: str | None = None, counted_by: str = "line") -> Group:
        """Write one counted item into its group -- a new one if nothing matched."""
        group = decision.group
        if group is None:
            cursor = self.connection.execute(
                "INSERT INTO item_groups (created, look_sum, hue_sum, sample) VALUES (?, ?, ?, ?)",
                (_now(), _blob(np.zeros_like(fp.look)), _blob(np.zeros(HUE_BINS)), image))
            group = Group(cursor.lastrowid, None, 0, np.zeros_like(fp.look),
                          np.zeros(HUE_BINS), 0, 0.0, 0, image)
            self.groups[group.id] = group
        group.n += 1
        group.look_sum = group.look_sum + fp.look
        if fp.printed:
            group.printed_n += 1
            group.hue_sum = group.hue_sum + fp.hue
        if fp.area > 0:
            group.area_sum += fp.area
            group.area_n += 1
        self.connection.execute(
            "UPDATE item_groups SET n = ?, look_sum = ?, hue_sum = ?, printed_n = ?, area_sum = ?, "
            "area_n = ? WHERE id = ?",
            (group.n, _blob(group.look_sum), _blob(group.hue_sum), group.printed_n,
             group.area_sum, group.area_n, group.id))
        self.connection.execute(
            "INSERT INTO items (delivery_id, group_id, ts, camera_id, track_id, direction, "
            "                   provisional, look_score, colour_score, size_ratio, area, printed, "
            "                   look, hue, image, event_uuid, counted_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (delivery_id, group.id, _now(), camera_id, track_id, direction, int(provisional),
             round(decision.look, 4),
             None if decision.colour is None else round(decision.colour, 4),
             round(decision.size_ratio, 4),
             fp.area, int(fp.printed), _blob(fp.look, np.float16), _blob(fp.hue), image,
             str(uuid.uuid4()), counted_by))
        self.connection.commit()
        return group

    def counts(self, delivery_id: int | None = None) -> list[GroupCount]:
        """Per group: received, returned, provisional -- for one delivery, or all of them."""
        where, params = ("WHERE delivery_id = ?", (delivery_id,)) if delivery_id else ("", ())
        counts: dict[int, GroupCount] = {}
        for group_id, direction, counted_by, count, provisional in self.connection.execute(
                f"SELECT group_id, direction, counted_by, COUNT(*), SUM(provisional) FROM items "
                f"{where} GROUP BY group_id, direction, counted_by", params):
            if group_id not in self.groups:
                self.reload()
            if group_id not in self.groups:
                self.groups[group_id] = Group(group_id, f"Type {group_id}", 0, np.zeros(32), np.zeros(16), 0, 0.0, 0, None, [])
            entry = counts.setdefault(group_id, GroupCount(self.groups[group_id]))
            if direction == "in":
                entry.received += count
            else:
                entry.returned += count
            entry.provisional += provisional or 0
            if counted_by == "start":
                entry.at_start += count
            elif counted_by == "end":
                entry.at_end += count
        return sorted(counts.values(), key=lambda c: (-c.net, c.group.id))

    def pictures(self, group_id: int, delivery_id: int | None = None, limit: int = 6) -> list[str]:
        clause = " AND delivery_id = ?" if delivery_id else ""
        params = (group_id, delivery_id) if delivery_id else (group_id,)
        return [r[0] for r in self.connection.execute(
            f"SELECT image FROM items WHERE group_id = ? AND image IS NOT NULL{clause} "
            f"ORDER BY id LIMIT {int(limit)}", params)]

    # naming and merging -- what a person does after looking at the pictures

    def name(self, group_id: int, name: str) -> Group:
        if group_id not in self.groups:
            raise ValueError(f"there is no group {group_id}")
        name = " ".join(name.split())
        clash = next((g for g in self.groups.values()
                      if g.name and g.name.lower() == name.lower() and g.id != group_id), None)
        if clash is not None:
            raise ValueError(f"group {clash.id} is already called {clash.name!r} -- if they are "
                             f"the same product, merge them: merge {group_id} --into {clash.id}")
        self.connection.execute("UPDATE item_groups SET name = ? WHERE id = ?", (name, group_id))
        self.connection.commit()
        self.groups[group_id].name = name
        return self.groups[group_id]

    def merge(self, source_id: int, target_id: int) -> Group:
        """Fold one group into another: its items, its sums, and its name if the target has none."""
        if source_id == target_id:
            raise ValueError("a group cannot be merged into itself")
        for gid in (source_id, target_id):
            if gid not in self.groups:
                raise ValueError(f"there is no group {gid}")
        source, target = self.groups[source_id], self.groups[target_id]
        target.n += source.n
        target.look_sum = target.look_sum + source.look_sum
        target.hue_sum = target.hue_sum + source.hue_sum
        target.printed_n += source.printed_n
        target.area_sum += source.area_sum
        target.area_n += source.area_n
        name = target.name or source.name
        self.connection.execute("UPDATE items SET group_id = ? WHERE group_id = ?", (target_id, source_id))
        self.connection.execute("UPDATE item_positions SET group_id = ? WHERE group_id = ?", (target_id, source_id))
        target.positions.extend(source.positions)
        self.connection.execute("DELETE FROM item_groups WHERE id = ?", (source_id,))
        self.connection.execute(
            "UPDATE item_groups SET name = ?, n = ?, look_sum = ?, hue_sum = ?, printed_n = ?, "
            "area_sum = ?, area_n = ? WHERE id = ?",
            (name, target.n, _blob(target.look_sum), _blob(target.hue_sum), target.printed_n,
             target.area_sum, target.area_n, target_id))
        self.connection.commit()
        target.name = name
        del self.groups[source_id]
        return target

    def close(self) -> None:
        self.connection.close()


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def reconcile(counts: list[GroupCount], expected: dict[str, int] | None) -> list[Line]:
    """Counted against expected, matched by group label (its name, or "Type N")."""
    counted: dict[str, int] = {}
    labels: dict[str, str] = {}
    for count in counts:
        key = count.group.label.lower()
        counted[key] = counted.get(key, 0) + count.net
        labels[key] = count.group.label
    keys = list(dict.fromkeys([*(expected or {}), *counted]))
    return [Line(labels.get(k, k), None if expected is None else expected.get(k),
                 counted.get(k, 0)) for k in keys]


def format_counts(counts: list[GroupCount], expected: dict[str, int] | None,
                  indent: str = "  ") -> list[str]:
    if not counts and not expected:
        return [f"{indent}nothing counted"]
    lines = []
    extras = {c.group.label.lower(): c for c in counts}
    rows = reconcile(counts, expected)
    # The whole delivery on one line: how many came off the belt in all is the
    # first thing asked, before which type each was.
    total = Line("Total", None if expected is None else sum(expected.values()),
                 sum(row.counted for row in rows))
    width = max(len(row.label) for row in [*rows, total])
    # Anything going OUT -- a both-ways belt, or one sack taken back -- shows
    # every row as IN / OUT / NET, so the two directions are read side by side.
    both = any(c.returned for c in counts)
    ins, outs = sum(c.received for c in counts), sum(c.returned for c in counts)
    for row in [*rows, total]:
        count = None if row is total else extras.get(row.label.lower())
        notes = []
        if count is not None and count.returned and not both:
            notes.append(f"{count.returned} came back off the belt")
        if count is not None and count.provisional:
            notes.append(f"{count.provisional} direction inferred")
        if count is not None and count.at_start:
            notes.append(f"{count.at_start} already past the line when recording started")
        if count is not None and count.at_end:
            notes.append(f"{count.at_end} still on the belt when recording stopped")
        note = f"   ({'; '.join(notes)})" if notes else ""
        if both:
            got_in, got_out = (ins, outs) if row is total else (
                (count.received, count.returned) if count is not None else (0, 0))
            want = ("" if expected is None else
                    f"   expected {'-' if row.expected is None else row.expected:>4}   {row.status}")
            lines.append(f"{indent}{row.label:<{width}}  IN {got_in:>4}   OUT {got_out:>4}   "
                         f"NET {row.counted:>4}{want}{note}")
        elif expected is None:
            lines.append(f"{indent}{row.label:<{width}}  {row.counted:>4}{note}")
        else:
            want = "-" if row.expected is None else str(row.expected)
            diff = ("" if row.expected is None or row.counted == row.expected
                    else f"  {row.counted - row.expected:+d}")
            lines.append(f"{indent}{row.label:<{width}}  counted {row.counted:>4}   expected "
                         f"{want:>4}   {row.status}{diff}{note}")
    return lines


def contact_sheet(store: GroupStore, counts: list[GroupCount], path: str | Path,
                  delivery_id: int | None = None, per_row: int = 6, height: int = 140) -> Path | None:
    """One row per group, a few of its pictures -- what a person looks at before naming."""
    rows = []
    for count in counts:
        tiles = []
        for picture in store.pictures(count.group.id, delivery_id, per_row):
            image = media_store.imread(picture)
            if image is None:
                continue
            scale = height / image.shape[0]
            tiles.append(cv2.resize(image, (max(1, int(image.shape[1] * scale)), height)))
        label = np.full((height, 220, 3), 32, np.uint8)
        cv2.putText(label, f"#{count.group.id}", (8, 34), FONT, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(label, count.group.label[:18], (8, 70), FONT, 0.55, (0, 220, 255), 1, cv2.LINE_AA)
        cv2.putText(label, f"count {count.net}", (8, 104), FONT, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        rows.append(np.hstack([label, *tiles]) if tiles else label)
    if not rows:
        return None
    width = max(r.shape[1] for r in rows)
    sheet = np.vstack([cv2.copyMakeBorder(r, 0, 4, 0, width - r.shape[1], cv2.BORDER_CONSTANT)
                       for r in rows])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    media_store.imwrite(str(path), sheet)
    return path


def counted_sheet(pictures: list[Path], path: str | Path, per_row: int = 8, height: int = 360,
                  most: int = 96) -> Path | None:
    """Every count's picture in order (the last `most`): the total, checkable by eye."""
    tiles = []
    for picture in list(dict.fromkeys(pictures))[-most:]:
        image = media_store.imread(str(picture))
        if image is None:
            continue
        scale = height / image.shape[0]
        tiles.append(cv2.copyMakeBorder(
            cv2.resize(image, (max(1, int(image.shape[1] * scale)), height)),
            2, 2, 2, 2, cv2.BORDER_CONSTANT))
    if not tiles:
        return None
    rows = [np.hstack(tiles[i: i + per_row]) for i in range(0, len(tiles), per_row)]
    width = max(r.shape[1] for r in rows)
    sheet = np.vstack([cv2.copyMakeBorder(r, 0, 0, 0, width - r.shape[1], cv2.BORDER_CONSTANT)
                       for r in rows])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    media_store.imwrite(str(path), sheet)
    return path


# -- detectors -------------------------------------------------------------------

class BrightItemDetector:
    """Trial stand-in: anything bright or colourful on the belt is an item.

    For trying item_groups on a clip before a trained detector exists. Looking
    at the whole picture, it lost most of the count on the first belt clips: a
    lit wall is as bright as a sack, so wall and sacks joined into one box that
    drifted back and forth over the line, and the belt's metal cleats were
    counted as items. So it first learns where the belt is (`learn`, fed the
    opening seconds of the recording) and from then on looks only there:

      * **The belt is what keeps moving the same way.** Optical flow summed over
        the learning frames is as long as its parts only where every frame moves
        the same direction -- the belt and what rides it. A hand-held camera's
        shake, a worker and flicker go back and forth and cancel. Measured on
        both clips: this coherence is 0.98-0.99 on the belt, 0.34-0.46 off it.
        "How much changed" was tried first and failed on the hand-held clip,
        where shake made most of the picture change.
      * **Bright nearly all the time is a wall or a lamp**, never an item: one
        passing covers any one spot only for a moment. Sacks hanging over the
        belt's edge put a strip of lit wall inside the belt; this keeps it out.
      * **"Bright" is set against the belt's own brightness.** On the 22 Oct
        clip the belt's median is V 107, its dust patches reach ~180 and a white
        sack 200+, so a fixed 150 counted dust that rides the belt like an item.

    Until the belt is learned -- or if it never moves while learning -- this
    looks at the whole picture, as it always did. Learned or not, two touching
    items are one bright blob and count as one; only a trained detector, which
    learns where one sack ends, separates them.
    """

    # Everything learned and found at this width: kernel sizes, flow speeds and
    # thresholds then mean the same at any camera resolution, and it is faster.
    WORK_WIDTH = 480
    LEARN_FRAMES = 150          # a try at finding the belt every ~5 s at 30 fps
    LEARN_MAX_FRAMES = 600      # then give up: the belt is not moving, or has no texture
    COHERENCE_MIN = 0.7
    SPEED_MIN = 0.15            # px/frame at half the working width: below it is noise
    BELT_MIN_FRACTION = 0.02    # of the picture, for the moving region to be a belt
    STATIC_LIT_FRACTION = 0.8   # lit in this share of the samples: a wall, not an item
    # V above the belt's median that counts as white. Measured on both clips:
    # 70-90 counted the same; 60 let dust through on 22 Oct (5 of 7 counted,
    # against 6); 100 cut the shadow between two touching sacks there (all 7)
    # but split one shaded sack in two on 13 Oct (8 of 7). Lower merges more,
    # higher splits more; the middle of the steady range.
    WHITE_ABOVE_BELT = 80
    WHITE_V_RANGE = (150, 230)
    # Closing that fills a sack's own print and folds without bridging the gap
    # to the next one. Measured: 5 and 7 counted 6 of 7 (22 Oct) and 7 of 7
    # (13 Oct); 11 and 15, the whole-picture value, dropped one on each.
    CLOSE_SIZE = 7

    def __init__(self, min_area_fraction: float = 0.006,
                 aspect_range: tuple[float, float] = (0.3, 2.5)) -> None:
        self.min_area_fraction = min_area_fraction
        self.aspect_range = aspect_range
        self.belt: np.ndarray | None = None       # mask at the working size, once learned
        self.outline: np.ndarray | None = None    # the belt's polygon, in frame pixels
        self.direction: np.ndarray | None = None  # unit vector, the way the belt runs in the picture
        self.white_v = self.WHITE_V_RANGE[0]
        self.gave_up = False
        self._scale = 1.0
        self._previous: np.ndarray | None = None
        self._flow: np.ndarray | None = None
        self._speed: np.ndarray | None = None
        self._pairs = 0
        self._seen = 0
        self._samples: deque = deque(maxlen=30)   # (saturation, value), every 5th frame

    @property
    def ready(self) -> bool:
        return self.belt is not None

    @property
    def belt_fraction(self) -> float:
        return 0.0 if self.belt is None else float(np.count_nonzero(self.belt)) / self.belt.size

    def learn(self, frame: np.ndarray) -> bool:
        """One more frame towards finding the belt. True once learning is over."""
        if self.ready or self.gave_up:
            return True
        small = self._small(frame)
        grey = cv2.cvtColor(cv2.resize(small, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA),
                            cv2.COLOR_BGR2GRAY)
        if self._previous is not None and self._previous.shape == grey.shape:
            flow = cv2.calcOpticalFlowFarneback(self._previous, grey, None, 0.5, 3, 15, 3, 5, 1.2, 0)
            speed = np.linalg.norm(flow, axis=2)
            if self._flow is None:
                self._flow, self._speed = flow, speed
            else:
                self._flow += flow
                self._speed += speed
            self._pairs += 1
        self._previous = grey
        if self._seen % 5 == 0:
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            self._samples.append((hsv[..., 1].copy(), hsv[..., 2].copy()))
        self._seen += 1
        if self._pairs and self._pairs % self.LEARN_FRAMES == 0:
            self._find_belt()
        if not self.ready and self._seen >= self.LEARN_MAX_FRAMES:
            self.gave_up = True
        return self.ready or self.gave_up

    def stop_learning(self) -> None:
        """No more frames to learn from (a clip shorter than LEARN_FRAMES): decide now."""
        if not (self.ready or self.gave_up) and self._pairs >= 30:
            self._find_belt()
        self.gave_up = not self.ready

    def _find_belt(self) -> None:
        coherence = np.linalg.norm(self._flow, axis=2) / np.maximum(self._speed, 1e-6)
        moving = (coherence > self.COHERENCE_MIN) & (self._speed / self._pairs > self.SPEED_MIN)
        moving = cv2.morphologyEx(moving.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        count, labels, stats, _ = cv2.connectedComponentsWithStats(moving)
        if count < 2:
            return
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        if stats[largest, cv2.CC_STAT_AREA] < self.BELT_MIN_FRACTION * moving.size:
            return
        flow = self._flow[labels == largest].mean(axis=0)
        self.direction = flow / max(float(np.linalg.norm(flow)), 1e-6)
        height, width = self._samples[-1][0].shape
        region = cv2.resize((labels == largest).astype(np.uint8) * 255, (width, height),
                            interpolation=cv2.INTER_NEAREST)
        contour = max(cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0],
                      key=cv2.contourArea)
        # The hull, not the region itself: a sack standing still while the
        # belt was learned leaves a hole in the motion that is still belt.
        hull = cv2.convexHull(contour)
        belt = np.zeros((height, width), np.uint8)
        cv2.fillPoly(belt, [hull], 255)
        saturation = np.stack([s for s, _ in self._samples])
        value = np.stack([v for _, v in self._samples])
        self.white_v = int(np.clip(np.median(value[:, belt > 0]) + self.WHITE_ABOVE_BELT,
                                   *self.WHITE_V_RANGE))
        lit = self._lit(saturation, value).mean(axis=0) > self.STATIC_LIT_FRACTION
        static = cv2.dilate(lit.astype(np.uint8) * 255, np.ones((9, 9), np.uint8))
        self.belt = belt & ~static
        self.outline = (hull.reshape(-1, 2) * self._scale).astype(np.int32)
        self._flow = self._speed = self._previous = None
        self._samples.clear()

    def _small(self, frame: np.ndarray) -> np.ndarray:
        height, width = frame.shape[:2]
        self._scale = width / min(width, self.WORK_WIDTH)
        if self._scale == 1.0:
            return frame
        return cv2.resize(frame, (round(width / self._scale), round(height / self._scale)),
                          interpolation=cv2.INTER_AREA)

    def _lit(self, saturation: np.ndarray, value: np.ndarray) -> np.ndarray:
        return (value >= self.white_v) | ((saturation > 80) & (value > 80))

    def detect(self, frame: np.ndarray, roi=None) -> list[Detection]:
        small = self._small(frame) if self.ready else None
        if small is None or small.shape[:2] != self.belt.shape:
            return self._detect_anywhere(frame, roi)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        mask = (self._lit(hsv[..., 1], hsv[..., 2]) * 255).astype(np.uint8) & self.belt
        if roi is not None:
            rx, ry, rw, rh = (round(v / self._scale) for v in roi)
            keep = np.zeros_like(mask)
            keep[ry: ry + rh, rx: rx + rw] = 255
            mask &= keep
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        size = self.CLOSE_SIZE
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
        min_area = self.min_area_fraction * mask.size
        low, high = self.aspect_range
        found = []
        for contour in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(contour)
            if cv2.contourArea(contour) >= min_area and low <= w / h <= high:
                s = self._scale
                found.append(Detection(box=(round(x * s), round(y * s), round(w * s), round(h * s)),
                                       score=0.9))
        return found

    def _detect_anywhere(self, frame: np.ndarray, roi=None) -> list[Detection]:
        rx, ry = 0, 0
        region = frame
        if roi is not None:
            rx, ry, rw, rh = roi
            region = frame[ry: ry + rh, rx: rx + rw]
        hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
        sat, val = hsv[..., 1], hsv[..., 2]
        mask = (((val >= 150) | ((sat > 80) & (val > 80))) * 255).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        min_area = self.min_area_fraction * frame.shape[0] * frame.shape[1]
        low, high = self.aspect_range
        found = []
        for contour in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(contour)
            if cv2.contourArea(contour) >= min_area and low <= w / h <= high:
                found.append(Detection(box=(x + rx, y + ry, w, h), score=0.9))
        return found


# -- the stage -------------------------------------------------------------------

class ItemStage:
    """Detect, track, fingerprint, group -- and count every item the recording shows.

    **Counted** -- each item once, by whichever of these applies first:

      * ``line``  it crossed the line. The normal case, and the most robust: a
        track that breaks and re-forms mid-belt cannot be counted twice,
        because only one of its pieces crosses.
      * ``start`` it was already at or past the line when the recording began,
        so it arrived before anyone pressed record.
      * ``end``   it was still before the line when the recording stopped, on
        its way in.

    **Not counted, but reported** -- an item tracked mid-recording that left
    without crossing: lifted off the belt, or one item tracked twice after a
    hand hid it. Counting those would double-count every sack a worker's arm
    passes over, so they are only reported (`uncounted`), never added.

    **Not counted at all** -- going back over the line before ever coming in
    (`ignored_back`). The belt runs one way, so nothing can leave that never
    arrived: that is a box jumping backwards, which is what a sack put down
    touching the one ahead does -- their joined box's centre falls back over
    the line as the two come apart. Counted, it cancelled the sack's real
    crossing a moment later: with the line near where sacks are loaded on the
    22 Oct clip, 5 of 7 were counted that way, and 7 of 7 with it ignored, at
    every line height from 0.45 to 0.65. An item that came in and then went
    back out still counts out.

    **Both ways** (`both_ways=True`, `--both-ways`) is for a belt that carries
    sacks in at one time and out at another -- unloading a truck, then loading
    one. Every crossing counts in its own direction, IN or OUT, and the line's
    arrow alone says which is which. Two of the one-way rules change with it:

      * An item going OUT that never came IN is counted -- but only if it was
        first seen beyond the band on the IN side, i.e. it came down the belt
        from the far side. The touching-sacks jump above starts at the line, so
        it is still ignored; a sack carried out from the far end is not.
      * Nothing is counted at the edges of the recording (``start``/``end``):
        an item that never crossed has no direction to count it in. It is
        reported as uncounted instead.

    All of it assumes a **fixed camera**. A camera that moves sees the same item
    twice from two places, and identical items cannot be told apart by how they
    look -- which is the whole premise of counting them as identical.
    """

    # An item first seen within this long of the recording starting was already
    # on the belt when recording began, not one that arrived during it.
    START_WINDOW_SECONDS = 1.0

    # An item counted at the edge of a recording must have travelled at least
    # this many times its own box diagonal while it was tracked. Crossing the
    # line proves an item moved; the edges have no line, and on the first belt
    # clip they counted a lit wall at the frame edge as an item -- twice. Things
    # on a running belt move and walls do not.
    #
    # Measured on that clip: a sack a worker was still setting down in the last
    # second travelled 0.15, so 0.25 dropped it. The wall "travelled" 0.23 --
    # but only because that clip was filmed on a handheld phone; from a fixed
    # camera a wall moves by box jitter alone. 0.10 keeps the just-placed sack
    # and needs the camera to be fixed to reject the wall, which every count
    # here needs anyway.
    EDGE_MIN_TRAVEL = 0.10

    def __init__(self, detector, model, line: CountingLine, store: GroupStore, delivery_id: int,
                 camera_id: str = DEFAULT_CAMERA_ID, *, anchor: str = "centroid",
                 min_hits: int = DEFAULT_MIN_HITS, min_side_dwell: int = DEFAULT_MIN_SIDE_DWELL,
                 roi=None, picture_dir: str | Path | None = None,
                 look_min: float = DEFAULT_LOOK_MIN, colour_min: float = DEFAULT_COLOUR_MIN,
                 size_tolerance: float = DEFAULT_SIZE_TOLERANCE, verbose: bool = True,
                 both_ways: bool = False) -> None:
        self.detector, self.model, self.line = detector, model, line
        self.store, self.delivery_id, self.camera_id = store, delivery_id, camera_id
        self.anchor, self.roi, self.min_hits = anchor, roi, min_hits
        self.look_min, self.colour_min, self.size_tolerance = look_min, colour_min, size_tolerance
        self.verbose, self.both_ways = verbose, both_ways
        self.picture_dir = Path(picture_dir) if picture_dir else None
        if self.picture_dir is not None:
            self.picture_dir.mkdir(parents=True, exist_ok=True)

        self.tracker = MultiObjectTracker()
        self.counter = CrossingCounter(line, min_hits=min_hits, min_side_dwell=min_side_dwell,
                                       anchor=anchor)
        self.roi_px = None
        self.frame_shape = None
        self.tracks: list = []
        self.detect_times: deque[float] = deque(maxlen=30)
        # The largest crop each live track has offered: the one fingerprinted
        # and kept as the item's picture. Bigger shows more of the print.
        self.best_crops: dict[int, np.ndarray] = {}
        self.track_groups: dict[int, Group] = {}
        self.decisions: list[tuple[int, Decision]] = []

        self.started_at: float | None = None
        self.first_seen: dict[int, float] = {}
        self.first_side: dict[int, float] = {}      # signed distance to the line, first sighting
        self.hits: dict[int, int] = {}
        self.first_point: dict[int, np.ndarray] = {}
        self.travel: dict[int, float] = {}          # distance moved, in box diagonals
        self.counted: set[int] = set()
        self.uncounted = 0
        self.ignored_still = 0                      # tracked, never moved: not an item on the belt
        self.ignored_back = 0                       # went back over the line before coming in
        self.count_pictures: list[Path] = []        # the picture of each count, in order
        self._frame: np.ndarray | None = None

    # -- per frame ----------------------------------------------------------

    def track(self, frame: np.ndarray, now: float) -> list:
        if self.started_at is None:
            self.started_at = now
        self.frame_shape = frame.shape
        self._frame = frame
        if self.roi is not None and self.roi_px is None:
            height, width = frame.shape[:2]
            rx, ry, rw, rh = self.roi
            self.roi_px = (int(rx * width), int(ry * height), int(rw * width), int(rh * height))
        started = time.perf_counter()
        detections = self.detector.detect(frame, roi=self.roi_px)
        self.detect_times.append(time.perf_counter() - started)
        self.tracks = self.tracker.update(detections, now=now)
        for track in self.tracks:
            tid = track.track_id
            point = self._anchor(track)
            if tid not in self.first_seen:
                self.first_seen[tid] = now
                self.first_side[tid] = self._distance(track)
                self.first_point[tid] = point
            self.hits[tid] = track.hits
            x1, y1, x2, y2 = track.smooth_box
            diagonal = float(np.hypot(x2 - x1, y2 - y1)) or 1.0
            self.travel[tid] = float(np.linalg.norm(point - self.first_point[tid])) / diagonal
            x1, y1, x2, y2 = (int(v) for v in track.box)
            crop = frame[max(y1, 0):y2, max(x1, 0):x2]
            held = self.best_crops.get(tid)
            if crop.size and (held is None or crop.size > held.size):
                self.best_crops[tid] = crop.copy()
        return self.tracks

    def cross(self, frame_shape, now: float) -> list:
        recorded = []
        by_id = {t.track_id: t for t in self.tracks}
        for crossing in self.counter.update(self.tracks, frame_shape, now):
            track = by_id.get(crossing.track_id)
            if track is None:
                continue
            if (crossing.direction == "out" and crossing.track_id not in self.counted
                    and not (self.both_ways and self._came_from_far_side(crossing.track_id))):
                self.ignored_back += 1              # see "Not counted at all" above
                continue
            x1, y1, x2, y2 = track.smooth_box
            group = self._count(crossing.track_id, crossing.direction, "line",
                                area=(x2 - x1) * (y2 - y1), provisional=crossing.provisional)
            if group is not None:
                recorded.append((crossing, group))

        # Tracks the tracker has let go of: an item that left the view.
        live = {t.track_id for t in self.tracker.tracks}
        for tid in [k for k in self.first_seen if k not in live]:
            if tid not in self.counted and self.hits.get(tid, 0) >= self.min_hits:
                if not self._moved(tid):
                    self.ignored_still += 1
                elif self._was_there_at_start(tid) and not self.both_ways:
                    self._count(tid, "in", "start")
                else:
                    self.uncounted += 1
                    if self.verbose:
                        print(f"[{time.strftime('%H:%M:%S')}] item #{tid:<4} left the belt "
                              f"without crossing the line -- not counted")
            self._forget(tid)
        return recorded

    def finish(self, now: float) -> int:
        """The recording has stopped: count what is still on its way in. Returns how many."""
        added = 0
        for track in self.tracker.active:
            tid = track.track_id
            if tid in self.counted or self.hits.get(tid, 0) < self.min_hits:
                continue
            if not self._moved(tid):
                self.ignored_still += 1
                continue
            if self.both_ways:
                self.uncounted += 1             # never crossed: no direction to count it in
                continue
            if self._was_there_at_start(tid):
                how = "start"
            elif self._distance(track) <= self._half_band():
                how = "end"                     # before the line, or on it
            else:
                # Past the line yet never counted: a piece of an item that was
                # already counted when it crossed, re-found after the line.
                self.uncounted += 1
                continue
            if self._count(tid, "in", how) is not None:
                added += 1
        return added

    # -- helpers ------------------------------------------------------------

    def _anchor(self, track) -> np.ndarray:
        return track.smooth_feet if self.anchor == "feet" else track.smooth_centroid

    def _distance(self, track) -> float:
        """Signed distance of the track's anchor to the line: positive is past it."""
        return self.line.signed_distance(self._anchor(track), self.frame_shape)

    def _moved(self, tid: int) -> bool:
        return self.travel.get(tid, 0.0) >= self.EDGE_MIN_TRAVEL

    def _half_band(self) -> float:
        return self.line.geometry(self.frame_shape)[2]

    def _was_there_at_start(self, tid: int) -> bool:
        """On the belt when recording began, and already at or past the line."""
        return (self.first_seen.get(tid, float("inf")) - self.started_at <= self.START_WINDOW_SECONDS
                and self.first_side.get(tid, -np.inf) >= -self._half_band())

    def _came_from_far_side(self, tid: int) -> bool:
        """First seen beyond the band on the IN side: carried down the belt towards OUT.

        Measured on the 24 Oct belt recording played backwards (every sack going
        OUT): real sacks were first seen 1.5-7.3 half-bands out; the tracks first
        seen inside the band were hands and pieces of a carton, 4 of 6. The edge
        of the band splits them; twice it, tried first, lost a real carton.
        """
        return self.first_side.get(tid, -np.inf) > self._half_band()

    def _forget(self, tid: int) -> None:
        for table in (self.best_crops, self.track_groups, self.first_seen, self.first_side,
                      self.hits, self.first_point, self.travel):
            table.pop(tid, None)

    def _count(self, tid: int, direction: str, how: str, area: float = 0.0,
               provisional: bool = False) -> Group | None:
        """Fingerprint one item, put it in its group, write it down.

        `area` is 0 for an item counted at the edge of the recording: its size
        was not measured at the line, so it is not compared on size and does
        not move its group's typical size.
        """
        crop = self.best_crops.get(tid)
        if crop is None:
            return None
        fp = fingerprint(crop, area, self.model)
        # A track that crosses twice (back, then forward again) is one item: it
        # keeps the group it was first given.
        known = self.track_groups.get(tid)
        decision = (Decision(known, float(fp.look @ known.look)) if known is not None else
                    decide(fp, list(self.store.groups.values()),
                           self.look_min, self.colour_min, self.size_tolerance))
        image = None
        if self.picture_dir is not None:
            image = str(self.picture_dir / f"{uuid.uuid4().hex[:12]}.jpg")
            media_store.imwrite(image, crop)
        new = decision.group is None
        group = self.store.add_item(
            self.delivery_id, fp, decision, track_id=tid, direction=direction,
            camera_id=self.camera_id, provisional=provisional, image=image, counted_by=how)
        self.track_groups[tid] = group
        self.counted.add(tid)
        self.decisions.append((group.id, decision))
        counts = self.store.counts(self.delivery_id)
        total = sum(count.net for count in counts)
        ins, outs = sum(c.received for c in counts), sum(c.returned for c in counts)
        self._save_count_picture(tid, total, direction, ins, outs)
        if self.verbose:
            why = (f"new group -- nearest {decision.nearest.label}: {decision.reason}"
                   if new and decision.nearest is not None else
                   "new group" if new else
                   f"look {decision.look:.2f}  colour "
                   f"{'n/a' if decision.colour is None else f'{decision.colour:.2f}'}  "
                   + ("size n/a" if area <= 0 else f"size x{decision.size_ratio:.2f}"))
            flag = {"start": "  [past the line at start]", "end": "  [on the belt at end]"}.get(how, "")
            if provisional:
                flag += "  [provisional]"
            # The running count first: what someone watching the belt wants to
            # read is "that was the 12th", before which type it was.
            running = f"IN {ins:<4} OUT {outs:<4}" if self.both_ways else f"count {total:<4}"
            print(f"[{time.strftime('%H:%M:%S')}] {running} item #{tid:<4} "
                  f"{direction.upper():<3} -> {group.label:<12} ({why}){flag}")
        return group

    def _save_count_picture(self, tid: int, total: int, direction: str,
                            ins: int = 0, outs: int = 0) -> None:
        """The whole picture as an item is counted, its box drawn and numbered.

        The item's own picture (above) is a crop, chosen for fingerprinting; this
        one shows what was counted where, so "was that one sack or two?" is
        settled by looking.
        """
        if self.picture_dir is None or self._frame is None:
            return
        picture = self._frame.copy()
        box = next((t.box for t in self.tracker.tracks if t.track_id == tid), None)
        if box is not None:
            x1, y1, x2, y2 = (int(v) for v in box)
            cv2.rectangle(picture, (x1, y1), (x2, y2), (0, 255, 0), 3)
        draw_counting_line(picture, self.line)
        if self.both_ways:
            label = f"{direction.upper()}   IN {ins}  OUT {outs}"
            name = f"{direction}-{ins if direction == 'in' else outs:04d}.jpg"
        else:
            label = f"count {total}" + ("" if direction == "in" else "  (one went back)")
            name = (f"count-{total:04d}.jpg" if direction == "in" else
                    f"back-{len(self.count_pictures):04d}.jpg")
        size = max(0.8, picture.shape[0] / 600)     # still readable shrunk onto the sheet
        for colour, thickness in (((0, 0, 0), 4), ((255, 255, 255), 1)):
            cv2.putText(picture, label, (10, int(40 * size)), FONT, size, colour,
                        max(2, int(thickness * size * 1.5)), cv2.LINE_AA)
        path = self.picture_dir / name
        media_store.imwrite(str(path), picture)
        self.count_pictures.append(path)

    def draw(self, frame: np.ndarray) -> None:
        outline = getattr(self.detector, "outline", None)
        if outline is not None:
            cv2.polylines(frame, [outline], True, CYAN, 1)      # where items are looked for
        draw_counting_line(frame, self.line)
        for track in self.tracks:
            draw_track(frame, track, anchor=self.anchor)
            group = self.track_groups.get(track.track_id)
            if group is not None:
                x1, _, _, y2 = track.box.astype(int)
                cv2.putText(frame, group.label, (x1 + 4, y2 + 18), FONT, 0.6, CYAN, 2, cv2.LINE_AA)

    def detect_fps(self) -> float:
        return 1.0 / (sum(self.detect_times) / len(self.detect_times)) if self.detect_times else 0.0

    def hud_lines(self, loop_fps: float, ref: str) -> list[str]:
        counts = self.store.counts(self.delivery_id)
        if self.both_ways:
            ins, outs = sum(c.received for c in counts), sum(c.returned for c in counts)
            lines = [f"IN {ins}   OUT {outs}   NET {ins - outs}    delivery {ref}"]
            lines += [f"  {c.group.label}  in {c.received}  out {c.returned}" for c in counts[:8]]
        else:
            lines = [f"RECEIVED {sum(c.net for c in counts)}    delivery {ref}"]
            lines += [f"  {c.group.label}  {c.net}" for c in counts[:8]]
        lines.append(f"tracks {len(self.tracks)}   loop {loop_fps:4.1f} fps   "
                     f"detect {self.detect_fps():4.1f} fps")
        if self.uncounted:
            lines.append(f"left the belt without crossing: {self.uncounted} (not counted)")
        return lines


# -- command line ----------------------------------------------------------------

def _expected_arg(text: str) -> dict[str, int]:
    try:
        return parse_expected(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Count identical items coming off a conveyor belt, grouped automatically.")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="count and group items from a camera or a video")
    where = run.add_mutually_exclusive_group(required=True)
    where.add_argument("--source", help="an RTSP/HTTP URL or a video file")
    where.add_argument("--camera", help="a camera configured in the console, by its id; "
                                        "its address, and the line drawn for it, come from there")
    run.add_argument("--config-db", default="data/config.db")
    run.add_argument("--camera-id", default=None,
                     help=f"name written on every count (default: the console camera's id, "
                          f"else {DEFAULT_CAMERA_ID})")
    run.add_argument("--delivery", default=None,
                     help="reference for this delivery (an invoice number); the same reference "
                          "on the same camera resumes it. Default: the date and time")
    run.add_argument("--expected", type=_expected_arg, default=None,
                     help='what the invoice says, by group name: "Eppen MSG 25kg=40, Type 3=10"')
    run.add_argument("--db", default=DEFAULT_DB)
    run.add_argument("--pictures", default=DEFAULT_PICTURES,
                     help=f"one picture per counted item goes in <this>/<delivery>/ "
                          f"(default {DEFAULT_PICTURES})")

    belt = run.add_argument_group("Belt", "The line across the belt; see src/crossing.py.")
    belt.add_argument("--line", type=parse_line, default="0.5,0,0.5,1",
                      help="x1,y1,x2,y2 in frame fractions (default 0.5,0,0.5,1)")
    belt.add_argument("--band", type=float, default=DEFAULT_BAND_FRACTION)
    belt.add_argument("--flip", action="store_true",
                      help="swap which side is 'received'; the preview's IN arrow should point "
                           "the way the belt carries (with --detector bright, the belt's own "
                           "direction sets it, unless --both-ways)")
    belt.add_argument("--both-ways", action="store_true",
                      help="count sacks going IN and going OUT over the line, for a belt that "
                           "runs both ways; the IN arrow (and --flip) says which way is IN")
    belt.add_argument("--anchor", choices=("centroid", "feet"), default="centroid")
    belt.add_argument("--roi", type=parse_roi, default=None,
                      help="only look inside x,y,w,h (fractions) -- keep walls and people out")
    belt.add_argument("--min-hits", type=int, default=DEFAULT_MIN_HITS)
    belt.add_argument("--min-side-dwell", type=int, default=DEFAULT_MIN_SIDE_DWELL)

    same = run.add_argument_group("Identical", "When two items count as the same product; "
                                  "see the measurements in item_groups.py.")
    same.add_argument("--look-min", type=float, default=DEFAULT_LOOK_MIN)
    same.add_argument("--colour-min", type=float, default=DEFAULT_COLOUR_MIN)
    same.add_argument("--size-tolerance", type=float, default=DEFAULT_SIZE_TOLERANCE,
                      help=f"largest relative size difference within a group (default "
                           f"{DEFAULT_SIZE_TOLERANCE}); 0 turns size off -- use 0 for handheld video")

    det = run.add_argument_group("Detector")
    det.add_argument("--detector", choices=("model", "bright"), default="model",
                     help="'model': a YOLOX trained on one class, 'item' (default). 'bright': "
                          "a stand-in for trying a clip -- not for real counts")
    det.add_argument("--models", "--models-dir", dest="models", default="models")
    det.add_argument("--model", default=DEFAULT_MODEL)
    det.add_argument("--classes", default=DEFAULT_CLASSES)
    det.add_argument("--input-size", type=int, default=DEFAULT_INPUT_SIZE)
    det.add_argument("--conf", type=float, default=DEFAULT_CONF_FLOOR)

    out = run.add_argument_group("Output")
    out.add_argument("--no-preview", action="store_true")
    out.add_argument("--quiet", action="store_true",
                     help="no line per item as it crosses; only the counts at the end")
    out.add_argument("--stream", action="store_true")
    out.add_argument("--stream-host", default="127.0.0.1")
    out.add_argument("--stream-port", type=int, default=DEFAULT_STREAM_PORT)
    out.add_argument("--reconnect-attempts", type=int, default=DEFAULT_RECONNECT_ATTEMPTS)
    out.add_argument("--reconnect-delay", type=float, default=DEFAULT_RECONNECT_DELAY)
    out.add_argument("--reconnect-max-delay", type=float, default=DEFAULT_RECONNECT_MAX_DELAY)
    out.add_argument("--rtsp-transport", default=DEFAULT_RTSP_TRANSPORT, choices=["tcp", "udp"])

    report = commands.add_parser("report", help="what was counted, by group")
    report.add_argument("--db", default=DEFAULT_DB)
    report.add_argument("--delivery", help="one delivery by its reference; default every group")
    report.add_argument("--sheet", help="also write a picture sheet, one row per group")

    name = commands.add_parser("name", help="give a group a product name, remembered from now on")
    name.add_argument("group", type=int)
    name.add_argument("name")
    name.add_argument("--db", default=DEFAULT_DB)

    merge = commands.add_parser("merge", help="fold one group into another (same product)")
    merge.add_argument("group", type=int)
    merge.add_argument("--into", type=int, required=True)
    merge.add_argument("--db", default=DEFAULT_DB)
    return parser


def main(argv: list[str] | None = None, detector=None, model=None) -> int:
    """`detector` and `model` replace the real ones, for tests."""
    args = build_parser().parse_args(argv)
    if args.command == "run":
        _resolve_camera(args)
        return _run(args, detector, model)
    if not Path(args.db).exists():
        print(f"No database at {args.db} -- nothing has been counted yet.")
        return 0 if args.command == "report" else 1
    store = GroupStore(args.db)
    try:
        if args.command == "report":
            return _report(store, args)
        try:
            if args.command == "name":
                group = store.name(args.group, args.name)
                print(f"Group {group.id} is now {group.label!r}; later deliveries will use that name.")
            else:
                group = store.merge(args.group, args.into)
                print(f"Group {args.group} merged into {group.id} ({group.label}, {group.n} items).")
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    finally:
        store.close()


def _resolve_camera(args) -> None:
    """--camera: take the address and the counting line from the console's config.

    Same contract as run.py's presets: an explicit --line on the command line
    still wins, so a hand-run test is never second-guessed by stored config.
    """
    if args.camera:
        from .config_store import source_for
        from .run import _apply_counting_line_preset
        args.source, configured = source_for(args.camera, path=args.config_db)
        args.camera_id = args.camera_id or configured.slot
        _apply_counting_line_preset(args, configured.counting_line, configured.line)
    args.camera_id = args.camera_id or DEFAULT_CAMERA_ID


def _report(store: GroupStore, args) -> int:
    if args.delivery:
        rows = store.deliveries(args.delivery)
        if not rows:
            print(f"No delivery {args.delivery!r}.")
            return 1
        for delivery_id, ref, camera_id, started, ended in rows:
            print(f"{ref}   camera {camera_id}   started {started}   "
                  f"{'ended ' + ended if ended else 'in progress'}")
            counts = store.counts(delivery_id)
            for line in format_counts(counts, store.expected(delivery_id)):
                print(line)
            if args.sheet:
                sheet = contact_sheet(store, counts, args.sheet, delivery_id)
                if sheet:
                    print(f"pictures: {sheet}")
        return 0
    counts = store.counts()
    if not counts:
        print("No items counted yet.")
        return 0
    print("Every group, all deliveries:")
    for count in counts:
        print(f"  #{count.group.id:<4} {count.group.label:<24} {count.net:>5} items")
    if args.sheet:
        sheet = contact_sheet(store, counts, args.sheet)
        if sheet:
            print(f"pictures: {sheet}")
    return 0


def _say_belt(learner) -> None:
    if learner.ready:
        print(f"Belt found: {learner.belt_fraction:.0%} of the picture. Only items on it are "
              f"looked at (white from V {learner.white_v}).\n")
    else:
        print("No moving belt found -- looking at the whole picture, walls and all. "
              "Is the belt running, and the camera fixed?\n")


def _orient(line: CountingLine, learner, frame_shape, both_ways: bool = False) -> None:
    """Point the line's IN arrow the way the belt was seen to run.

    Since an item going back over the line before it came in is not counted
    (ItemStage), an arrow against the belt would count nothing at all -- so
    when the belt's direction is known, it decides, not --flip. Counting both
    ways, the arrow is the person's choice of which way is IN and is left
    alone: the belt running against it is simply sacks going OUT.
    """
    if getattr(learner, "direction", None) is None or frame_shape is None:
        return
    along = float(np.dot(line.geometry(frame_shape)[1], learner.direction))
    if both_ways:
        print(f"The belt is running {'IN' if along >= 0 else 'OUT'} (the way of the line's "
              f"{'IN' if along >= 0 else 'OUT'} side). IN and OUT are both counted.")
    elif along < 0:
        line.flip = not line.flip
        print("The belt runs against the line's IN arrow -- counting the way it runs.")
    if abs(along) < 0.5:
        print("The line runs nearly along the belt, not across it -- items may not cross it. "
              "Place it across the belt.")


def _run(args, detector, model) -> int:
    problem = geometry_error(args)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    try:
        if detector is None:
            if args.detector == "bright":
                detector = BrightItemDetector()
                print("Detector: 'bright' stand-in, until a trained one exists -- it finds the belt "
                      "first; items touching each other count as one.")
            else:
                from .goods_detect import GoodsDetector
                detector = GoodsDetector(args.models, model_file=args.model,
                                         classes_file=args.classes, conf_floor=args.conf,
                                         input_size=args.input_size)
        if model is None:
            from .item_fingerprint import LookModel
            model = LookModel(args.models)
    except (FileNotFoundError, ValueError, RuntimeError, OSError) as error:
        print(error, file=sys.stderr)
        if args.detector == "model" and isinstance(error, FileNotFoundError):
            print("No trained item detector yet? Try a clip with --detector bright.", file=sys.stderr)
        return 1

    ref = args.delivery or f"auto-{datetime.now():%Y%m%d-%H%M%S}"
    store = GroupStore(args.db)
    delivery_id, resumed = store.start_delivery(ref, args.camera_id, args.expected)
    expected = args.expected or store.expected(delivery_id)
    picture_dir = Path(args.pictures) / ref
    stage = ItemStage(
        detector, model, CountingLine(*args.line, band=args.band, flip=args.flip), store,
        delivery_id, args.camera_id, anchor=args.anchor, min_hits=args.min_hits,
        min_side_dwell=args.min_side_dwell, roi=args.roi, picture_dir=picture_dir,
        look_min=args.look_min, colour_min=args.colour_min, size_tolerance=args.size_tolerance,
        verbose=not args.quiet, both_ways=args.both_ways)

    def _reset_belt_tracks():
        for attr in ("_tracks", "_active", "_states"):
            if hasattr(stage, attr):
                obj = getattr(stage, attr)
                if hasattr(obj, "clear"):
                    obj.clear()

    try:
        from .config_store import build_camera_recovery_hooks
        hooks = build_camera_recovery_hooks(
            args.camera, config_db=args.config_db, on_tracker_reset=_reset_belt_tracks
        ) if getattr(args, "camera", None) else None
        capture = ResilientCapture(
            args.source, max_attempts=args.reconnect_attempts, delay_seconds=args.reconnect_delay,
            max_delay_seconds=args.reconnect_max_delay, rtsp_transport=args.rtsp_transport,
            source_resolver=hooks["source_resolver"] if hooks else None,
            on_reconnect=hooks["on_reconnect"] if hooks else None,
            on_failure=hooks["on_failure"] if hooks else None,
            allow_initial_offline=bool(hooks),
        )
    except CameraError as error:
        print(error, file=sys.stderr)
        return 1

    print(f"\nSource:   {mask_credentials(args.source)}  ({describe(capture.raw) if capture.raw else 'offline — waiting for recovery'})")
    print(f"Delivery: {ref}" + ("  (resuming)" if resumed else "")
          + f"   groups known: {len(store.groups)}")
    print(f"Same product when: look >= {args.look_min}, print colour >= {args.colour_min}, "
          + (f"size within {args.size_tolerance:.0%}" if args.size_tolerance > 0 else "size ignored")
          + "\n")

    # The bright stand-in looks only at the belt, once it has seen it move. A
    # file can be read twice: learn from its opening, then count it from the
    # first frame, so nothing passes uncounted while the belt is being found. A
    # camera cannot be rewound; it learns from its first seconds, counting
    # nothing until then (an item that crossed meanwhile and is still in view
    # is counted as already past the line at the start).
    learner = detector if callable(getattr(detector, "learn", None)) else None
    if learner is not None and not capture.is_live:
        shape = None
        while True:
            ok, frame = capture.read()
            if not ok:
                learner.stop_learning()
                break
            shape = frame.shape
            if learner.learn(frame):
                break
        capture.raw.set(cv2.CAP_PROP_POS_FRAMES, 0)
        _say_belt(learner)
        _orient(stage.line, learner, shape, args.both_ways)
    elif learner is not None:
        print(f"Finding the belt: nothing is counted for the first ~{learner.LEARN_FRAMES} frames.")

    streamer = FrameStreamer(args.stream_host, args.stream_port, 80) if args.stream else None
    window = "Belt items"
    if not args.no_preview:
        cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    # A file is stamped with its own clock, so the tracker's speeds are the belt's
    # and not the computer's -- see goods.py.
    video_fps = capture.raw.get(cv2.CAP_PROP_FPS) or 30.0
    clock_start = time.time()
    loop_times: deque[float] = deque(maxlen=30)
    frames = 0
    now = clock_start

    # A background runner (belt.sh stop, a service manager) ends this with
    # SIGTERM. Left at its default, that kills the process on the spot: the
    # items still on the belt are never counted and the delivery stays open.
    # Treated as Ctrl-C instead, the finally block below runs as it would for q.
    def _terminate(signum, frame):
        raise KeyboardInterrupt
    previous_handler = signal.signal(signal.SIGTERM, _terminate)
    try:
        while True:
            loop_start = time.perf_counter()
            ok, frame = capture.read()
            if not ok:
                print("End of stream." if not capture.is_live else "Stream unreachable -- giving up.")
                break
            now = time.time() if capture.is_live else clock_start + frames / video_fps
            frames += 1
            learning = learner is not None and not (learner.ready or learner.gave_up)
            if learning and learner.learn(frame):
                _say_belt(learner)
                _orient(stage.line, learner, frame.shape, args.both_ways)
                learning = False
            if not learning:
                stage.track(frame, now)
                stage.cross(frame.shape, now)
            loop_times.append(time.perf_counter() - loop_start)
            if args.no_preview and not (streamer is not None and streamer.watched):
                continue
            raw_frame = frame.copy() if (streamer is not None and streamer.watched) else None
            fps = len(loop_times) / sum(loop_times) if loop_times else 0.0
            if learning:
                draw_hud(frame, ["Finding the belt -- nothing counted yet"])
            else:
                stage.draw(frame)
                draw_hud(frame, stage.hud_lines(fps, ref))
            if streamer is not None:
                streamer.update(frame, raw=raw_frame)
            if args.no_preview:
                continue
            draw_footer(frame, "q / ESC quit")
            cv2.imshow(window, frame)
            if (cv2.waitKey(1) & 0xFF) in (27, ord("q")):
                break
            if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                break
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
        capture.release()
        if streamer is not None:
            streamer.close()
        if not args.no_preview:
            cv2.destroyAllWindows()
        if frames:
            stage.finish(now)
        store.end_delivery(delivery_id)
        counts = store.counts(delivery_id)
        print(f"\n{frames} frames, delivery {ref}")
        for line in format_counts(counts, expected, indent=""):
            print(line)
        if stage.uncounted:
            print(f"{stage.uncounted} item(s) left the belt mid-way without crossing the line -- "
                  f"not counted (lifted off, or one item tracked twice after being hidden)")
        if stage.ignored_still:
            print(f"{stage.ignored_still} thing(s) were detected but never moved -- ignored "
                  f"(a wall, a fixed object; not an item on the belt)")
        if stage.both_ways and stage.ignored_back:
            print(f"{stage.ignored_back} jump(s) back over the line from right beside it were not "
                  f"counted OUT (two sacks touching, coming apart -- not a sack going out)")
        elif stage.ignored_back > len(stage.counted):
            print(f"{stage.ignored_back} item(s) crossed the line against its IN arrow and were "
                  f"not counted. If they were coming in, the arrow points the wrong way: add --flip.")
        counted = counted_sheet(stage.count_pictures, picture_dir / "counted.jpg")
        if counted:
            print(f"\na picture of each count: {counted}")
        sheet = contact_sheet(store, counts, picture_dir / "groups.jpg", delivery_id)
        if sheet:
            print(f"pictures of each group: {sheet}")
            print("name a group:   python -m src.item_groups name <group> \"Product name\"")
            print("merge two:      python -m src.item_groups merge <group> --into <group>")
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
