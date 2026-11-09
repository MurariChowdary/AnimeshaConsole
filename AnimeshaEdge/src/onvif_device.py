"""ONVIF device identity -- ask the camera itself who it is.

`cv2.VideoCapture` only ever sees decoded frames; it has no channel back to
the camera's own metadata, and neither does anything else in this codebase
(see camera.py). An RTSP URL's host/IP is not a stable identity -- it changes
on a DHCP renewal or a re-cabled switch port -- and a `--camera-id` CLI flag
is a label a person has to remember to set correctly, and differently, on
every camera's launch command. ONVIF's `GetDeviceInformation` call answers
"which physical camera is this" from the camera itself, independent of
network position: manufacturer, model, firmware, and -- the part worth
having -- a serial number that survives a reboot, an IP change, or a
forgotten flag.

This speaks raw SOAP over HTTP with the standard library only -- no `zeep`,
`suds`, or `requests` -- consistent with this project's three declared
dependencies (opencv-python, numpy, scipy; see requirements.txt). WS-Security
UsernameToken digest auth is done by hand for the same reason: it's a dozen
lines (nonce + timestamp + sha1) and every ONVIF camera accepts it, normally
under the same credentials as the RTSP stream.
"""

from __future__ import annotations

import base64
import hashlib
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

DEFAULT_PORT = 80
DEFAULT_PATH = "/onvif/device_service"
DEFAULT_TIMEOUT = 5.0

# SOAP 1.2's `action` parameter, restated in the Content-Type header. Most
# ONVIF stacks (nearly every camera, CP Plus included, runs gSOAP) validate
# this strictly and answer 400 Bad Request if it's missing or wrong -- even
# though the same action already appears on the <GetDeviceInformation> body
# element itself. Belt and suspenders, because gSOAP checks the belt.
_GET_DEVICE_INFORMATION_ACTION = "http://www.onvif.org/ver10/device/wsdl/GetDeviceInformation"
_GET_SYSTEM_DATE_TIME_ACTION = "http://www.onvif.org/ver10/device/wsdl/GetSystemDateAndTime"

_INFO_FIELDS = ("Manufacturer", "Model", "FirmwareVersion", "SerialNumber", "HardwareId")
_DATETIME_FIELDS = ("Year", "Month", "Day", "Hour", "Minute", "Second")


class OnvifError(RuntimeError):
    pass


@dataclass(frozen=True)
class DeviceInfo:
    manufacturer: str = ""
    model: str = ""
    firmware_version: str = ""
    serial_number: str = ""
    hardware_id: str = ""

    def camera_id(self) -> str | None:
        """A stable identifier, if the camera gave us one worth using."""
        if self.serial_number:
            return self.serial_number
        if self.manufacturer or self.model:
            # Not unique across two identical units, but still tied to the
            # hardware rather than the network -- only reached when the
            # camera has no serial number to give at all.
            slug = f"{self.manufacturer}-{self.model}".strip("-").replace(" ", "_")
            return slug or None
        return None


def _security_header(username: str, password: str, created: datetime) -> str:
    nonce = uuid.uuid4().bytes
    created_text = created.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(
        hashlib.sha1(nonce + created_text.encode("ascii") + password.encode("utf-8")).digest()
    ).decode("ascii")
    nonce_b64 = base64.b64encode(nonce).decode("ascii")
    return f"""<Security xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
      <UsernameToken>
        <Username>{username}</Username>
        <Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>
        <Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce_b64}</Nonce>
        <Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created_text}</Created>
      </UsernameToken>
    </Security>"""


def _envelope(username: str | None, password: str | None, created: datetime | None = None) -> str:
    header = ""
    if username and password:
        header = _security_header(username, password, created or datetime.now(timezone.utc))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">
  <s:Header>{header}</s:Header>
  <s:Body>
    <GetDeviceInformation xmlns="http://www.onvif.org/ver10/device/wsdl"/>
  </s:Body>
</s:Envelope>"""


def get_system_date_time(
    host: str,
    port: int = DEFAULT_PORT,
    path: str = DEFAULT_PATH,
    timeout: float = DEFAULT_TIMEOUT,
) -> datetime:
    """The camera's own idea of the current UTC time -- unauthenticated.

    Needed because WS-Security's digest auth is time-windowed: a camera
    checks the request's `Created` timestamp against its own clock and
    rejects anything too far off as a replay, and a camera fresh out of the
    box with no NTP configured is routinely minutes, hours, or years wrong.
    That surfaces as `ter:NotAuthorized` / "Wsse authorized time check
    failed" even with the exactly correct username and password. Reading the
    camera's own clock first and stamping the real request with *its*
    answer, instead of this machine's correct time, works around that
    without needing the camera's clock fixed.
    """
    body = f"""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">
  <s:Body>
    <GetSystemDateAndTime xmlns="http://www.onvif.org/ver10/device/wsdl"/>
  </s:Body>
