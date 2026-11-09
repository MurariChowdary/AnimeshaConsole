"""Which cameras are configured, and where each one is right now.

The Python half of `lib_camera_source.sh`. That script resolves a camera for
the shell entry points; this resolves the same camera for anything running
in-process -- notably the API, which cannot shell out to a bash function.

Both read the same `.env` keys and build the same URL, so `./camera_info.sh`
and `GET /v1/cameras/2` describe the same device. The keys, per camera:

    CAMERA_MAC / CAMERA2_MAC / CAMERA3_MAC ...   (required -- what defines a slot)
    CAMERA_USER, CAMERA_PASS                     (required)
    CAMERA_ID          override the ONVIF-derived id
    CAMERA_SCHEME      rtsp or rtsps (default rtsps)
    CAMERA_RTSP_PATH   with a literal {subtype} placeholder
    CAMERA_SUBTYPE     0 = main stream, 1 = sub stream

**A camera is found by MAC, not by IP**, because DHCP moves it. The lookup
reads the ARP cache, which holds the answer whenever the camera has been
talked to recently -- which it has, if anything is watching it. Sweeping the
subnet to *populate* that cache is what the shell script does on a miss, and
it is deliberately opt-in here: it pings 254 addresses and takes seconds,
which is fine for a command someone is waiting on and not fine inside an HTTP
request that a caller expects to return promptly.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .platform_compat import IS_WINDOWS, no_window_kwargs, ping_args, primary_ipv4

DEFAULT_SCHEME = "rtsps"
DEFAULT_RTSP_PATH = "/video/live?channel=1&subtype={subtype}"
DEFAULT_SUBTYPE = "0"
RTSP_PORT = 554

# macOS/Linux:  ? (192.168.1.45) at 0:11:32:ab:cd:ef on en0 ...
_MAC_RE = re.compile(r"\(([0-9.]+)\) at ([0-9a-fA-F:]+)")
# Windows:        192.168.1.45          00-11-32-ab-cd-ef     dynamic
_WIN_MAC_RE = re.compile(
    r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s"
)


def normalise_mac(mac: str) -> str:
    """Zero-pad each octet and lowercase it, colon-separated.

    macOS `arp -a` prints an octet under 0x10 without its leading zero
    ("0:11:..." for "00:11:..."), and Windows separates octets with hyphens
    ("00-11-32-..."), so a literal string comparison against a .env value
    written the conventional way silently never matches either.
    """
    parts = mac.strip().replace("-", ":").split(":")
    return ":".join(part.zfill(2).lower() for part in parts)


@dataclass(frozen=True)
class CameraConfig:
    """One CAMERA*_ block from .env, before any network lookup."""

    slot: str  # "" for the unsuffixed CAMERA_*, "2" for CAMERA2_*, ...
    mac: str
    username: str
    password: str
    camera_id: str | None = None
    scheme: str = DEFAULT_SCHEME
    rtsp_path: str = DEFAULT_RTSP_PATH
    subtype: str = DEFAULT_SUBTYPE

    @property
    def name(self) -> str:
        """What a caller passes to select this camera: "1", "2", ..."""
        return self.slot or "1"

    def source_url(self, ip: str) -> str:
        """The RTSP URL, credentials included -- never log this directly."""
        path = self.rtsp_path.replace("{subtype}", self.subtype)
        return f"{self.scheme}://{self.username}:{self.password}@{ip}:{RTSP_PORT}{path}"


def load_env_file(path: str | Path = ".env") -> dict[str, str]:
    """Read .env without disturbing os.environ.

    The shell entry points source .env before running anything, so a process
    they start already has these. One started another way -- a service manager,
    a test, an import from elsewhere -- has not, and would otherwise report no
    cameras configured at all rather than the ones plainly written in the file.
    """
    values: dict[str, str] = {}
    path = Path(path)
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def configured_cameras(env: dict[str, str] | None = None, env_file: str | Path = ".env") -> list[CameraConfig]:
    """Every camera slot that has at least a MAC, lowest slot first.

    os.environ wins over the file, so an explicitly exported value still
    overrides .env the way it does for the shell scripts.
    """
    merged = dict(load_env_file(env_file))
    merged.update(os.environ if env is None else env)

    cameras: list[CameraConfig] = []
    for slot in [""] + [str(n) for n in range(2, 17)]:
        mac = merged.get(f"CAMERA{slot}_MAC", "").strip()
        if not mac:
            continue
        cameras.append(CameraConfig(
            slot=slot,
            mac=normalise_mac(mac),
            username=merged.get(f"CAMERA{slot}_USER", "").strip(),
            password=merged.get(f"CAMERA{slot}_PASS", "").strip(),
            camera_id=merged.get(f"CAMERA{slot}_ID", "").strip() or None,
            scheme=merged.get(f"CAMERA{slot}_SCHEME", "").strip() or DEFAULT_SCHEME,
            rtsp_path=merged.get(f"CAMERA{slot}_RTSP_PATH", "").strip() or DEFAULT_RTSP_PATH,
            subtype=merged.get(f"CAMERA{slot}_SUBTYPE", "").strip() or DEFAULT_SUBTYPE,
        ))
    return cameras


def find_camera(name: str, **kwargs) -> CameraConfig | None:
    """The configured camera a caller named "1", "2", ... or None."""
    wanted = (name or "1").strip()
    for camera in configured_cameras(**kwargs):
        if camera.name == wanted:
            return camera
    return None


def arp_table() -> dict[str, str]:
    """MAC -> IP for everything currently in the ARP cache."""
    # -n on macOS/Linux, because plain `arp -a` reverse-resolves every entry on
    # the LAN and blocks on the ones with no PTR record: measured here at 5.0s
    # against 0.009s for the same 13 rows. Nothing below reads the hostname,
    # so the lookup is pure cost, and it is paid on every page load of the
    # console, which resolves each camera. Windows' `arp -a` never resolves
    # names (and its -n means something else), so it is called plainly there.
    command = ["arp", "-a"] if IS_WINDOWS else ["arp", "-an"]
    try:
        output = subprocess.run(
            command, capture_output=True, text=True, timeout=10.0, **no_window_kwargs()
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table: dict[str, str] = {}
    for pattern in (_MAC_RE, _WIN_MAC_RE):
        for match in pattern.finditer(output or ""):
            ip, mac = match.group(1), normalise_mac(match.group(2))
            table.setdefault(mac, ip)
    return table


def subnet_base() -> str | None:
    """The first three octets of this machine's LAN address, e.g. 192.168.29.

    Was `ipconfig getifaddr en0`, which only exists on macOS and only finds the
    interface when it happens to be called en0 -- see platform_compat.primary_ipv4.
    """
    ip = primary_ipv4()
    return ip.rsplit(".", 1)[0] if ip and ip.count(".") == 3 else None


def sweep_subnet(timeout: float = 20.0) -> None:
    """Ping every address on the /24 so the ARP cache learns the camera.

    Only worth doing when a lookup has already missed. Pings to unused
    addresses fail by design, so nothing here treats a failure as an error.
    """
    base = subnet_base()
    if base is None:
        return
    # ping_args spells "one ping, 150 ms" per platform. The old literal
    # `-c1 -W150` was macOS-only: Windows rejects -c, and Linux reads -W in
    # seconds, so each of the 254 pings there waited up to two and a half minutes.
    processes = [
        subprocess.Popen(
            ping_args(f"{base}.{n}"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **no_window_kwargs(),
        )
        for n in range(1, 255)
    ]
    deadline = time.monotonic() + timeout
    for process in processes:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            process.kill()


def locate(camera: CameraConfig, scan: bool = False) -> str | None:
    """This camera's current IP, or None if it cannot be found.

    `scan=True` sweeps the subnet when the ARP cache has no answer. Callers
    serving an HTTP request should leave it off -- see the module docstring.
    """
    ip = arp_table().get(camera.mac)
    if ip is None and scan:
        sweep_subnet()
        ip = arp_table().get(camera.mac)
    return ip
