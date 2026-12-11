"""Main QnapClient — async Python client for QNAP NAS."""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any, Literal, Self
from xml.etree import ElementTree

import aiohttp
import xmltodict

from .exceptions import (
    QnapAPIError,
    QnapAuthError,
    QnapConnectionError,
    QnapPermissionError,
    QnapPowerOutcomeUnknown,
    QnapPowerRejectedError,
    QnapTimeoutError,
)
from .models import (
    CpuStats,
    DriveHealth,
    ExternalDrive,
    FanStatus,
    FirmwareUpdate,
    MemoryStats,
    NasData,
    NetworkInterface,
    PowerSupply,
    StoragePool,
    SystemHealth,
    SystemInfo,
    VolumeStats,
)

_LOGGER = logging.getLogger(__name__)


class QnapClient:
    """Async client for the QNAP NAS CGI API.

    Designed for use in Home Assistant custom integrations but general-purpose.

    Usage::

        async with QnapClient("192.168.1.10", 8080, "admin", "pass") as client:
            data = await client.get_all()
    """

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        ssl: bool = False,
        verify_ssl: bool = True,
        timeout: int = 10,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._ssl = ssl
        self._verify_ssl = verify_ssl
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._provided_session = session

        self._scheme = "https" if ssl else "http"
        self._base = f"{self._scheme}://{host}:{port}"
        self._session: aiohttp.ClientSession | None = None
        self._sid: str | None = None
        self._relogin_lock = asyncio.Lock()
        self._power_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    async def __aenter__(self) -> Self:
        try:
            await self.login()
        except BaseException:
            await self.close(logout=False)
            raise
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self, *, logout: bool = True) -> None:
        """Close an owned session, optionally without network I/O.

        A supplied HTTP session is never closed. Use ``logout=False`` when
        the NAS may already be unreachable, so closing the client sends no
        further request.
        """
        try:
            if logout:
                await self.logout()
        finally:
            self._sid = None
            if self._provided_session is None and self._session is not None:
                await self._session.close()
                self._session = None

    # ------------------------------------------------------------------
    # Session / auth
    # ------------------------------------------------------------------

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._provided_session is not None:
            return self._provided_session
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(ssl=self._verify_ssl)
            self._session = aiohttp.ClientSession(
                connector=connector, timeout=self._timeout
            )
        return self._session

    @property
    def _active_session(self) -> aiohttp.ClientSession:
        session = self._provided_session or self._session
        if session is None or session.closed:
            raise QnapConnectionError("No active HTTP session — call login() first")
        return session

    async def login(self) -> None:
        """Authenticate and store the session ID (authSid)."""
        self._sid = None
        pwd_b64 = base64.b64encode(self._password.encode()).decode()
        text = await self._request(
            "POST",
            f"{self._base}/cgi-bin/authLogin.cgi",
            data={"user": self._username, "pwd": pwd_b64},
        )

        root = self._root(text)
        if str(root.get("authPassed", "0")) != "1":
            raise QnapAuthError("Login failed — check username and password")
        sid = root.get("authSid")
        if not isinstance(sid, str) or not sid:
            raise QnapAuthError("Login succeeded but no authSid in response")

        self._sid = sid
        _LOGGER.debug("Logged in to QNAP")

    async def logout(self) -> None:
        """Invalidate the current session."""
        if self._sid is None:
            return
        try:
            await self._get(
                "/cgi-bin/authLogin.cgi", params={"logout": "1"}, allow_relogin=False
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Logout request failed, ignoring: %s", exc)
        finally:
            self._sid = None

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    async def _get(
        self,
        path: str,
        params: dict[str, str] | None = None,
        *,
        allow_relogin: bool = True,
    ) -> str:
        """GET a URL, appending the session SID, return response text.

        See ``_with_relogin_retry`` for the retry behavior.
        """
        if self._sid is None:
            raise QnapAuthError("Not logged in — call login() first")
        return await self._with_relogin_retry(
            lambda: self._get_once(path, params), allow_relogin=allow_relogin
        )

    async def _with_relogin_retry(
        self, make_call: Any, *, allow_relogin: bool = True
    ) -> str:
        """Run ``make_call()``, retrying once after a fresh login on a 401.

        QNAP sessions can be rejected for reasons that have nothing to do
        with the caller's credentials being wrong — a delegated System
        Monitoring account's session churns against some charts (see
        disforw/python-qnap#1) — so a single transparent retry avoids
        surfacing a spurious auth error on an otherwise healthy account.
        Genuinely bad credentials still fail on the retry's own login()
        call, so this never masks a real auth problem, and it never loops:
        exactly one retry, then whatever happens, happens.

        ``make_call`` is a zero-argument callable (typically a lambda) that
        performs one request attempt; it is called again, fresh, on retry —
        this matters for callers like ContainerStationClient that build a
        Bearer header from the current SID, which only has the new value
        once ``make_call`` is invoked again after the re-login.

        ``allow_relogin=False`` skips the retry entirely — used by
        logout(), where re-authenticating just to immediately log out
        again is pointless.
        """
        try:
            return await make_call()
        except QnapAuthError:
            if not allow_relogin:
                raise
            async with self._relogin_lock:
                # Another concurrent call may have already fixed this while
                # we were waiting for the lock.
                if self._sid is None:
                    await self.login()
            return await make_call()

    async def _get_once(self, path: str, params: dict[str, str] | None) -> str:
        """Single GET attempt, no retry. Callers needing retry use _get()."""
        all_params = dict(params or {})
        all_params["sid"] = self._sid
        return await self._request(
            "GET",
            f"{self._base}{path}",
            session=self._active_session,
            params=all_params,
        )

    def _check_status(self, status: int) -> None:
        """Raise typed, sanitized exceptions — no response URLs, headers or bodies."""
        if status == 401:
            self._sid = None
            raise QnapAuthError("Authentication rejected (HTTP 401)")
        if status == 403:
            raise QnapPermissionError("Permission denied (HTTP 403)")
        if not 200 <= status < 300:
            raise QnapAPIError(
                f"QNAP request failed (HTTP {status})", http_status=status
            )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        session: aiohttp.ClientSession | None = None,
        **kwargs: Any,
    ) -> str:
        """Send one request and sanitize failures from credential-bearing URLs.

        Centralizes every HTTP call the client and ContainerStationClient
        make: consistent timeout/SSL handling, no redirects (a misbehaving
        or compromised redirect target must never receive the session ID
        that _get() carries in its query string), and status/exception
        handling that never lets a raw aiohttp exception — which can carry
        the full request URL — escape to a caller or a log line.
        """
        if session is None:
            session = await self._ensure_session()
        if session.closed:
            raise QnapConnectionError("HTTP session is closed")
        try:
            async with session.request(
                method,
                url,
                timeout=self._timeout,
                ssl=self._verify_ssl,
                allow_redirects=False,
                raise_for_status=False,
                **kwargs,
            ) as resp:
                self._check_status(resp.status)
                return await resp.text()
        except aiohttp.ClientResponseError as exc:
            # Can carry the request URL and headers; classify by status only.
            try:
                self._check_status(exc.status)
            except (QnapAuthError, QnapPermissionError, QnapAPIError) as error:
                raise error from None
            raise QnapAPIError("Invalid HTTP response") from None
        except TimeoutError:
            raise QnapTimeoutError("QNAP request timed out") from None
        except aiohttp.ClientError:
            raise QnapConnectionError(
                "QNAP connection failed or was interrupted"
            ) from None
        except UnicodeError:
            # A non-UTF-8 response (seen live: disforw/qnap#20, QTS 5.2.10 on
            # a TS-230) used to crash setup outright with a raw traceback.
            # This turns it into a clean, catchable, typed error instead —
            # it does not recover the data, which stays an honest unknown.
            raise QnapAPIError("QNAP response could not be decoded") from None

    @staticmethod
    def _parse_xml(text: str) -> dict[str, Any]:
        try:
            return xmltodict.parse(text)  # type: ignore[no-any-return]
        except Exception:  # noqa: BLE001
            # The parser's own error can quote the offending text, which may
            # include response content; omit it rather than leak it.
            raise QnapAPIError("Failed to parse XML response") from None

    def _root(self, text: str) -> dict[str, Any]:
        return self._parse_xml(text).get("QDocRoot", {})

    async def _power_action(self, action: Literal["shutdown", "restart"]) -> None:
        """Send one power request and inspect its response without retrying."""
        async with self._power_lock:
            sid = self._sid
            if sid is None:
                raise QnapAuthError("Not logged in — call login() first")

            # Consume the SID before yielding so logout cannot reuse it
            # while QTS is processing the power request.
            self._sid = None
            try:
                response = await self._request(
                    "POST",
                    f"{self._base}/cgi-bin/sys/sysRequest.cgi",
                    params={
                        "sid": sid,
                        "subfunc": "power_mgmt",
                        "apply": action,
                    },
                )
            except QnapTimeoutError:
                raise QnapPowerOutcomeUnknown(
                    "Power request outcome is unknown after a timeout",
                    reason="timeout",
                ) from None
            except QnapConnectionError:
                raise QnapPowerOutcomeUnknown(
                    "Power request outcome is unknown after a connection failure",
                    reason="connection_failure",
                ) from None
            except QnapAPIError as error:
                if error.http_status is not None and 400 <= error.http_status < 500:
                    raise
                raise QnapPowerOutcomeUnknown(
                    "Power request outcome is unknown after an unexpected response",
                    reason="http_response"
                    if error.http_status is not None
                    else "invalid_response",
                    http_status=error.http_status,
                ) from None
            finally:
                # Clear local authentication on cancellation as on any outcome.
                self._sid = None

            if not response.strip():
                raise QnapPowerOutcomeUnknown(
                    "QTS returned an empty power response", reason="empty_response"
                )
            try:
                if "<!DOCTYPE" in response or "<!ENTITY" in response:
                    raise ElementTree.ParseError("Unsupported declaration")
                root = ElementTree.fromstring(response)
            except ElementTree.ParseError:
                raise QnapPowerOutcomeUnknown(
                    "QTS returned an invalid power response", reason="invalid_response"
                ) from None
            if root.tag != "QDocRoot":
                raise QnapPowerOutcomeUnknown(
                    "QTS returned an unexpected power response document",
                    reason="unexpected_document",
                )

            auth_nodes = list(root.iter("authPassed"))
            result_nodes = list(root.iter("setting_result"))
            if (
                len(auth_nodes) == 1
                and len(result_nodes) <= 1
                and all(
                    node in root and not node.attrib and len(node) == 0
                    for node in auth_nodes + result_nodes
                )
                and root.find(".//PermissionDeny") is None
                and root.find(".//errorValue") is None
                and all(not node.tag.startswith("{") for node in root.iter())
            ):
                auth_passed = (auth_nodes[0].text or "").strip()
                setting_result = (
                    (result_nodes[0].text or "").strip() if result_nodes else None
                )
                # Known QTS acknowledgement format. It says nothing about
                # whether the NAS completed the physical transition.
                if auth_passed == "1" and setting_result == "0":
                    return
                if auth_passed == "1" and setting_result == "-1":
                    raise QnapPowerRejectedError(
                        "QTS reported a negative power setting result",
                        reason="setting_failed",
                    )
                if auth_passed == "0" and not result_nodes:
                    # The CGI uses this response for both session and permission
                    # rejection before dispatching the power action.
                    raise QnapPowerRejectedError(
                        "QTS rejected authentication or power permissions",
                        reason="authentication_or_permission",
                    )
            raise QnapPowerOutcomeUnknown(
                "QTS returned XML with an unrecognized power acknowledgement",
                reason="unrecognized_response",
            )

    async def shutdown(self) -> None:
        """Request shutdown through the authenticated QTS power CGI.

        Returns after a recognized CGI acknowledgement. Check the device
        separately for completion. Raises QnapPowerRejectedError for a known
        CGI rejection and QnapPowerOutcomeUnknown when acceptance is unclear.
        For an uncertain outcome, check the device's state before requesting
        another power operation.

        The client does not retry. If you supply an HTTP session, configure
        its middleware to exclude the power POST from retries. Run this
        operation without concurrent calls on this instance. Use a dedicated
        client if monitoring runs concurrently.

        The local SID is discarded, so log in again before making another
        request. QTS workload checks remain the caller's responsibility.
        """
        await self._power_action("shutdown")

    async def reboot(self) -> None:
        """Request reboot through the authenticated QTS power CGI.

        Returns after a recognized CGI acknowledgement. Check the device
        separately for completion. Raises QnapPowerRejectedError for a known
        CGI rejection and QnapPowerOutcomeUnknown when acceptance is unclear.
        For an uncertain outcome, check the device's state before requesting
        another power operation.

        The client does not retry. If you supply an HTTP session, configure
        its middleware to exclude the power POST from retries. Run this
        operation without concurrent calls on this instance. Use a dedicated
        client if monitoring runs concurrently.

        The local SID is discarded, so log in again before making another
        request. QTS workload checks remain the caller's responsibility.
        """
        await self._power_action("restart")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_system_info(self) -> SystemInfo:
        """Return basic NAS system information."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "hd": "no", "multicpu": "1"},
        )
        root = self._root(text)

        # qnapstats-style: data lives under func/ownContent/root
        inner = root.get("func", {}).get("ownContent", {}).get("root", root)
        model_info = root.get("model", {})
        firmware_info = root.get("firmware", {})

        uptime_seconds = 0
        try:
            days = int(inner.get("uptime_day", 0))
            hours = int(inner.get("uptime_hour", 0))
            minutes = int(inner.get("uptime_min", 0))
            seconds = int(inner.get("uptime_sec", 0))
            uptime_seconds = days * 86400 + hours * 3600 + minutes * 60 + seconds
        except (ValueError, TypeError):
            pass

        system_temp: int | None = None
        try:
            raw_temp = inner.get("sys_tempc")
            if raw_temp is not None:
                system_temp = int(raw_temp)
        except (ValueError, TypeError):
            pass

        return SystemInfo(
            model=model_info.get("displayModelName", inner.get("model_name", "")),
            name=inner.get("server_name", root.get("hostname", "")),
            serial_number=inner.get("serial_number", root.get("serialNumber", "")),
            firmware_version=firmware_info.get("version", root.get("version", "")),
            uptime_seconds=uptime_seconds,
            system_temp=system_temp,
        )

    async def get_system_health(self) -> SystemHealth:
        """Return overall system health status."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "sysHealth": "1"},
        )
        root = self._root(text)
        # Most firmwares (QTS 5.2.x on at least TS-464eU) nest this under
        # func/ownContent/sysHealth rather than at the document root.
        inner = root.get("func", {}).get("ownContent", {})
        status = (
            inner.get("sysHealth", {}).get("status")
            or root.get("sysHealth", {}).get("status")
            or "Unknown"
        )
        return SystemHealth(status=status)

    async def get_cpu_stats(self) -> CpuStats:
        """Return current CPU usage percentage and temperature."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "hd": "no", "multicpu": "1"},
        )
        root = self._root(text)
        inner = root.get("func", {}).get("ownContent", {}).get("root", root)

        cpu_usage_str = inner.get(
            "cpu_usage", root.get("cpu", {}).get("cpu_usage", "0")
        )
        try:
            cpu_usage = float(str(cpu_usage_str).rstrip("%"))
        except (ValueError, TypeError):
            cpu_usage = 0.0

        cpu_temp: int | None = None
        try:
            raw_temp = inner.get("cpu_tempc")
            if raw_temp is not None:
                cpu_temp = int(raw_temp)
        except (ValueError, TypeError):
            pass

        return CpuStats(usage_percent=cpu_usage, cpu_temp=cpu_temp)

    async def get_memory_stats(self) -> MemoryStats:
        """Return RAM stats in megabytes."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi", {"subfunc": "sysinfo"}
        )
        root = self._root(text)
        mem = root.get("memory_status", {})
        # QTS 5.2.x (e.g. TS-464eU) has no memory_status block at all; the
        # totals live directly on func/ownContent/root as decimal-string
        # megabytes ("7735.0"), which int() rejects outright.
        inner = root.get("func", {}).get("ownContent", {}).get("root", {})

        def _mb(key: str, inner_key: str) -> int:
            raw = (
                mem.get(key) if mem.get(key) is not None else inner.get(inner_key, "0")
            )
            try:
                return round(float(raw))
            except (ValueError, TypeError):
                return 0

        total = _mb("total", "total_memory")
        free = _mb("free", "free_memory")
        used = total - free if total >= free else _mb("used", "used_memory")
        return MemoryStats(total_mb=total, free_mb=free, used_mb=used)

    async def get_network_interfaces(self) -> list[NetworkInterface]:
        """Return stats for all active network interfaces.

        Merges bandwidth data (rx/tx bytes/sec) from chartReq with
        NIC metadata (link status, mask, max speed, packets) from sysinfo.
        """
        # Bandwidth data
        bw_text = await self._get(
            "/cgi-bin/management/chartReq.cgi",
            {"chart_func": "net_usage", "disk_select": "all"},
        )
        bw_root = self._root(bw_text)
        ifaces_bw: dict[str, dict] = (
            bw_root.get("net", {}) if isinstance(bw_root, dict) else {}
        )
        if not isinstance(ifaces_bw, dict) or not ifaces_bw:
            # No net block (QuTS hero): ask the bandwidth chart instead. If
            # this firmware doesn't serve that either, carry on with the
            # sysinfo metadata alone, as before.
            try:
                ifaces_bw = await self._get_bandwidth_chart()
            except (QnapConnectionError, QnapTimeoutError, QnapAPIError) as exc:
                _LOGGER.debug("Bandwidth chart unavailable: %s", exc)
                ifaces_bw = {}

        # NIC metadata from sysinfo
        sys_text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "hd": "no", "multicpu": "1"},
        )
        sys_root = self._root(sys_text)
        inner = sys_root.get("func", {}).get("ownContent", {}).get("root", sys_root)

        nic_count = 0
        try:
            nic_count = int(inner.get("nic_cnt", 0))
        except (ValueError, TypeError):
            pass

        # Build sysinfo NIC map: eth0 -> {link_status, mask, max_speed, ...}
        nic_meta: dict[str, dict] = {}
        for nic_idx in range(nic_count):
            i = str(nic_idx + 1)
            iface_name = f"eth{nic_idx}"
            try:
                status_raw = inner.get(f"eth_status{i}", "0")
                link_status = "Up" if str(status_raw) == "1" else "Down"
                max_speed = int(inner.get(f"eth_max_speed{i}", 0) or 0)
                mask = inner.get(f"eth_mask{i}", "")
                mac = inner.get(f"eth_mac{i}", "")
                ip = inner.get(f"eth_ip{i}", "")
                rx_packets = int(inner.get(f"rx_packet{i}", 0) or 0)
                tx_packets = int(inner.get(f"tx_packet{i}", 0) or 0)
                err_packets = int(inner.get(f"err_packet{i}", 0) or 0)
                nic_meta[iface_name] = {
                    "link_status": link_status,
                    "mask": mask,
                    "mac": mac,
                    "ip": ip,
                    "max_speed": max_speed,
                    "rx_packets": rx_packets,
                    "tx_packets": tx_packets,
                    "err_packets": err_packets,
                }
            except (ValueError, TypeError) as exc:
                _LOGGER.debug("Skipping NIC meta for %s: %s", iface_name, exc)

        # Merge bandwidth + metadata
        results: list[NetworkInterface] = []
        seen: set[str] = set()

        if isinstance(ifaces_bw, dict):
            for key, val in ifaces_bw.items():
                if not isinstance(val, dict):
                    continue
                meta = nic_meta.get(key, {})
                try:
                    results.append(
                        NetworkInterface(
                            name=key,
                            mac=meta.get("mac", val.get("mac", "")),
                            ip=meta.get("ip", val.get("ip", "")),
                            rx_bytes_per_sec=float(val.get("rx", 0)),
                            tx_bytes_per_sec=float(val.get("tx", 0)),
                            link_status=meta.get("link_status", "Unknown"),
                            mask=meta.get("mask", ""),
                            max_speed=meta.get("max_speed", 0),
                            rx_packets=meta.get("rx_packets", 0),
                            tx_packets=meta.get("tx_packets", 0),
                            err_packets=meta.get("err_packets", 0),
                        )
                    )
                    seen.add(key)
                except (ValueError, TypeError) as exc:
                    _LOGGER.debug("Skipping interface %s: %s", key, exc)

        # Add any NICs from sysinfo that weren't in bandwidth data
        for iface_name, meta in nic_meta.items():
            if iface_name not in seen:
                results.append(
                    NetworkInterface(
                        name=iface_name,
                        mac=meta.get("mac", ""),
                        ip=meta.get("ip", ""),
                        rx_bytes_per_sec=0.0,
                        tx_bytes_per_sec=0.0,
                        link_status=meta.get("link_status", "Unknown"),
                        mask=meta.get("mask", ""),
                        max_speed=meta.get("max_speed", 0),
                        rx_packets=meta.get("rx_packets", 0),
                        tx_packets=meta.get("tx_packets", 0),
                        err_packets=meta.get("err_packets", 0),
                    )
                )

        return results

    async def _get_bandwidth_chart(self) -> dict[str, dict]:
        """Return per-interface rx/tx rates from the bandwidth chart.

        Fallback for get_network_interfaces(), in the shape of the net block
        it replaces. On QuTS hero (captured from a TS-h1887XU-RP on h5.2.10,
        same on h6.0.3) chart_func=net_usage has no net block, and for a
        delegated System Monitoring account it is just authPassed 0.
        chart_func=bandwidth answers both account types: one entry per
        interface under bandwidth_info, named by eth_index_list and
        wlan_index_list. rx and tx there are bytes over bandwidth_interval
        seconds, which is how python-qnapstats reads the same chart.
        """
        text = await self._get(
            "/cgi-bin/management/chartReq.cgi", {"chart_func": "bandwidth"}
        )
        root = self._root(text)
        info = root.get("bandwidth_info") if isinstance(root, dict) else None
        if not isinstance(info, dict):
            return {}

        try:
            interval = float(root.get("bandwidth_interval") or 5)
        except (ValueError, TypeError):
            interval = 5.0
        if interval <= 0:
            interval = 5.0

        results: dict[str, dict] = {}
        for prefix, list_key in (
            ("eth", "eth_index_list"),
            ("wlan", "wlan_index_list"),
        ):
            for num in str(info.get(list_key) or "").split(","):
                name = f"{prefix}{num.strip()}"
                entry = info.get(name)
                if not num.strip() or not isinstance(entry, dict):
                    continue
                try:
                    rx = float(entry.get("rx") or 0) / interval
                    tx = float(entry.get("tx") or 0) / interval
                except (ValueError, TypeError) as exc:
                    _LOGGER.debug("Skipping bandwidth for %s: %s", name, exc)
                    continue
                results[name] = {
                    "rx": rx,
                    "tx": tx,
                    "ip": entry.get("ipv4_addr") or "",
                }
        return results

    async def get_drive_health(self) -> list[DriveHealth]:
        """Return SMART/health info for all drives."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "hd_smart": "1"},
        )
        root = self._root(text)
        drives_raw = (
            root.get("func", {})
            .get("ownContent", {})
            .get("hdList", {})
            .get("hdInfo", [])
        )

        if isinstance(drives_raw, dict):
            drives_raw = [drives_raw]

        results: list[DriveHealth] = []
        for i, drive in enumerate(drives_raw):
            if not isinstance(drive, dict):
                continue
            temp_raw = drive.get("hd_temperature")
            try:
                temp: int | None = int(temp_raw) if temp_raw else None
            except (ValueError, TypeError):
                temp = None

            results.append(
                DriveHealth(
                    drive_number=i + 1,
                    model=drive.get("hd_model", ""),
                    health=drive.get("hd_health", ""),
                    temperature=temp,
                )
            )
        if results:
            return results

        # QTS 5.2.x (confirmed live on a TS-464eU) has no hdList/hdInfo block
        # at all. Per-drive temperature and metadata are flat numbered keys
        # directly on func/ownContent/root instead (tempc{n}, hd_pd_alias{n},
        # disk_installed{n}, disk_num). This response has no true SMART
        # health status anywhere, so `health` stays "" rather than guessing
        # one from the temperature alert flag.
        inner = root.get("func", {}).get("ownContent", {}).get("root", {})
        try:
            disk_num = int(inner.get("disk_num", 0))
        except (ValueError, TypeError):
            disk_num = 0

        for i in range(1, disk_num + 1):
            if str(inner.get(f"disk_installed{i}", "0")) != "1":
                continue
            temp_raw = inner.get(f"tempc{i}")
            try:
                temp = int(temp_raw) if temp_raw not in (None, "", "--") else None
            except (ValueError, TypeError):
                temp = None

            results.append(
                DriveHealth(
                    drive_number=i,
                    model=inner.get(f"hd_pd_alias{i}", ""),
                    health="",
                    temperature=temp,
                )
            )
        return results

    async def get_volumes(self) -> list[VolumeStats]:
        """Return storage volume statistics."""
        text = await self._get(
            "/cgi-bin/management/chartReq.cgi",
            {"chart_func": "disk_usage", "disk_select": "all", "include": "all"},
        )
        root = self._root(text)
        vols_raw = root.get("volumeList", {}).get("volume", [])

        if isinstance(vols_raw, dict):
            vols_raw = [vols_raw]

        # On QTS 5.2.x (e.g. TS-464eU), volumeList/volume carries no size
        # fields at all (no sizeTotal/sizeUsed/sizeFree) — the actual bytes
        # live in a sibling volumeUseList/volumeUse block, matched back to
        # a volume by its shared volumeValue.
        use_raw = root.get("volumeUseList", {}).get("volumeUse", [])
        if isinstance(use_raw, dict):
            use_raw = [use_raw]
        use_by_value = {u.get("volumeValue"): u for u in use_raw if isinstance(u, dict)}

        results: list[VolumeStats] = []
        for vol in vols_raw:
            if not isinstance(vol, dict):
                continue

            def _int(source: dict, key: str) -> int:
                raw = source.get(key, "0")
                try:
                    return int(raw)
                except (ValueError, TypeError):
                    return 0

            use = use_by_value.get(vol.get("volumeValue"), {})

            total = _int(vol, "sizeTotal") or _int(use, "total_size")
            free = _int(vol, "sizeFree") or _int(use, "free_size")
            used = _int(vol, "sizeUsed") or (total - free if total >= free else 0)

            results.append(
                VolumeStats(
                    name=vol.get("volumeLabel", vol.get("label", "")),
                    total_bytes=total,
                    used_bytes=used,
                    free_bytes=free,
                    status=vol.get("status", vol.get("volumeStatus", "")),
                )
            )
        return results

    async def get_storage_pools(self) -> list[StoragePool]:
        """Return storage pool capacity and health (empty list if none).

        Captured from a TS-h1887XU-RP on QuTS hero h5.2.10, same on h6.0.3,
        where a pool is a ZFS pool. disk_manage.cgi?func=extra_get with
        extra_pool_index=1 lists the pool IDs as Pool_Index/row, and with
        Pool_Info=1&poolID={n} gives one row of figures for that pool. Both
        answer a delegated System Monitoring account. A NAS that doesn't
        serve the index gives an empty list.
        """
        try:
            text = await self._get(
                "/cgi-bin/disk/disk_manage.cgi",
                {"func": "extra_get", "extra_pool_index": "1"},
            )
            index_rows = self._pool_rows(text)
        except (aiohttp.ClientResponseError, QnapAPIError) as exc:
            _LOGGER.debug("Storage pool index unavailable: %s", exc)
            return []

        pool_ids: list[int] = []
        for row in index_rows:
            try:
                pool_ids.append(int(row.get("poolID")))
            except (ValueError, TypeError):
                continue

        pools = await asyncio.gather(*(self._get_storage_pool(i) for i in pool_ids))
        return [pool for pool in pools if pool is not None]

    async def _get_storage_pool(self, pool_id: int) -> StoragePool | None:
        """Return one storage pool, or None if the NAS has no figures for it."""
        text = await self._get(
            "/cgi-bin/disk/disk_manage.cgi",
            {"func": "extra_get", "Pool_Info": "1", "poolID": str(pool_id)},
        )
        rows = self._pool_rows(text)
        if not rows:
            return None
        row = rows[0]

        def _int(key: str) -> int | None:
            try:
                return int(row.get(key))
            except (ValueError, TypeError):
                return None

        return StoragePool(
            pool_id=pool_id,
            status=_int("pool_status"),
            total_bytes=_int("capacity_bytes") or 0,
            used_bytes=_int("allocated_bytes") or 0,
            free_bytes=_int("freesize_bytes") or 0,
            alert_threshold_percent=_int("pool_threshold"),
            over_threshold=bool(_int("pool_over_threshold")),
            is_ssd=_int("is_ssd_pool") == 1,
        )

    def _pool_rows(self, text: str) -> list[dict[str, Any]]:
        """Return the Pool_Index rows of a disk_manage.cgi response."""
        root = self._root(text)
        index = root.get("Pool_Index") if isinstance(root, dict) else None
        rows = index.get("row", []) if isinstance(index, dict) else []
        if isinstance(rows, dict):
            rows = [rows]
        return [row for row in rows if isinstance(row, dict)]

    async def get_firmware_update(self) -> FirmwareUpdate:
        """Return current and available firmware version."""
        text = await self._get(
            "/cgi-bin/sys/sysRequest.cgi", {"subfunc": "firm_update"}
        )
        root = self._root(text)

        # Response can be nested under func/ownContent or at root level
        content = root.get("func", {}).get("ownContent", root)
        firmware_root = content.get("firmware", content)

        # Current version: look in multiple places
        current = (
            firmware_root.get("curVersion")
            or firmware_root.get("version")
            or root.get("firmware", {}).get("version", "")
            or ""
        )
        # Latest version: only set if a newer version is available. QTS 5.2.x
        # (confirmed live on a TS-464eU) nests it under ownContent/official/
        # newVersion instead of directly on ownContent — "recommended" is
        # often the literal string "none" even when an official update
        # exists, so it's checked last, not first.
        official = content.get("official", {})
        recommended = content.get("recommended", {})
        latest = (
            firmware_root.get("newVersion")
            or content.get("newVersion")
            or official.get("newVersion")
            or recommended.get("newVersion")
            or None
        )
        if latest in ("", "none", None) or latest == current:
            latest = None
        elif isinstance(latest, str):
            # QTS reports this as "5.2.11.3683 Build 20261114"; keep just the
            # version number so it reads consistently next to current_version.
            latest = latest.split()[0]

        return FirmwareUpdate(current_version=current, latest_version=latest)

    async def get_fans(self) -> list[FanStatus]:
        """Return fan speed readings (empty list if unsupported)."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "sysfans": "1"},
        )
        root = self._root(text)
        fans_raw = root.get("sysfan", {})

        results: list[FanStatus] = []
        if isinstance(fans_raw, dict):
            for i, (_, val) in enumerate(fans_raw.items()):
                if not isinstance(val, dict):
                    continue
                try:
                    rpm = int(val.get("speed_rpm", val.get("rpm", 0)))
                    results.append(FanStatus(fan_number=i + 1, speed_rpm=rpm))
                except (ValueError, TypeError) as exc:
                    _LOGGER.debug("Skipping fan entry %d: %s", i, exc)
        if results:
            return results

        # QuTS hero (captured from a TS-h1887XU-RP on h5.2.10, same on h6.0.3)
        # has no sysfan block. Fan speeds are flat numbered keys on
        # func/ownContent/root (sysfan_count, sysfan1..sysfanN), the same
        # place python-qnapstats reads them from.
        inner = root.get("func", {}).get("ownContent", {}).get("root", {})
        try:
            fan_count = int(inner.get("sysfan_count", 0))
        except (ValueError, TypeError):
            fan_count = 0

        for i in range(1, fan_count + 1):
            try:
                rpm = int(inner.get(f"sysfan{i}"))
            except (ValueError, TypeError):
                # A fan the NAS counts but gives no reading for.
                continue
            results.append(FanStatus(fan_number=i, speed_rpm=rpm))

        return results

    async def get_power_supplies(self) -> list[PowerSupply]:
        """Return power supply readings (empty list if the NAS reports none)."""
        text = await self._get(
            "/cgi-bin/management/manaRequest.cgi",
            {"subfunc": "sysinfo", "hd": "no", "multicpu": "1"},
        )
        root = self._root(text)
        inner = root.get("func", {}).get("ownContent", {}).get("root", {})

        def _int(key: str) -> int | None:
            try:
                return int(inner.get(key))
            except (ValueError, TypeError):
                return None

        # Models with redundant power supplies (captured from a TS-h1887XU-RP
        # on QuTS hero h5.2.10) report each one as flat numbered keys on
        # func/ownContent/root: Power{n}Status, Power{n}Temp (°C) and
        # PowerFanStatus{n} (fan RPM). Models without them send none of these
        # keys, so the list stays empty.
        #
        # Status is decoded the way the QTS System Status page does: 0 or
        # above is OK, -1 is a failed supply (or a removed one, when its
        # temperature and fan are also -1), and anything lower is a slot the
        # model doesn't have.
        results: list[PowerSupply] = []
        i = 1
        while (status := _int(f"Power{i}Status")) is not None:
            temp = _int(f"Power{i}Temp")
            fan = _int(f"PowerFanStatus{i}")
            if status >= -1:
                if status >= 0:
                    state = "ok"
                elif temp == -1 and fan == -1:
                    state = "removed"
                else:
                    state = "failed"
                results.append(
                    PowerSupply(
                        psu_number=i,
                        status=state,
                        temperature=temp if temp is not None and temp >= 0 else None,
                        fan_speed_rpm=fan if fan is not None and fan >= 0 else None,
                    )
                )
            i += 1

        return results

    async def get_external_drives(self) -> list[ExternalDrive]:
        """Return stats for externally-connected drives (empty list if none)."""
        text = await self._get(
            "/cgi-bin/management/chartReq.cgi",
            {"chart_func": "disk_usage", "disk_select": "all", "include": "all"},
        )
        root = self._root(text)
        ext_raw = root.get("externalDriveList", {}).get("drive", [])

        if isinstance(ext_raw, dict):
            ext_raw = [ext_raw]

        results: list[ExternalDrive] = []
        for drv in ext_raw:
            if not isinstance(drv, dict):
                continue

            def _bytes(key: str) -> int:
                raw = drv.get(key, "0")
                try:
                    return int(raw)
                except (ValueError, TypeError):
                    return 0

            results.append(
                ExternalDrive(
                    name=drv.get("name", ""),
                    total_bytes=_bytes("sizeTotal"),
                    used_bytes=_bytes("sizeUsed"),
                )
            )
        return results

    async def get_all(self) -> NasData:
        """Fetch all NAS data in parallel and return a NasData aggregate."""
        (
            system_info,
            system_health,
            cpu,
            memory,
            network_interfaces,
            drives,
            volumes,
            storage_pools,
            firmware,
            fans,
            power_supplies,
            external_drives,
        ) = await asyncio.gather(
            self.get_system_info(),
            self.get_system_health(),
            self.get_cpu_stats(),
            self.get_memory_stats(),
            self.get_network_interfaces(),
            self.get_drive_health(),
            self.get_volumes(),
            self.get_storage_pools(),
            self.get_firmware_update(),
            self.get_fans(),
            self.get_power_supplies(),
            self.get_external_drives(),
            return_exceptions=True,
        )

        def _unwrap(result: Any, default: Any, label: str) -> Any:
            if isinstance(result, Exception):
                _LOGGER.error(
                    "get_all: %s failed, using default %r: %s",
                    label,
                    default,
                    result,
                    exc_info=result,
                )
                return default
            return result

        return NasData(
            system_info=_unwrap(
                system_info, SystemInfo("", "", "", "", 0), "get_system_info"
            ),
            system_health=_unwrap(
                system_health, SystemHealth("Unknown"), "get_system_health"
            ),
            cpu=_unwrap(cpu, CpuStats(usage_percent=0.0), "get_cpu_stats"),
            memory=_unwrap(memory, MemoryStats(0, 0, 0), "get_memory_stats"),
            network_interfaces=_unwrap(
                network_interfaces, [], "get_network_interfaces"
            ),
            drives=_unwrap(drives, [], "get_drive_health"),
            volumes=_unwrap(volumes, [], "get_volumes"),
            storage_pools=_unwrap(storage_pools, [], "get_storage_pools"),
            firmware=_unwrap(firmware, None, "get_firmware_update"),
            fans=_unwrap(fans, [], "get_fans"),
            power_supplies=_unwrap(power_supplies, [], "get_power_supplies"),
            external_drives=_unwrap(external_drives, [], "get_external_drives"),
        )
