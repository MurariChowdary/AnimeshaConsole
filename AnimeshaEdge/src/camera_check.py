"""Will this camera work with Animesha? A no-password check, for before you buy or install.

    .\\start.ps1 probe --host 192.168.0.218 --quick     one camera
    .\\start.ps1 probe --scan                          every camera on this network

Nothing here sends a password. Everything it does, any device on the LAN could
do, and it changes nothing on the camera. What it asks:

  * Which camera ports are open -- RTSP (554, and the vendor variants 5543,
    8554, 10554), ONVIF (80, 8000, 8080, 8899, 2020), the Dahua/CP Plus SDK
    port 37777, the XMeye port 34567, and Tuya's 6668 (the mark of an app/cloud
    camera).
  * **How the RTSP server answers a stream request without a password.** This
    is the decisive test, and the reason this module exists. A camera that
    will stream to Animesha answers `401 Unauthorized` with a
    `WWW-Authenticate` challenge -- "who are you?" -- and opens once given the
    password. A camera whose firmware keeps local video locked answers
    `403 Forbidden` with no challenge, to every path, with or without a login:
    there is no password to find, because the server never asks for one. That
    was a CP Plus CP-E25A, whose app has no RTSP/ONVIF setting either, and it
    looked "supported" by every lesser test (port open, OPTIONS 200 OK).
  * Whether ONVIF answers (GetSystemDateAndTime is unauthenticated by the
    ONVIF spec), and the service addresses it advertises -- which sometimes
    carry a stale IP, worth a DHCP reservation.

Verdicts:

  READY         RTSP asks for a password (401), or streams with none (200 --
                usable, but say so to the customer: anyone on the LAN can watch).
                Run the full probe with the password to get the stream URL.
  NEEDS TLS     RTSP accepts the connection and drops it with no reply: the
                camera wants rtsps:// (CP Plus ships "RTSP over TLS" on).
  LOCKED        RTSP refuses without asking for a login, everywhere. Not usable
                unless the vendor provides firmware or a setting that unlocks it.
  NO RTSP       Nothing answers RTSP on any usual port.
"""

from __future__ import annotations

import base64
import re
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

RTSP_PORTS = (554, 5543, 8554, 10554)
ONVIF_PORTS = (80, 8000, 8080, 8899, 2020)
OTHER_PORTS = {37777: "Dahua/CP Plus SDK", 34567: "XMeye", 6668: "Tuya cloud", 443: "HTTPS"}
ALL_PORTS = tuple(sorted(set(RTSP_PORTS) | set(ONVIF_PORTS) | set(OTHER_PORTS)))

# Paths tried when the root does not settle it. Only a handful, and only to see
# whether *any* path draws a 401 -- a locked server answers 403 to all of them,
# an open one challenges on at least one.
PROBE_PATHS = ("/", "/stream1", "/cam/realmonitor?channel=1&subtype=0",
               "/video/live?channel=1&subtype=0", "/Streaming/Channels/101", "/live/ch00_0")

# Manufacturer prefixes seen on cameras this product is sold with. Only for a
# friendlier report -- the verdict never depends on it.
KNOWN_OUIS = {
    "28:18:fd": "CP Plus (Aditya Infotech)",   # CP-E25A Wi-Fi app camera
    "5c:35:48": "CP Plus (Aditya Infotech)",   # CP-UNC-TA21L3B-LQ PoE bullet
}

TIMEOUT = 3.0


@dataclass
class RtspFinding:
    port: int
    status: str            # "challenge" | "open" | "forbidden" | "notfound" | "silent" | "other"
    detail: str
    server: str = ""


@dataclass
class CameraReport:
    host: str
    mac: str = ""
    open_ports: list[int] = field(default_factory=list)
    rtsp: list[RtspFinding] = field(default_factory=list)
    onvif_port: int | None = None
    onvif_addresses: list[str] = field(default_factory=list)
    verdict: str = "NO RTSP"
    advice: list[str] = field(default_factory=list)

    @property
    def vendor(self) -> str:
        if not self.mac:
            return ""
        if int(self.mac.split(":")[0], 16) & 0x02:
            return "randomised MAC (a phone or laptop, not a camera)"
        return KNOWN_OUIS.get(self.mac[:8].lower(), "")

    @property
    def looks_like_camera(self) -> bool:
        return bool(self.rtsp or self.onvif_port or 37777 in self.open_ports or 34567 in self.open_ports)


# -- talking to the camera -----------------------------------------------------------

def open_ports(host: str, ports=ALL_PORTS, timeout: float = 0.6) -> list[int]:
    found = []
    for port in ports:
        with socket.socket() as probe:
            probe.settimeout(timeout)
            if probe.connect_ex((host, port)) == 0:
                found.append(port)
    return found


