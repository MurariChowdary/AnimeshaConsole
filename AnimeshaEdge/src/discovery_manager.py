"""Centralised, thread-safe & cross-process-coordinated multi-camera IP discovery.

Solves dynamic DHCP / Wi-Fi restarts cleanly without per-camera redundant sweeps:
- Shares a MAC -> IP cache with configurable TTL across threads (in-memory) and
  across separate camera worker processes (via SQLite WAL cache & scan lease).
- Deduplicates simultaneous discovery requests so multiple cameras dropping at once
  share a single WS-Discovery + bounded subnet sweep.
- Handles non-/24 customer subnets via real interface prefix enumeration and detects
  host NIC/subnet changes automatically.
- Verifies MAC identity at any resolved IP before allowing RTSP reconnection so a
  camera never silently attaches to another physical device that reused an old IP.
- Enforces exponential backoff when a camera remains offline to avoid network flooding.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .camera_config import arp_table, local_ipv4_networks, normalise_mac, sweep_subnet
from .platform_compat import no_window_kwargs, ping_args

log = logging.getLogger("animesha.discovery")

DISCOVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS network_discovery_cache (
    mac         TEXT PRIMARY KEY,
    ip          TEXT NOT NULL,
    subnet_sig  TEXT,
    source      TEXT,
    verified_at REAL NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS network_discovery_lease (
    scope       TEXT PRIMARY KEY,
    owner_pid   INTEGER NOT NULL,
    started_at  REAL NOT NULL,
    finished_at REAL NOT NULL DEFAULT 0,
    expires_at  REAL NOT NULL
);
"""


def _probe_single_ip_arp(ip: str, timeout_ms: int = 200) -> None:
    """Ping a single IP once to ensure the OS ARP entry at `ip` is fresh."""
    import subprocess
    try:
        subprocess.run(
            ping_args(ip, timeout_ms=timeout_ms),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=1.0, **no_window_kwargs(),
        )
    except Exception:
        pass


def _ws_discovery_ips() -> dict[str, str]:
    try:
        from .camera_check import ws_discovery
        return ws_discovery(timeout=2.0)
    except Exception:
        return {}


@dataclass
class DiscoveryResult:
    ip: Optional[str]
    mac: str
    mode: str  # "fixed" | "mac"
    source: str  # "fixed" | "cache" | "arp" | "ws_discovery" | "sweep" | "none"
    verified: bool
    status: str  # Connected | Offline | Discovering | Reconnecting | IP Changed | Identity Mismatch | Stream Unavailable | Authentication Failed
    changed: bool = False
    previous_ip: Optional[str] = None
    error: Optional[str] = None
    sweep_executed: bool = False
    discovery_count: int = 0


