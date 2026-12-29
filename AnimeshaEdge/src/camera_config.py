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

import ipaddress
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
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


_IPCONFIG_IPV4_RE = re.compile(r"IPv4 Address[^:]*:\s*(\d+\.\d+\.\d+\.\d+)")
_IPCONFIG_MASK_RE = re.compile(r"Subnet Mask[^:]*:\s*(\d+\.\d+\.\d+\.\d+)")
_POSIX_CIDR_RE = re.compile(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)")
_MAX_SWEEP_HOSTS = 1022  # Cap per-interface sweep at /22 so misconfigured /16 nets cannot hang


def local_ipv4_networks() -> list[tuple[str, ipaddress.IPv4Network]]:
    """Enumerate active local IPv4 addresses and their actual CIDR networks (non-/24 safe)."""
    nets: list[tuple[str, ipaddress.IPv4Network]] = []
    seen_cidrs: set[str] = set()

    def _add(ip_str: str, prefix_or_mask: str | int) -> None:
        try:
            ip_obj = ipaddress.IPv4Address(ip_str)
            if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified:
                return
            net = ipaddress.IPv4Network(f"{ip_str}/{prefix_or_mask}", strict=False)
            key = str(net)
            if key not in seen_cidrs:
                seen_cidrs.add(key)
                nets.append((ip_str, net))
        except Exception:
            pass

    if IS_WINDOWS:
        try:
            out = subprocess.run(
                ["ipconfig"],
                capture_output=True, text=True, timeout=6.0, **no_window_kwargs(),
            ).stdout or ""
            pending_ip: str | None = None
            for line in out.splitlines():
                m_ip = _IPCONFIG_IPV4_RE.search(line)
                if m_ip:
                    pending_ip = m_ip.group(1)
                    continue
                m_mask = _IPCONFIG_MASK_RE.search(line)
                if m_mask and pending_ip:
                    _add(pending_ip, m_mask.group(1))
                    pending_ip = None
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            out = subprocess.run(
                ["ip", "-o", "-f", "inet", "addr", "show"],
                capture_output=True, text=True, timeout=6.0, **no_window_kwargs(),
            ).stdout or ""
            for m in _POSIX_CIDR_RE.finditer(out):
                _add(m.group(1), int(m.group(2)))
        except (OSError, subprocess.SubprocessError):
            pass

    if not nets:
        ip = primary_ipv4()
        if ip and ip.count(".") == 3:
            _add(ip, 24)
    return nets


def iter_sweep_hosts(networks: list[tuple[str, ipaddress.IPv4Network]] | None = None) -> list[str]:
    """Return bounded list of candidate host IPs across active LAN interfaces."""
    nets = networks if networks is not None else local_ipv4_networks()
    targets: list[str] = []
    seen: set[str] = set()
    for local_ip, net in nets:
        if net.num_addresses - 2 > _MAX_SWEEP_HOSTS:
            # Slice a safe /22 centered on local_ip rather than sweeping tens of thousands of IPs
            net = ipaddress.IPv4Network(f"{local_ip}/22", strict=False)
        for host in net.hosts():
            s = str(host)
            if s != local_ip and s not in seen:
                seen.add(s)
                targets.append(s)
    return targets


def _ping_one(address: str, timeout_ms: int = 180) -> None:
    try:
        subprocess.run(
            ping_args(address, timeout_ms=timeout_ms),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=max(0.5, timeout_ms / 1000.0 + 0.5),
            **no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        pass


def subnet_base() -> str | None:
    """First three octets of this machine's primary LAN IPv4 address (kept for backward compatibility)."""
    ip = primary_ipv4()
    return ip.rsplit(".", 1)[0] if ip and ip.count(".") == 3 else None


def sweep_subnet(timeout: float = 15.0, max_workers: int = 32) -> None:
    """Bounded-concurrency ping sweep across active local NIC CIDR ranges to populate OS ARP cache."""
    hosts = iter_sweep_hosts()
    if not hosts:
        return
    deadline = time.monotonic() + timeout
    with ThreadPoolExecutor(max_workers=max(4, min(max_workers, 48))) as pool:
        futures = [pool.submit(_ping_one, addr) for addr in hosts]
        for fut in futures:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                fut.result(timeout=rem)
            except Exception:
                pass


def locate(camera: CameraConfig, scan: bool = False) -> str | None:
    """This camera's current IP, or None if it cannot be found.

    `scan=True` sweeps active local networks when the ARP cache has no answer.
    """
    ip = arp_table().get(camera.mac)
    if ip is None and scan:
        sweep_subnet()
        ip = arp_table().get(camera.mac)
    return ip