</s:Envelope>""".encode("utf-8")
    request = urllib.request.Request(
        f"http://{host}:{port}{path}",
        data=body,
        method="POST",
        headers={
            "Content-Type": (
                "application/soap+xml; charset=utf-8; "
                f'action="{_GET_SYSTEM_DATE_TIME_ACTION}"'
            ),
            "Content-Length": str(len(body)),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
        root = ElementTree.fromstring(payload)
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise OnvifError(f"GetSystemDateAndTime from {host}:{port} failed: {error}") from error
    except ElementTree.ParseError as error:
        raise OnvifError(
            f"GetSystemDateAndTime reply from {host}:{port} was not valid XML: {error}"
        ) from error

    fields: dict[str, str] = {}
    for utc_element in root.iter():
        if _local(utc_element.tag) == "UTCDateTime":
            fields = {
                _local(child.tag): (child.text or "")
                for parent in utc_element
                for child in parent
                if _local(child.tag) in _DATETIME_FIELDS
            }
            break
    try:
        return datetime(
            int(fields["Year"]), int(fields["Month"]), int(fields["Day"]),
            int(fields["Hour"]), int(fields["Minute"]), int(fields["Second"]),
            tzinfo=timezone.utc,
        )
    except (KeyError, ValueError) as error:
        raise OnvifError(
            f"{host}:{port} answered GetSystemDateAndTime with no usable UTCDateTime"
        ) from error


def _local(tag: str) -> str:
    """Strip the namespace off an ElementTree tag: '{ns}Foo' -> 'Foo'."""
    return tag.rsplit("}", 1)[-1]


def get_device_info(
    host: str,
    port: int = DEFAULT_PORT,
    username: str | None = None,
    password: str | None = None,
    path: str = DEFAULT_PATH,
    timeout: float = DEFAULT_TIMEOUT,
) -> DeviceInfo:
    """GetDeviceInformation over ONVIF SOAP.

    Raises OnvifError on any failure -- unreachable host, a device that isn't
    speaking ONVIF at this path, wrong credentials, or a malformed reply.
    """
    created = datetime.now(timezone.utc)
    if username and password:
        try:
            # See get_system_date_time()'s docstring: an authenticated
            # request stamped with our own (correct) clock fails against a
            # camera whose own clock is wrong, which is common out of the
            # box. Ask the camera what time it thinks it is and use that
            # instead -- if this fails too, fall back to our own clock and
            # let the real request's error speak for itself.
            created = get_system_date_time(host, port=port, path=path, timeout=timeout)
        except OnvifError:
            pass

    url = f"http://{host}:{port}{path}"
    body = _envelope(username, password, created).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": (
                "application/soap+xml; charset=utf-8; "
                f'action="{_GET_DEVICE_INFORMATION_ACTION}"'
            ),
            "Content-Length": str(len(body)),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise OnvifError(f"ONVIF request to {host}:{port} failed: {error}") from error

    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as error:
        raise OnvifError(f"ONVIF reply from {host}:{port} was not valid XML: {error}") from error

    fields = {
        _local(element.tag): (element.text or "").strip()
        for element in root.iter()
        if _local(element.tag) in _INFO_FIELDS
    }
    if not fields:
        raise OnvifError(
            f"{host}:{port}{path} answered but not with device information -- "
            f"is this camera's ONVIF service actually there?"
        )

    return DeviceInfo(
        manufacturer=fields.get("Manufacturer", ""),
        model=fields.get("Model", ""),
        firmware_version=fields.get("FirmwareVersion", ""),
        serial_number=fields.get("SerialNumber", ""),
        hardware_id=fields.get("HardwareId", ""),
    )


def host_from_source(source: str) -> str | None:
    """The host out of an rtsp(s)://user:pass@host:port/... URL.

    None for a bare device index or a video file path -- neither has a
    network address, so there is nothing for ONVIF to talk to.
    """
    if source.isdigit():
        return None
    hostname = urlsplit(source).hostname
    return hostname


def credentials_from_source(source: str) -> tuple[str | None, str | None]:
    """The same username/password already embedded in --source, for ONVIF
    auth -- cameras normally gate both services with the one login.

    `urlsplit().username/.password` hand back the raw netloc substring
    un-decoded -- an RTSP URL commonly percent-encodes the password (`@` ->
    `%40`, see .env.example), and FFmpeg's own URL parser decodes that before
    it ever reaches the camera. ONVIF's digest needs the same *plaintext*
    password FFmpeg used, not the encoded form, or the digest simply won't
    match what the camera computes.
    """
    parts = urlsplit(source)
    username = unquote(parts.username) if parts.username is not None else None
    password = unquote(parts.password) if parts.password is not None else None
    return username, password


def resolve_camera_id(
    source: str,
    fallback: str,
    port: int = DEFAULT_PORT,
    path: str = DEFAULT_PATH,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[str, DeviceInfo | None]:
    """The camera's own ONVIF serial number, or `fallback`.

    Falls back silently (no exception) when the source has no network host
    (a local webcam or a video file), the camera doesn't speak ONVIF at this
    port/path, or it's simply unreachable -- auto-detection is a convenience,
    not something a run should die over.
    """
    host = host_from_source(source)
    if host is None:
        return fallback, None
    username, password = credentials_from_source(source)
    try:
        info = get_device_info(
            host, port=port, username=username, password=password, path=path, timeout=timeout
        )
    except OnvifError:
        return fallback, None
    return info.camera_id() or fallback, info
