"""Camera details -- ONVIF identity, plus what the stream itself reports.

    python -m src.camera_info --source "rtsps://admin:pw@192.168.29.168:554/video/live?channel=1&subtype=0"

Prints two independent things, since they come from two independent places:

  1. ONVIF GetDeviceInformation (src/onvif_device.py) -- manufacturer, model,
     firmware, serial number. Asked directly of the camera over its own
     ONVIF service, never through the video stream: cv2.VideoCapture has no
     channel back to this at all (see onvif_device.py's docstring).
  2. What opening the RTSP/RTSPS stream itself reveals -- negotiated
     resolution and frame rate (src/camera.py's describe()). This is a
     property of the *stream*, unrelated to which physical unit sent it.

Also shows the camera_id this codebase would actually use for the source, so
you can see resolve_camera_id() decide it live rather than take it on faith.

To feed another service, call collect() rather than parsing this output, or
run with --json for the same dictionary on stdout:

    from src.camera_info import collect
    details = collect(source)          # never raises; see its docstring

    ./camera_info.sh --json            # same thing, credentials masked
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import cv2

from .camera import CameraError, ResilientCapture, describe, mask_credentials
from .onvif_device import (
    DEFAULT_PATH,
    DEFAULT_PORT,
    DEFAULT_TIMEOUT,
    OnvifError,
    credentials_from_source,
    get_device_info,
    get_system_date_time,
    host_from_source,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Print what this codebase can learn about a camera."
    )
    parser.add_argument("--source", required=True,
                        help="RTSP/RTSPS/HTTP camera URL, a video file, or a local device index")
    parser.add_argument("--onvif-port", type=int, default=DEFAULT_PORT,
                        help=f"ONVIF service port (default {DEFAULT_PORT})")
    parser.add_argument("--onvif-path", default=DEFAULT_PATH,
                        help=f"ONVIF device service path (default {DEFAULT_PATH})")
    parser.add_argument("--onvif-timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"seconds to wait for the camera's ONVIF reply (default {DEFAULT_TIMEOUT})")
    parser.add_argument("--no-video", action="store_true",
                        help="skip opening the video stream -- ONVIF details only")
    parser.add_argument("--json", action="store_true",
                        help="emit one JSON object instead of the human report, for feeding "
                             "another service -- see collect(). Credentials in --source are "
                             "masked in the output, so it is safe to log or forward")
    return parser.parse_args()


def collect(
    source: str,
    onvif_port: int = DEFAULT_PORT,
    onvif_path: str = DEFAULT_PATH,
    onvif_timeout: float = DEFAULT_TIMEOUT,
    include_video: bool = True,
) -> dict:
    """Everything this codebase can learn about a camera, as plain data.

    This is the function to call from other code or another service; main()
    only formats what this returns. Nothing here raises: each of the two
    sources reports its own reachability, because they fail independently --
    a camera can serve video perfectly while refusing ONVIF, and vice versa,
    and an integration usually wants whichever half did answer rather than an
    exception for the half that did not.

    `source` is echoed back with its credentials masked, so the result is safe
    to log or forward as-is.
    """
    result: dict = {
        "source": mask_credentials(source),
        "camera_id": None,
        # `checked` distinguishes "asked and got nothing" from "never asked",
        # which a consumer cannot otherwise tell apart and which mean very
        # different things -- the first is a camera problem, the second is a
        # flag this caller passed.
        "onvif": {"checked": True, "available": False, "error": None},
        "stream": {"checked": include_video, "available": False, "error": None},
    }

    host = host_from_source(source)
    if host is None:
        result["onvif"]["error"] = (
            "no network host in source -- a local device index or a video file "
            "has no ONVIF service to ask"
        )
    else:
        username, password = credentials_from_source(source)
        try:
            camera_time = get_system_date_time(
                host, port=onvif_port, path=onvif_path, timeout=onvif_timeout
            )
        except OnvifError as error:
            result["onvif"]["clock_error"] = str(error)
        else:
            result["onvif"]["clock_utc"] = camera_time.strftime("%Y-%m-%dT%H:%M:%SZ")
            result["onvif"]["clock_skew_seconds"] = round(
                (camera_time - datetime.now(timezone.utc)).total_seconds(), 1
            )
        try:
            info = get_device_info(
                host, port=onvif_port, username=username, password=password,
                path=onvif_path, timeout=onvif_timeout,
            )
        except OnvifError as error:
            result["onvif"]["error"] = str(error)
        else:
            result["onvif"].update({
                "available": True,
                "manufacturer": info.manufacturer or None,
                "model": info.model or None,
                "firmware_version": info.firmware_version or None,
                "serial_number": info.serial_number or None,
                "hardware_id": info.hardware_id or None,
            })
            result["camera_id"] = info.camera_id()

    if include_video:
        try:
            capture = ResilientCapture(source, max_attempts=1)
        except CameraError as error:
            result["stream"]["error"] = str(error)
        else:
            width = int(capture.raw.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(capture.raw.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = capture.raw.get(cv2.CAP_PROP_FPS)
            result["stream"].update({
                "available": True,
                "width": width,
                "height": height,
                "fps": round(fps, 2) if fps and fps > 0 else None,
            })
            capture.release()

    return result


def cache_onvif_info(
    source: str, slot: str, config_db: str | Path = "data/config.db",
    onvif_timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Look up a camera's ONVIF identity and cache it against its console slot.

    Meant to be called once, at a capture service's startup, for a source that
    came from `--camera` -- there is no slot to cache against for a raw
    `--source`, which is untouched by this. Video is never opened here
    (include_video=False): the capture loop is about to open its own
    connection, and this repo has already paid once for a second session
    competing for the one a cheap camera allows (see console.py's PreviewHub
    docstring). Non-fatal by construction, same as collect() itself -- an
    unreachable ONVIF service must never stop a camera from starting; it just
    means nothing gets cached this run.
    """
    info = collect(source, onvif_timeout=onvif_timeout, include_video=False)
    onvif = info["onvif"]
    if onvif["available"]:
        from .config_store import ConfigStore
        config = ConfigStore(config_db)
        try:
            config.record_onvif_info(
                slot, onvif.get("manufacturer"), onvif.get("model"),
                onvif.get("serial_number"),
            )
        finally:
            config.close()
    return onvif


