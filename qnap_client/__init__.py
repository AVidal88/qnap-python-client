"""qnap-client — Async Python client for QNAP NAS."""

from __future__ import annotations

from .client import QnapClient
from .container_station import ContainerStationClient
from .exceptions import (
    QnapAPIError,
    QnapAuthError,
    QnapConnectionError,
    QnapError,
    QnapPermissionError,
    QnapPowerOutcomeUnknown,
    QnapPowerRejectedError,
    QnapTimeoutError,
)
from .models import (
    Container,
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

__version__ = "1.2.1"

__all__ = [  # noqa: RUF022 - grouped by kind (client/exceptions/models), not alphabetical
    "QnapClient",
    "ContainerStationClient",
    # Exceptions
    "QnapError",
    "QnapAuthError",
    "QnapPermissionError",
    "QnapPowerOutcomeUnknown",
    "QnapPowerRejectedError",
    "QnapConnectionError",
    "QnapTimeoutError",
    "QnapAPIError",
    # Models
    "SystemInfo",
    "SystemHealth",
    "CpuStats",
    "MemoryStats",
    "NetworkInterface",
    "DriveHealth",
    "VolumeStats",
    "StoragePool",
    "FirmwareUpdate",
    "FanStatus",
    "PowerSupply",
    "ExternalDrive",
    "Container",
    "NasData",
    # Version
    "__version__",
]