class DiscoveryManager:
    """Shared thread-safe + cross-process MAC-to-IP cache & single-flight network discovery."""

    def __init__(
        self,
        cache_ttl_seconds: float = 30.0,
        arp_ttl_seconds: float = 4.0,
        min_sweep_interval: float = 6.0,
        lease_ttl_seconds: float = 20.0,
        base_offline_backoff: float = 5.0,
        max_offline_backoff: float = 120.0,
        max_sweep_concurrency: int = 32,
        arp_fn: Optional[Callable[[], Dict[str, str]]] = None,
        sweep_fn: Optional[Callable[[], None]] = None,
        ws_fn: Optional[Callable[[], Dict[str, str]]] = None,
        net_fn: Optional[Callable[[], list]] = None,
        probe_ip_fn: Optional[Callable[[str], None]] = None,
        onvif_serial_fn: Optional[Callable[[str, int, str, str], Optional[str]]] = None,
        time_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.cache_ttl_seconds = float(cache_ttl_seconds)
        self.arp_ttl_seconds = float(arp_ttl_seconds)
        self.min_sweep_interval = float(min_sweep_interval)
        self.lease_ttl_seconds = float(lease_ttl_seconds)
        self.base_offline_backoff = float(base_offline_backoff)
        self.max_offline_backoff = float(max_offline_backoff)
        self.max_sweep_concurrency = int(max_sweep_concurrency)

        self._arp_fn = arp_fn or arp_table
        self._sweep_fn = sweep_fn or (lambda: sweep_subnet(timeout=14.0, max_workers=self.max_sweep_concurrency))
        self._ws_fn = ws_fn or _ws_discovery_ips
        self._net_fn = net_fn or local_ipv4_networks
        self._probe_ip_fn = probe_ip_fn or _probe_single_ip_arp
        self._onvif_serial_fn = onvif_serial_fn
        self._now = time_fn or time.monotonic

        self._lock = threading.RLock()
        self._sweep_cond = threading.Condition(self._lock)
        self._sweep_in_flight = False
        self._last_sweep_at = -1e9
        self._last_subnet_sig: Optional[str] = None
        self._arp_cached_at = -1e9
        self._arp_cache: Dict[str, str] = {}
        # mac -> (ip, verified_monotonic, source, subnet_sig)
        self._cache: Dict[str, Tuple[str, float, str, str]] = {}
        # mac -> (failures, next_allowed_sweep_monotonic)
        self._offline_backoff: Dict[str, Tuple[int, float]] = {}
        self.total_sweeps = 0
        self.total_shared_hits = 0

    def subnet_signature(self) -> str:
        try:
            nets = self._net_fn()
            if not nets:
                return "none"
            return ",".join(sorted(f"{ip}/{net}" for ip, net in nets))
        except Exception:
            return "unknown"

    def _ensure_db_tables(self, db_path: Path | str | None) -> Optional[sqlite3.Connection]:
        if not db_path:
            return None
        try:
            p = Path(db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(p), timeout=8.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(DISCOVERY_SCHEMA)
            conn.commit()
            return conn
        except Exception:
            return None

    def _read_arp(self, force: bool = False) -> Dict[str, str]:
        with self._lock:
            now = self._now()
            if not force and (now - self._arp_cached_at) < self.arp_ttl_seconds and self._arp_cache:
                return dict(self._arp_cache)
        table = {normalise_mac(m): ip for m, ip in (self._arp_fn() or {}).items() if m and ip}
        with self._lock:
            self._arp_cache = table
            self._arp_cached_at = self._now()
            # Opportunistically refresh cache entries found in OS ARP
            sig = self._last_subnet_sig or self.subnet_signature()
            self._last_subnet_sig = sig
            t_now = self._arp_cached_at
            for mac, ip in table.items():
                self._cache[mac] = (ip, t_now, "arp", sig)
            return dict(table)

    def _sync_from_db_cache(self, db_path: Path | str | None, target_mac: str, current_sig: str) -> Optional[str]:
        conn = self._ensure_db_tables(db_path)
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT ip, subnet_sig, verified_at, source FROM network_discovery_cache WHERE mac = ?",
                (target_mac,),
            ).fetchone()
            if row:
                wall_age = time.time() - float(row["verified_at"])
                if wall_age <= self.cache_ttl_seconds and (not row["subnet_sig"] or row["subnet_sig"] == current_sig):
                    with self._lock:
                        self._cache[target_mac] = (row["ip"], self._now(), row["source"] or "db_cache", current_sig)
                    return row["ip"]
        except Exception:
            pass
        finally:
            conn.close()
        return None

    def _write_db_cache(self, db_path: Path | str | None, table: Dict[str, str], source: str, sig: str) -> None:
        conn = self._ensure_db_tables(db_path)
        if conn is None or not table:
            if conn:
                conn.close()
            return
        try:
            ts_epoch = time.time()
            ts_iso = datetime.now().isoformat(timespec="seconds")
            for mac, ip in table.items():
                nmac = normalise_mac(mac)
                conn.execute(
                    "INSERT INTO network_discovery_cache (mac, ip, subnet_sig, source, verified_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(mac) DO UPDATE SET ip=excluded.ip, subnet_sig=excluded.subnet_sig, "
                    "source=excluded.source, verified_at=excluded.verified_at, updated_at=excluded.updated_at",
                    (nmac, ip, sig, source, ts_epoch, ts_iso),
                )
            conn.commit()
        except Exception:
            pass
        finally:
            conn.close()

    def _invalidate_cache_on_subnet_change(self, db_path: Path | str | None) -> str:
        sig = self.subnet_signature()
        with self._lock:
            if self._last_subnet_sig is not None and sig != self._last_subnet_sig:
                log.info(f"Network interface/subnet change detected ({self._last_subnet_sig} -> {sig}); invalidating discovery cache.")
                self._cache.clear()
                self._arp_cache.clear()
                self._offline_backoff.clear()
                self._last_sweep_at = -1e9
            self._last_subnet_sig = sig
        return sig

    def verify_ip_identity(
        self,
        expected_mac: str,
        candidate_ip: str,
        probe_if_missing: bool = True,
        expected_onvif_serial: Optional[str] = None,
        onvif_port: int = 80,
        username: str = "",
        password: str = "",
    ) -> Tuple[bool, str]:
        """Verify that `candidate_ip` currently belongs to `expected_mac` (and serial if checked)."""
        nmac = normalise_mac(expected_mac)
        if probe_if_missing:
            self._probe_ip_fn(candidate_ip)
        table = self._read_arp(force=True)
        mac_at_ip = next((m for m, ip in table.items() if ip == candidate_ip), None)
        if mac_at_ip is not None and mac_at_ip != nmac:
            return False, f"Identity Mismatch: IP {candidate_ip} now belongs to MAC {mac_at_ip}, expected {nmac}"
        resolved_for_mac = table.get(nmac)
        if resolved_for_mac and resolved_for_mac != candidate_ip:
            return False, f"Identity Mismatch: MAC {nmac} is actually at {resolved_for_mac}, not {candidate_ip}"

        if expected_onvif_serial and self._onvif_serial_fn:
            try:
                serial = self._onvif_serial_fn(candidate_ip, onvif_port, username, password)
                if serial and serial != expected_onvif_serial:
                    return False, f"ONVIF Serial Mismatch at {candidate_ip}: got {serial}, expected {expected_onvif_serial}"
            except Exception:
                pass
        return True, "ok"

    def record_offline_failure(self, mac: str) -> float:
        nmac = normalise_mac(mac)
        with self._lock:
            fails, _ = self._offline_backoff.get(nmac, (0, 0.0))
            fails += 1
            delay = min(self.max_offline_backoff, self.base_offline_backoff * (2 ** max(0, fails - 1)))
            self._offline_backoff[nmac] = (fails, self._now() + delay)
            return delay

    def clear_offline_backoff(self, mac: str) -> None:
        nmac = normalise_mac(mac)
        with self._lock:
            self._offline_backoff.pop(nmac, None)

    def _run_deduplicated_discovery(
        self,
        target_mac: str,
        db_path: Path | str | None,
        sig: str,
        force: bool = False,
    ) -> Tuple[Dict[str, str], str, bool]:
        """Execute WS-Discovery + bounded subnet sweep once across concurrent threads/processes."""
        wait_only = False
        with self._lock:
            now = self._now()
            if self._sweep_in_flight:
                wait_only = True
                while self._sweep_in_flight:
                    self._sweep_cond.wait(timeout=20.0)
                self.total_shared_hits += 1
                return dict(self._arp_cache), "shared_sweep", False
            if not force and (now - self._last_sweep_at) < self.min_sweep_interval:
                self.total_shared_hits += 1
                return dict(self._arp_cache), "recent_sweep", False
            self._sweep_in_flight = True

        # Cross-process SQLite lease check (deduplicate sweeps between worker processes)
        did_sweep = False
        source_tag = "arp"
        try:
            conn = self._ensure_db_tables(db_path)
            is_leader = True
            if conn is not None:
                try:
                    t_epoch = time.time()
                    row = conn.execute(
                        "SELECT owner_pid, started_at, finished_at, expires_at FROM network_discovery_lease WHERE scope = 'lan'"
                    ).fetchone()
                    if row and row["owner_pid"] != os.getpid():
                        if float(row["expires_at"]) > t_epoch and float(row["finished_at"]) == 0:
                            is_leader = False
                        elif not force and (t_epoch - float(row["finished_at"])) < self.min_sweep_interval:
                            is_leader = False
                    if is_leader:
                        conn.execute(
                            "INSERT INTO network_discovery_lease (scope, owner_pid, started_at, finished_at, expires_at) "
                            "VALUES ('lan', ?, ?, 0, ?) "
                            "ON CONFLICT(scope) DO UPDATE SET owner_pid=excluded.owner_pid, started_at=excluded.started_at, finished_at=0, expires_at=excluded.expires_at",
                            (os.getpid(), t_epoch, t_epoch + self.lease_ttl_seconds),
                        )
                        conn.commit()
                except Exception:
                    is_leader = True
                finally:
                    conn.close()

            if not is_leader:
                # Wait briefly for peer process sweep to finish, then read shared cache & ARP
                deadline = time.monotonic() + 18.0
                while time.monotonic() < deadline:
                    c2 = self._ensure_db_tables(db_path)
                    if c2:
                        try:
                            r2 = c2.execute("SELECT finished_at, expires_at FROM network_discovery_lease WHERE scope='lan'").fetchone()
                            if not r2 or float(r2["finished_at"]) > 0 or float(r2["expires_at"]) <= time.time():
                                break
                        finally:
                            c2.close()
                    time.sleep(0.25)
                self.total_shared_hits += 1
                table = self._read_arp(force=True)
                db_ip = self._sync_from_db_cache(db_path, target_mac, sig)
                if db_ip:
                    table.setdefault(target_mac, db_ip)
                return table, "shared_process_sweep", False

            # Leader path: 1) WS-Discovery multicast probe first (fast, zero-sweep)
            try:
                ws_map = self._ws_fn() or {}
            except Exception:
                ws_map = {}
            table = self._read_arp(force=True)
            if target_mac in table:
                source_tag = "ws_discovery" if ws_map else "arp"
                self._write_db_cache(db_path, table, source_tag, sig)
                return table, source_tag, False

            # 2) Bounded concurrency ping sweep across active NIC CIDR subnets
            log.info(f"Network discovery sweep initiated on {sig} (leader PID {os.getpid()})")
            self._sweep_fn()
            did_sweep = True
            with self._lock:
                self.total_sweeps += 1
                self._last_sweep_at = self._now()
            table = self._read_arp(force=True)
            source_tag = "sweep"
            self._write_db_cache(db_path, table, source_tag, sig)
            return table, source_tag, did_sweep
        finally:
            conn_done = self._ensure_db_tables(db_path)
            if conn_done is not None:
                try:
                    conn_done.execute(
                        "UPDATE network_discovery_lease SET finished_at=?, expires_at=? WHERE scope='lan' AND owner_pid=?",
                        (time.time(), time.time(), os.getpid()),
                    )
                    conn_done.commit()
                except Exception:
                    pass
                finally:
                    conn_done.close()
            with self._lock:
                self._sweep_in_flight = False
                self._sweep_cond.notify_all()

    def resolve_camera(
        self,
        slot: str,
        mac: Optional[str],
        fixed_host: Optional[str] = None,
        previous_ip: Optional[str] = None,
        scan: bool = False,
        force_refresh: bool = False,
        manual_rediscover: bool = False,
        db_path: Path | str | None = None,
        expected_serial: Optional[str] = None,
    ) -> DiscoveryResult:
        """Resolve current verified IP for a camera without ever altering fixed-IP config."""
        if fixed_host and fixed_host.strip():
            fip = fixed_host.strip()
            return DiscoveryResult(
                ip=fip,
                mac=normalise_mac(mac) if mac else "",
                mode="fixed",
                source="fixed",
                verified=True,
                status="Connected",
                changed=False,
                previous_ip=previous_ip,
            )

        if not mac or not mac.strip():
            return DiscoveryResult(
                ip=None, mac="", mode="mac", source="none",
                verified=False, status="Offline",
                error="No MAC address or Fixed IP configured.",
            )

        nmac = normalise_mac(mac)
        sig = self._invalidate_cache_on_subnet_change(db_path)

        # 1. Fast cache / OS ARP lookup when not forcing a fresh recovery scan
        if not force_refresh and not manual_rediscover:
            with self._lock:
                cached = self._cache.get(nmac)
                if cached and (self._now() - cached[1]) < self.cache_ttl_seconds and cached[3] == sig:
                    cip = cached[0]
                    # Confirm no conflict inside current in-memory ARP cache
                    conflict = next((m for m, ip in self._arp_cache.items() if ip == cip and m != nmac), None)
                    if not conflict:
                        return DiscoveryResult(
                            ip=cip, mac=nmac, mode="mac", source=cached[2],
                            verified=True, status="IP Changed" if (previous_ip and previous_ip != cip) else "Connected",
                            changed=bool(previous_ip and previous_ip != cip), previous_ip=previous_ip,
                        )
            arp_now = self._read_arp(force=False)
            if nmac in arp_now:
                cip = arp_now[nmac]
                return DiscoveryResult(
                    ip=cip, mac=nmac, mode="mac", source="arp",
                    verified=True, status="IP Changed" if (previous_ip and previous_ip != cip) else "Connected",
                    changed=bool(previous_ip and previous_ip != cip), previous_ip=previous_ip,
                )
            db_ip = self._sync_from_db_cache(db_path, nmac, sig)
            if db_ip:
                return DiscoveryResult(
                    ip=db_ip, mac=nmac, mode="mac", source="cache",
                    verified=True, status="IP Changed" if (previous_ip and previous_ip != db_ip) else "Connected",
                    changed=bool(previous_ip and previous_ip != db_ip), previous_ip=previous_ip,
                )

        if not scan and not force_refresh and not manual_rediscover:
            return DiscoveryResult(
                ip=None, mac=nmac, mode="mac", source="none",
                verified=False, status="Offline", previous_ip=previous_ip,
                error=f"MAC {nmac} not found in ARP cache (scan=False).",
            )

        # 2. Check exponential offline backoff (skip hammering network unless manual rediscover)
        if not manual_rediscover:
            with self._lock:
                _, next_allowed = self._offline_backoff.get(nmac, (0, 0.0))
                if self._now() < next_allowed:
                    # Still inspect fresh ARP table passively in case another camera's sweep populated it
                    arp_now = self._read_arp(force=True)
                    if nmac in arp_now:
                        cip = arp_now[nmac]
                        ok_id, err_id = self.verify_ip_identity(nmac, cip, probe_if_missing=False, expected_onvif_serial=expected_serial)
                        if ok_id:
                            self.clear_offline_backoff(nmac)
                            return DiscoveryResult(
                                ip=cip, mac=nmac, mode="mac", source="arp",
                                verified=True,
                                status="IP Changed" if (previous_ip and previous_ip != cip) else "Connected",
                                changed=bool(previous_ip and previous_ip != cip),
                                previous_ip=previous_ip,
                            )
                    return DiscoveryResult(
                        ip=None, mac=nmac, mode="mac", source="none",
                        verified=False, status="Offline", previous_ip=previous_ip,
                        error=f"Camera MAC {nmac} offline; awaiting next discovery backoff window.",
                    )

        # 3. Single-flight deduplicated WS-Discovery + CIDR sweep
        table, src_tag, did_sweep = self._run_deduplicated_discovery(nmac, db_path, sig, force=manual_rediscover or force_refresh)
        cip = table.get(nmac)
        if not cip:
            delay = self.record_offline_failure(nmac)
            mismatch_msg = None
            if previous_ip:
                owner = next((m for m, ip in table.items() if ip == previous_ip and m != nmac), None)
                if owner:
                    mismatch_msg = f"Identity Mismatch: previous IP {previous_ip} now belongs to MAC {owner}"
            return DiscoveryResult(
                ip=None, mac=nmac, mode="mac", source=src_tag,
                verified=False,
                status="Identity Mismatch" if mismatch_msg else "Offline",
                previous_ip=previous_ip,
                error=mismatch_msg or f"Camera MAC {nmac} not reachable on {sig} (retry backoff {int(delay)}s).",
                sweep_executed=did_sweep,
                discovery_count=self.total_sweeps,
            )

        ok_id, err_id = self.verify_ip_identity(nmac, cip, probe_if_missing=False, expected_onvif_serial=expected_serial)
        if not ok_id:
            delay = self.record_offline_failure(nmac)
            return DiscoveryResult(
                ip=None, mac=nmac, mode="mac", source=src_tag,
                verified=False, status="Identity Mismatch",
                previous_ip=previous_ip, error=f"{err_id} (backoff {int(delay)}s)",
                sweep_executed=did_sweep,
                discovery_count=self.total_sweeps,
            )

        self.clear_offline_backoff(nmac)
        changed = bool(previous_ip and previous_ip != cip)
        return DiscoveryResult(
            ip=cip, mac=nmac, mode="mac", source=src_tag,
            verified=True,
            status="IP Changed" if changed else "Connected",
            changed=changed,
            previous_ip=previous_ip,
            sweep_executed=did_sweep,
            discovery_count=self.total_sweeps,
        )


_DEFAULT_MANAGER: Optional[DiscoveryManager] = None
_MANAGER_LOCK = threading.Lock()


def get_discovery_manager() -> DiscoveryManager:
    global _DEFAULT_MANAGER
    with _MANAGER_LOCK:
        if _DEFAULT_MANAGER is None:
            _DEFAULT_MANAGER = DiscoveryManager()
        return _DEFAULT_MANAGER


def set_discovery_manager(manager: Optional[DiscoveryManager]) -> None:
    """Override the singleton DiscoveryManager (useful for testing or custom network providers)."""
    global _DEFAULT_MANAGER
    with _MANAGER_LOCK:
        _DEFAULT_MANAGER = manager
