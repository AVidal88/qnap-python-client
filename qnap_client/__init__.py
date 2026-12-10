"""qnap-client — Async Python client for QNAP NAS."""

from __future__ import annotations

from .client import QnapClient
from .container_station import ContainerStationClient
from .exceptions import (
    QnapAPIError,
    QnapAuthError,
    QnapConnectionError,
    QnapError,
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
    SystemHealth,
    SystemInfo,
    VolumeStats,
)

__version__ = "1.1.3"

__all__ = [
    "QnapClient",
    "ContainerStationClient",
    # Exceptions
    "QnapError",
    "QnapAuthError",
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
    "FirmwareUpdate",
    "FanStatus",
    "PowerSupply",
    "ExternalDrive",
    "Container",
    "NasData",
    # Version
    "__version__",
]
