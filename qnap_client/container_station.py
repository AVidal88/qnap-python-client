"""Container Station async client for QNAP NAS.

Uses the QNAP Container Station v3 REST API, with the QTS SID as a
Bearer token (no separate CS login). This works on QTS 5.x and
Container Station 3.x.

Every request goes through QnapClient's shared transport (``_request``),
the same one ``get_system_info()`` and friends use — not a separate,
ad hoc implementation. That means consistent timeout handling, no
redirect-following, and the same sanitized, typed exceptions.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from .exceptions import QnapAPIError, QnapAuthError
from .models import Container

if TYPE_CHECKING:
    from .client import QnapClient

_LOGGER = logging.getLogger(__name__)


class ContainerStationClient:
    """Client for QNAP Container Station API.

    Requires an authenticated QnapClient instance — reuses its aiohttp
    session, transport, and host/port/ssl configuration.

    Usage::

        async with QnapClient(...) as client:
            cs = ContainerStationClient(client)
            containers = await cs.get_containers()
            await cs.stop_container("my-container-id", "docker")
    """

    def __init__(self, client: QnapClient) -> None:
        """Initialize using an authenticated QnapClient."""
        self._client = client

        scheme = "https" if client._ssl else "http"
        base = f"{scheme}://{client._host}:{client._port}/container-station/api"
        self._base_v3 = f"{base}/v3"

    def _bearer_headers(self) -> dict[str, str]:
        """Return Authorization header using the current QTS SID.

        Read fresh on every call — including a retried call after a
        re-login — rather than captured once, since a retry only helps if
        it carries the new SID, not the stale one that just got rejected.
        """
        sid = self._client._sid
        if sid is None:
            raise QnapAuthError("QnapClient is not authenticated")
        return {"Authorization": f"Bearer {sid}"}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_containers(self) -> list[Container]:
        """Return all containers with id, name, status, image, type.

        Read-only: retried once on a 401, same as any other read through
        the client (see QnapClient._with_relogin_retry).

        Raises:
            QnapAuthError: If not authenticated, or the retry also fails.
            QnapPermissionError: HTTP 403.
            QnapAPIError: On a bad or malformed response.
            QnapConnectionError: On network failure.
        """
        text = await self._client._with_relogin_retry(
            lambda: self._client._request(
                "GET",
                f"{self._base_v3}/containers",
                headers=self._bearer_headers(),
            )
        )
        try:
            data: dict[str, Any] = json.loads(text)
        except ValueError:
            raise QnapAPIError("Container Station returned invalid JSON") from None

        items_raw: list[dict[str, Any]] = data.get("data", {}).get("items", [])
        return [
            Container(
                id=c.get("id", ""),
                name=c.get("name", ""),
                state=c.get("status", c.get("state", "")),
                image=c.get("image", ""),
                type=c.get("type", "docker"),
            )
            for c in items_raw
        ]

    async def container_action(
        self, container_id: str, container_type: str, action: str
    ) -> None:
        """Perform an action on a container using the v3 API (Bearer token).

        Deliberately not retried on a 401 — this mutates container state,
        and a transparent retry-and-resend of a start/stop/restart action
        after an unobserved session change is a different, higher-stakes
        risk than retrying a read. Call login() and retry yourself if you
        want that; this always sends exactly one request.

        The real API shape — found by extracting it from the Container
        Station web UI's own JS bundle, since it doesn't match what any
        reasonable guess from the URL structure of the other v3 endpoints
        would suggest: a single PUT to ``/v3/containers/{action}`` (not a
        per-container URL), with the id(s) grouped by type in the JSON
        body, e.g. ``{"docker": ["<id>"]}``. A 200 only means the action
        was *queued* — Container Station runs it as an async task and
        returns a task ID; this does not wait for or confirm it finished.

        Args:
            container_id: Container ID from get_containers().
            container_type: "docker" or "lxc".
            action: "start", "stop", or "restart".

        Raises:
            ValueError: If action is not valid.
            QnapAuthError: If authentication fails.
            QnapPermissionError: HTTP 403.
            QnapAPIError: If the action fails (http_status carries the code).
            QnapConnectionError: On network failure.
        """
        if action not in ("start", "stop", "restart"):
            raise ValueError(
                f"Invalid container action: {action!r}. Must be start, stop, or restart."
            )

        url = f"{self._base_v3}/containers/{action}"
        await self._client._request(
            "PUT",
            url,
            headers={**self._bearer_headers(), "Content-Type": "application/json"},
            data=json.dumps({container_type: [container_id]}),
        )

    async def start_container(
        self, container_id: str, container_type: str = "docker"
    ) -> None:
        """Start a container."""
        await self.container_action(container_id, container_type, "start")

    async def stop_container(
        self, container_id: str, container_type: str = "docker"
    ) -> None:
        """Stop a container."""
        await self.container_action(container_id, container_type, "stop")

    async def restart_container(
        self, container_id: str, container_type: str = "docker"
    ) -> None:
        """Restart a container."""
        await self.container_action(container_id, container_type, "restart")