def main() -> int:
    args = parse_args()

    if args.json:
        data = collect(
            args.source,
            onvif_port=args.onvif_port,
            onvif_path=args.onvif_path,
            onvif_timeout=args.onvif_timeout,
            include_video=not args.no_video,
        )
        print(json.dumps(data, indent=2))
        # Exit non-zero only when nothing at all answered, so a caller can
        # test the status without parsing: a camera that gave us ONVIF but no
        # video (or the reverse) still produced useful data.
        return 0 if (data["onvif"]["available"] or data["stream"]["available"]) else 1

    print(f"Source: {mask_credentials(args.source)}")
    print()

    print("-- ONVIF device information --")
    host = host_from_source(args.source)
    if host is None:
        print("  (no network host in --source -- a local device index or a video "
              "file has no ONVIF service to ask)")
    else:
        username, password = credentials_from_source(args.source)
        try:
            camera_time = get_system_date_time(
                host, port=args.onvif_port, path=args.onvif_path, timeout=args.onvif_timeout
            )
        except OnvifError as error:
            print(f"  clock check failed: {error}")
        else:
            skew = camera_time - datetime.now(timezone.utc)
            print(f"  Camera clock (UTC): {camera_time:%Y-%m-%d %H:%M:%S} "
                  f"(skew {skew.total_seconds():+.0f}s vs this machine)")
        try:
            info = get_device_info(
                host,
                port=args.onvif_port,
                username=username,
                password=password,
                path=args.onvif_path,
                timeout=args.onvif_timeout,
            )
        except OnvifError as error:
            print(f"  not available: {error}")
        else:
            print(f"  Manufacturer   : {info.manufacturer or '(none given)'}")
            print(f"  Model          : {info.model or '(none given)'}")
            print(f"  Firmware       : {info.firmware_version or '(none given)'}")
            print(f"  Serial number  : {info.serial_number or '(none given)'}")
            print(f"  Hardware id    : {info.hardware_id or '(none given)'}")
            print(f"  -> camera id this app would default to: "
                  f"{info.camera_id() or '(none usable -- falls back to a fixed default)'}")
    print()

    if args.no_video:
        return 0

    print("-- Video stream properties --")
    try:
        capture = ResilientCapture(args.source, max_attempts=1)
    except CameraError as error:
        print(f"  could not open stream: {error}")
        return 1
    print(f"  {describe(capture.raw)}")
    capture.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