def _rtsp(host: str, port: int, method: str, path: str = "/", extra: str = "") -> str | None:
    """One RTSP request. '' means the server closed without a word; None, no connection.

    Connecting and talking are judged separately on purpose: Windows answers a
    connection to a closed port by retrying until the timeout rather than
    refusing at once, so "timed out" means *no connection* while connecting
    and *no reply* (a TLS-only camera) only once connected.
    """
    try:
        sock = socket.create_connection((host, port), timeout=TIMEOUT)
    except OSError:
        return None
    with sock:
        try:
            sock.sendall(f"{method} rtsp://{host}:{port}{path} RTSP/1.0\r\nCSeq: 1\r\n"
                         f"Accept: application/sdp\r\n{extra}\r\n".encode())
            return sock.recv(4096).decode(errors="replace")
        except OSError:      # timeout, reset or abort after connecting: silent
            return ""


def _status(reply: str) -> int | None:
    match = re.match(r"RTSP/1\.\d (\d{3})", reply or "")
    return int(match.group(1)) if match else None


def classify_rtsp(host: str, port: int) -> RtspFinding | None:
    """How this port answers a stream request without credentials. None: not RTSP."""
    options = _rtsp(host, port, "OPTIONS")
    if options is None:
        return None
    server = ""
    match = re.search(r"(?im)^(?:server|user-agent):\s*(.+)$", options or "")
    if match:
        server = match.group(1).strip()
    if options == "":
        return RtspFinding(port, "silent",
                           "accepts the connection then drops it with no reply -- RTSP over TLS (rtsps://)", server)
    if _status(options) is None:
        return None   # something else listens here (e.g. an HTTP server)

    seen: dict[int, str] = {}
    for path in PROBE_PATHS:
        reply = _rtsp(host, port, "DESCRIBE", path) or ""
        code = _status(reply)
        if code == 401 and re.search(r"(?im)^WWW-Authenticate:", reply):
            scheme = re.search(r"(?im)^WWW-Authenticate:\s*(\w+)", reply).group(1)
            return RtspFinding(port, "challenge", f"asks for a password ({scheme}) on {path}", server)
        if code == 200:
            return RtspFinding(port, "open", f"streams {path} with NO password", server)
        if code is not None:
            seen[code] = path

    if seen and set(seen) <= {403}:
        # Confirm it is not simply waiting for credentials it never asked for.
        dummy = "Authorization: Basic " + base64.b64encode(b"check:check").decode() + "\r\n"
        after = _status(_rtsp(host, port, "DESCRIBE", "/", dummy) or "")
        tail = " even when a login is sent" if after == 403 else ""
        return RtspFinding(port, "forbidden",
                           f"refuses every path (403) and never asks for a login{tail}", server)
    if seen and set(seen) <= {404}:
        return RtspFinding(port, "notfound", "no stream on the common paths, no login asked (404)", server)
    codes = ", ".join(f"{c} on {p}" for c, p in sorted(seen.items()))
    return RtspFinding(port, "other", f"answers {codes or 'nothing usable'}", server)


def onvif_info(host: str, ports) -> tuple[int | None, list[str]]:
    """First port where ONVIF answers, and the service addresses it advertises."""
    body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
            '{}</s:Body></s:Envelope>')
    def call(port: int, inner: str) -> str:
        payload = body.format(inner)
        try:
            with socket.create_connection((host, port), timeout=TIMEOUT) as sock:
                sock.sendall((f"POST /onvif/device_service HTTP/1.1\r\nHost: {host}:{port}\r\n"
                              f"Content-Type: application/soap+xml\r\nContent-Length: {len(payload)}\r\n"
                              f"Connection: close\r\n\r\n{payload}").encode())
                data = b""
                while chunk := sock.recv(8192):
                    data += chunk
            return data.decode(errors="replace")
        except OSError:
            return ""
    for port in ports:
        reply = call(port, '<GetSystemDateAndTime xmlns="http://www.onvif.org/ver10/device/wsdl"/>')
        if "SystemDateAndTime" in reply:
            caps = call(port, '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl">'
                              '<Category>All</Category></GetCapabilities>')
            addresses = sorted(set(re.findall(r"<(?:\w+:)?XAddr>([^<]+)<", caps)))
            return port, addresses
    return None, []


def ws_discovery(timeout: float = 3.0) -> dict[str, str]:
    """ONVIF cameras that answer a multicast probe: ip -> advertised address."""
    probe = (f'<?xml version="1.0" encoding="UTF-8"?><e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
             f'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
             f'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
             f'xmlns:dn="http://www.onvif.org/ver10/network/wsdl"><e:Header>'
             f'<w:MessageID>uuid:{uuid.uuid4()}</w:MessageID>'
             f'<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
             f'<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>'
             f'</e:Header><e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>')
    found: dict[str, str] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(timeout)
        sock.sendto(probe.encode(), ("239.255.255.250", 3702))
        while True:
            data, (ip, _) = sock.recvfrom(65535)
            found[ip] = " ".join(re.findall(r"XAddrs>([^<]+)<", data.decode(errors="replace")))
    except OSError:
        pass
    finally:
        sock.close()
    return found


