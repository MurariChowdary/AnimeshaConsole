"""Overlay drawing for the preview window."""

from __future__ import annotations

import cv2
import numpy as np

from .pipeline import Face

GREEN = (0, 200, 0)      # identified
AMBER = (0, 165, 255)    # unknown
WHITE = (255, 255, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX


def draw_face(frame: np.ndarray, face: Face, show_landmarks: bool = False) -> None:
    x, y, w, h = face.box
    color = GREEN if face.identified else AMBER
    cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)

    base = f"{face.name}  {face.similarity:.2f}" if face.identified else f"Unknown  {face.similarity:.2f}"
    label = f"{base} · {face.expression}" if getattr(face, "expression", None) else base
    (text_w, text_h), _ = cv2.getTextSize(label, FONT, 0.6, 2)
    top = max(y - text_h - 10, 0)
    cv2.rectangle(frame, (x, top), (x + text_w + 12, top + text_h + 10), color, cv2.FILLED)
    cv2.putText(frame, label, (x + 6, top + text_h + 3), FONT, 0.6, WHITE, 2, cv2.LINE_AA)

    if show_landmarks:
        for px, py in face.landmarks.astype(int):
            cv2.circle(frame, (px, py), 2, color, cv2.FILLED)


def draw_hud(frame: np.ndarray, lines: list[str]) -> None:
    """Translucent status panel, top-left."""
    if not lines:
        return
    pad, line_height = 10, 22
    width = max(cv2.getTextSize(line, FONT, 0.5, 1)[0][0] for line in lines) + pad * 2
    height = line_height * len(lines) + pad
    width = min(width, frame.shape[1])
    height = min(height, frame.shape[0])

    panel = frame[0:height, 0:width].copy()
    cv2.rectangle(panel, (0, 0), (width, height), (0, 0, 0), cv2.FILLED)
    cv2.addWeighted(panel, 0.55, frame[0:height, 0:width], 0.45, 0, frame[0:height, 0:width])

    for i, line in enumerate(lines):
        cv2.putText(frame, line, (pad, pad + line_height * i + 12), FONT, 0.5, WHITE, 1, cv2.LINE_AA)


def draw_footer(frame: np.ndarray, text: str) -> None:
    """Single centred line along the bottom, for key hints."""
    height, width = frame.shape[:2]
    (text_w, text_h), _ = cv2.getTextSize(text, FONT, 0.55, 1)
    x, y = max((width - text_w) // 2, 12), height - 18
    x1 = min(x + text_w + 12, width)

    panel = frame[y - text_h - 8 : y + 10, x - 12 : x1].copy()
    cv2.rectangle(panel, (0, 0), (panel.shape[1], panel.shape[0]), (0, 0, 0), cv2.FILLED)
    region = frame[y - text_h - 8 : y + 10, x - 12 : x1]
    cv2.addWeighted(panel, 0.55, region, 0.45, 0, region)

    cv2.putText(frame, text, (x, y), FONT, 0.55, WHITE, 1, cv2.LINE_AA)


# --- Counting overlay ------------------------------------------------------

CYAN = (255, 200, 0)     # a confirmed track
BAND_TINT = (60, 130, 200)


def draw_counting_line(frame: np.ndarray, line, show_band: bool = True) -> None:
    """The line, plus the band that stops a hesitating visitor counting twice.

    Drawn extended to the frame edges, because that is what actually counts.
    The crossing test is a signed distance to the *infinite* line through the
    two configured points (crossing.py), not to the segment between them --
    so a segment neatly spanning a doorway still counts someone crossing its
    continuation far off to one side. Drawing only the segment showed a
    boundary narrower than the one in force, which is the wrong way round for
    a preview to mislead: it makes stray counts look impossible. The
    configured segment stays visible on top, brighter, since that is the part
    anyone reading the `--line` flag is picturing.
    """
    (x1, y1), (x2, y2) = line.endpoints_px(frame.shape)
    _, normal, half_band = line.geometry(frame.shape)

    height, width = frame.shape[:2]
    reach = float(np.hypot(width, height))
    along = np.array([normal[1], -normal[0]])          # unit vector along the line
    mid = np.array([(x1 + x2) / 2.0, (y1 + y2) / 2.0])
    far_a, far_b = mid - along * reach, mid + along * reach

    if show_band and half_band > 0:
        offset = normal * half_band
        corners = np.array([far_a + offset, far_b + offset,
                            far_b - offset, far_a - offset], dtype=np.int32)
        tint = frame.copy()
        cv2.fillPoly(tint, [corners], BAND_TINT)
        cv2.addWeighted(tint, 0.20, frame, 0.80, 0, frame)

    cv2.line(frame, tuple(far_a.astype(int)), tuple(far_b.astype(int)), AMBER, 1)
    cv2.line(frame, (x1, y1), (x2, y2), AMBER, 2)
    # An arrow along the normal, so "which way is in" is visible on the
    # preview rather than something to work out from the config.
    tip = (mid + normal * 46).astype(int)
    cv2.arrowedLine(frame, tuple(mid.astype(int)), tuple(tip), AMBER, 2, tipLength=0.35)
    cv2.putText(frame, "IN", tuple((mid + normal * 64).astype(int)), FONT, 0.5, AMBER, 2, cv2.LINE_AA)


def draw_track(frame: np.ndarray, track, anchor: str = "feet", label: str | None = None) -> None:
    x1, y1, x2, y2 = track.box.astype(int)
    cv2.rectangle(frame, (x1, y1), (x2, y2), CYAN, 2)
    display_text = f"#{track.track_id} {label}" if label else f"#{track.track_id}"
    cv2.putText(frame, display_text, (x1 + 4, max(y1 - 8, 12)),
                FONT, 0.55, CYAN, 2, cv2.LINE_AA)

    # The anchor is what the crossing test actually measures, so draw that
    # rather than the box centre -- if counts look wrong, this is the dot whose
    # path explains why.
    point = track.smooth_feet if anchor == "feet" else track.smooth_centroid
    cv2.circle(frame, tuple(point.astype(int)), 4, CYAN, cv2.FILLED)


CYAN = (255, 200, 0)  # body box -- distinct from the face colours above


def draw_body(frame: np.ndarray, box: tuple[int, int, int, int], label: str) -> None:
    """Outline the body crop that body re-identification actually looked at.

    Drawn only on the frames where that happened, which is the point: body
    re-id runs on the rare path that would otherwise invent a person, so
    without this there is no way to tell from the preview whether it is doing
    anything at all. A dashed outline distinguishes it from the solid face
    boxes -- it is a region that was measured, not a person who was found.
    """
    x, y, w, h = box
    if w <= 0 or h <= 0:
        return
    dash = 14
    for sx in range(x, x + w, dash * 2):
        cv2.line(frame, (sx, y), (min(sx + dash, x + w), y), CYAN, 2)
        cv2.line(frame, (sx, y + h), (min(sx + dash, x + w), y + h), CYAN, 2)
    for sy in range(y, y + h, dash * 2):
        cv2.line(frame, (x, sy), (x, min(sy + dash, y + h)), CYAN, 2)
        cv2.line(frame, (x + w, sy), (x + w, min(sy + dash, y + h)), CYAN, 2)
    (text_w, text_h), _ = cv2.getTextSize(label, FONT, 0.5, 1)
    cv2.rectangle(frame, (x, y + h), (x + text_w + 10, y + h + text_h + 8), CYAN, cv2.FILLED)
    cv2.putText(frame, label, (x + 5, y + h + text_h + 2), FONT, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
