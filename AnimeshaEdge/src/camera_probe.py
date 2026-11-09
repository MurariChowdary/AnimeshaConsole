"""Can Animesha use this camera? Check without a password, then prove the stream opens.

    .\\start.ps1 probe --scan                          every camera on this network, no password
    .\\start.ps1 probe --host 192.168.0.218 --quick    one camera, no password
    .\\start.ps1 probe --host 192.168.0.218            full check: asks for the password
    ./start.sh  probe ...                              the same on macOS/Linux

Every run starts with camera_check's no-password verdict (READY / NEEDS TLS /
LOCKED / NO RTSP -- see that module). For a camera that can stream, it then
prompts for the password (never echoed, never printed, never written to disk):

  1. ONVIF GetDeviceInformation -- manufacturer, model, firmware, serial.
  2. ONVIF GetProfiles + GetStreamUri -- the camera's own answer to "what is my
     RTSP URL", for every stream it offers (main, sub). This replaces guessing
     paths: brands differ (/stream1, /cam/realmonitor, /live/ch00_0, ...), and
     a camera that challenges for a login (401) does so on every path, real or
     not, so the right one cannot be told apart from outside.
  3. Opens each URL with the same capture code the services use, reads a
     frame, saves it to data/probe_<host>_<profile>.jpg, and reports size and
     frame rate.
  4. Prints the exact values to type into the console's camera form.

**Cameras that report the wrong address.** Some firmware (seen on a CP Plus
Wi-Fi camera) advertises its ONVIF/RTSP URLs with an old static IP rather than
the DHCP address it actually has. Every URL is therefore rewritten to the host
this probe actually reached, and the rewrite is reported -- the fix on site is
a DHCP reservation so the address stops moving.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit
from xml.etree import ElementTree

from . import camera_check
from .onvif_device import (
    DEFAULT_PATH,
    OnvifError,
    _local,
    _security_header,
    get_device_info,
    get_system_date_time,
)

MEDIA_NS = "http://www.onvif.org/ver10/media/wsdl"
SCHEMA_NS = "http://www.onvif.org/ver10/schema"


def _soap(url: str, body: str, user: str, password: str, created: datetime, timeout: float) -> ElementTree.Element:
    envelope = f"""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">
  <s:Header>{_security_header(user, password, created)}</s:Header>
  <s:Body>{body}</s:Body>
</s:Envelope>""".encode("utf-8")
    request = urllib.request.Request(
        url, data=envelope, method="POST",
        headers={"Content-Type": "application/soap+xml; charset=utf-8",
                 "Content-Length": str(len(envelope))},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")
        if error.code in (400, 401) or "NotAuthorized" in detail:
            raise OnvifError("the camera refused the username/password (ONVIF NotAuthorized)") from error
        raise OnvifError(f"HTTP {error.code} from {url}") from error
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise OnvifError(f"{url} unreachable: {error}") from error
    return ElementTree.fromstring(payload)


def _rehost(url: str, host: str) -> tuple[str, bool]:
    """Point `url` at `host`, keeping its port and path. Returns (url, changed)."""
    parts = urlsplit(url)
    if parts.hostname == host:
        return url, False
    netloc = host + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)), True


def _with_credentials(url: str, user: str, password: str) -> str:
    parts = urlsplit(url)
    netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{parts.hostname}" + (
        f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def stream_uris(host: str, port: int, user: str, password: str, timeout: float) -> list[dict]:
    """Every media profile's RTSP URL, as the camera itself states it."""
    try:
        created = get_system_date_time(host, port=port, timeout=timeout)
    except OnvifError:
        created = datetime.now(timezone.utc)
    media_url = f"http://{host}:{port}/onvif/media_service"
    root = _soap(media_url, f'<GetProfiles xmlns="{MEDIA_NS}"/>', user, password, created, timeout)
    profiles = []
    for element in root.iter():
        if _local(element.tag) == "Profiles":
            token = element.get("token")
            name = next((c.text for c in element if _local(c.tag) == "Name"), token)
            width = height = None
            for node in element.iter():
                if _local(node.tag) == "Resolution":
                    values = {_local(c.tag): c.text for c in node}
                    width, height = values.get("Width"), values.get("Height")
                    break
            profiles.append({"token": token, "name": name, "width": width, "height": height})
    for profile in profiles:
        body = (f'<GetStreamUri xmlns="{MEDIA_NS}"><StreamSetup>'
                f'<Stream xmlns="{SCHEMA_NS}">RTP-Unicast</Stream>'
                f'<Transport xmlns="{SCHEMA_NS}"><Protocol>RTSP</Protocol></Transport>'
                f'</StreamSetup><ProfileToken>{profile["token"]}</ProfileToken></GetStreamUri>')
        reply = _soap(media_url, body, user, password, created, timeout)
        profile["uri"] = next((e.text for e in reply.iter() if _local(e.tag) == "Uri"), None)
    return profiles