# -- the verdict -----------------------------------------------------------------------

def decide(report: CameraReport) -> CameraReport:
    """Turn the findings into READY / NEEDS TLS / LOCKED / NO RTSP, with advice."""
    statuses = {f.status for f in report.rtsp}
    best = next((f for f in report.rtsp if f.status in ("challenge", "open")), None)
    if best:
        report.verdict = "READY"
        if best.status == "open":
            report.advice.append("It streams without any password -- usable, but anyone on this network can "
                                 "watch it. Set a password on the camera before installing.")
        report.advice.append(f"Get the exact stream URL with the password: probe --host {report.host}"
                             + (f" --onvif-port {report.onvif_port}" if report.onvif_port else ""))
    elif "silent" in statuses:
        report.verdict = "NEEDS TLS"
        report.advice.append("Use rtsps:// for this camera (or switch off 'RTSP over TLS' in its settings), "
                             "then run the full probe with the password.")
    elif report.rtsp:
        report.verdict = "LOCKED"
        report.advice.append("The camera runs an RTSP server but its firmware refuses local streaming "
                             "without even asking for a login, so no password will open it.")
        report.advice.append("Ask the vendor whether a setting or firmware enables ONVIF/RTSP for "
                             "NVR/third-party use; otherwise choose a model that lists ONVIF + RTSP.")
    else:
        report.verdict = "NO RTSP"
        report.advice.append("Nothing answers RTSP on the usual ports. Check the camera's settings for "
                             "RTSP/ONVIF, or choose a model that supports them.")

    if 6668 in report.open_ports:
        report.advice.append("Port 6668 is Tuya's cloud protocol: an app/cloud camera. These often keep "
                             "local video locked -- confirm before buying more of the same model.")
    stale = [a for a in report.onvif_addresses if f"//{report.host}:" not in a and f"//{report.host}/" not in a]
    if stale:
        advertised = re.search(r"//([^:/]+)", stale[0]).group(1)
        report.advice.append(f"ONVIF advertises {advertised} but the camera is at {report.host}: reserve "
                             f"{report.host} for it in the router (DHCP reservation) so software can find it.")
    return report


def check(host: str, mac: str | None = None) -> CameraReport:
    """Check one camera. `mac` is looked up from the ARP cache when not given."""
    ports = open_ports(host)        # also puts the camera in the ARP cache
    if mac is None:
        from .camera_config import arp_table
        mac = next((m for m, ip in arp_table().items() if ip == host), "")
    report = CameraReport(host=host, mac=mac, open_ports=ports)
    for port in (p for p in report.open_ports if p in RTSP_PORTS):
        finding = classify_rtsp(host, port)
        if finding:
            report.rtsp.append(finding)
    onvif_ports = [p for p in report.open_ports if p in ONVIF_PORTS]
    report.onvif_port, report.onvif_addresses = onvif_info(host, onvif_ports)
    return decide(report)


def scan() -> list[CameraReport]:
    """Every camera-looking device on this PC's active LAN subnets, each checked."""
    import ipaddress
    from .camera_config import arp_table, local_ipv4_networks, sweep_subnet

    nets = local_ipv4_networks()
    if not nets:
        return []
    sweep_subnet(timeout=15.0)
    by_ip: dict[str, str] = {}
    for mac, ip in arp_table().items():
        try:
            addr = ipaddress.IPv4Address(ip)
            if any(addr in net for _, net in nets):
                by_ip[ip] = mac
        except ValueError:
            pass
    for ip in ws_discovery():
        by_ip.setdefault(ip, "")
    with ThreadPoolExecutor(32) as pool:
        reports = list(pool.map(lambda ip: check(ip, by_ip[ip]), by_ip))
    return sorted((r for r in reports if r.looks_like_camera),
                  key=lambda r: tuple(int(x) for x in r.host.split(".")))


def format_report(report: CameraReport) -> list[str]:
    who = report.vendor
    lines = [f"{report.host}  {report.mac or ''}{('  ' + who) if who else ''}",
             f"  VERDICT : {report.verdict}"]
    named = [f"{p}" + (f" ({OTHER_PORTS[p]})" if p in OTHER_PORTS else "") for p in report.open_ports]
    lines.append(f"  ports   : {', '.join(named) or 'none of the usual camera ports'}")
    for finding in report.rtsp:
        server = f"  [{finding.server}]" if finding.server else ""
        lines.append(f"  RTSP {finding.port:<5}: {finding.detail}{server}")
    if report.onvif_port:
        lines.append(f"  ONVIF   : answers on port {report.onvif_port}")
    else:
        lines.append("  ONVIF   : no answer")
    for advice in report.advice:
        lines.append(f"  -> {advice}")
    return lines