def try_stream(url: str, out_path: Path, timeout_ms: int = 10000) -> str:
    """Open the stream the way the capture services do; save one frame.

    Bounded: someone is waiting on this, and a camera that is busy with other
    viewers can accept the connection and then never send video.
    """
    import cv2

    from .camera import CameraError, describe, open_capture

    try:
        capture = open_capture(url, timeout_ms=timeout_ms)
    except CameraError as error:
        return f"FAILED to open: {str(error).splitlines()[0]}"
    try:
        ok, frame = capture.read()
        if not ok or frame is None:
            return (f"the camera accepted the connection but sent no video within {timeout_ms // 1000} s -- "
                    "it may be busy with other viewers (its phone app, an NVR, VLC); close them and try again")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path), frame)
        return f"OK {describe(capture)} -- frame saved to {out_path}"
    finally:
        capture.release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a camera works with Animesha (ONVIF + RTSP).")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--host", help="camera IP address")
    target.add_argument("--scan", action="store_true",
                        help="find every camera on this PC's network and check each, no password")
    parser.add_argument("--quick", action="store_true",
                        help="only the no-password check: will this camera stream to Animesha at all?")
    parser.add_argument("--force", action="store_true",
                        help="ask for the password even when the quick check says the camera is locked")
    parser.add_argument("--onvif-port", type=int, default=None,
                        help="ONVIF port (found automatically; 80 on most cameras, 8000 on some CP Plus)")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password-env", default="CAMERA_PASSWORD",
                        help="environment variable to read the password from instead of prompting")
    parser.add_argument("--timeout", type=float, default=6.0)
    args = parser.parse_args(argv)

    if args.scan:
        print("Scanning this network for cameras (about 30 seconds, no passwords sent)...\n")
        reports = camera_check.scan()
        if not reports:
            print("No camera found: nothing answered on RTSP, ONVIF or the vendor camera ports.")
            return 1
        for report in reports:
            print("\n".join(camera_check.format_report(report)) + "\n")
        ready = [r.host for r in reports if r.verdict in ("READY", "NEEDS TLS")]
        print(f"{len(reports)} camera(s) found, {len(ready)} usable with Animesha"
              + (f": {', '.join(ready)}" if ready else "."))
        return 0 if ready else 1

    # The no-password check always comes first: it is what tells "wrong
    # password" apart from "there is no password that would work", which a
    # login attempt alone cannot -- both just fail.
    report = camera_check.check(args.host)
    print("\n".join(camera_check.format_report(report)))
    if args.quick:
        return 0 if report.verdict in ("READY", "NEEDS TLS") else 1
    if report.verdict in ("LOCKED", "NO RTSP") and not args.force:
        print("\nNot asking for the password: by the check above, no password would get a stream "
              "from this camera. (--force to try anyway.)")
        return 1
    if args.onvif_port is None:
        args.onvif_port = report.onvif_port or 80
    print()

    password = os.environ.get(args.password_env) or getpass.getpass(
        f"Password for {args.user}@{args.host} (not shown): ")
    if not password:
        print("No password given.", file=sys.stderr)
        return 2

    print(f"\nCamera {args.host}, ONVIF port {args.onvif_port}, user {args.user}\n")
    try:
        info = get_device_info(args.host, port=args.onvif_port, username=args.user,
                               password=password, path=DEFAULT_PATH, timeout=args.timeout)
        print(f"  ONVIF device : {info.manufacturer} {info.model}  firmware {info.firmware_version}"
              f"  serial {info.serial_number or 'n/a'}")
    except OnvifError as error:
        print(f"  ONVIF device : {error}")

    try:
        profiles = stream_uris(args.host, args.onvif_port, args.user, password, args.timeout)
    except OnvifError as error:
        print(f"  ONVIF streams: {error}")
        print("\nCould not read stream addresses over ONVIF. Check the password, and that ONVIF/RTSP is\n"
              "switched on in the camera's app or web page (some models need a separate 'ONVIF password').")
        return 1

    working = []
    for profile in profiles:
        uri = profile.get("uri")
        size = f"{profile['width']}x{profile['height']}" if profile.get("width") else "?"
        if not uri:
            print(f"\n  [{profile['name']}] {size}: camera gave no RTSP URL")
            continue
        uri, moved = _rehost(uri, args.host)
        # ONVIF reports the plain rtsp:// URL even when the camera only serves
        # RTSP over TLS (CP Plus wired cameras ship that way). The quick check
        # already established which it is, so the URL tried -- and the one
        # printed for the console -- is the one that can actually work.
        tls = report.verdict == "NEEDS TLS" and uri.lower().startswith("rtsp://")
        if tls:
            uri = "rtsps://" + uri[len("rtsp://"):]
        print(f"\n  [{profile['name']}] {size}")
        print(f"    RTSP URL  : {uri}" + ("   (rtsps: this camera only serves RTSP over TLS)" if tls else ""))
        if moved:
            print(f"    note      : the camera advertised a different IP; rewritten to {args.host}. "
                  f"Reserve this address in the router.")
        safe = profile["name"].replace(" ", "_").replace("/", "_")
        result = try_stream(_with_credentials(uri, args.user, password),
                            Path("data") / f"probe_{args.host}_{safe}.jpg")
        print(f"    stream    : {result}")
        if result.startswith("OK"):
            working.append((profile, uri))

    if not working:
        print("\nNo stream opened. If the URL above uses rtsp://, try the same with rtsps:// "
              "(RTSP over TLS) -- see README 'IP camera (RTSP)'.")
        return 1

    main_profile, main_uri = working[0]
    parts = urlsplit(main_uri)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    print("\nWorks with Animesha. In the console, Settings > Add camera:")
    print(f"    Scheme   : {parts.scheme}")
    print(f"    Address  : {parts.hostname}   (or its MAC, so a new DHCP address is followed)")
    print(f"    Port     : {parts.port or 554}")
    print(f"    Path     : {path}")
    print(f"    Username : {args.user}      Password: the one you just typed")
    if len(working) > 1:
        print(f"    (a second, lower-resolution stream also works: {working[1][1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
