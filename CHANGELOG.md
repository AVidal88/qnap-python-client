# Changelog

All notable changes to `qnap-client` will be documented here.

## [Unreleased]

### Added
- `get_power_supplies()` and a `PowerSupply` model, also on
  `NasData.power_supplies` from `get_all()`. Models with redundant power
  supplies (TS-h1887XU-RP, QuTS hero h5.2.10) report each one in the sysinfo
  response as `Power{n}Status`, `Power{n}Temp` and `PowerFanStatus{n}`.
  Returns an empty list on models that don't send those keys. Tested against
  the real response in `tests/fixtures/quts_hero_sysinfo.xml`.

### Fixed
- `get_fans()` returned an empty list on QuTS hero (TS-h1887XU-RP, h5.2.10
  and h6.0.3). The response has no `sysfan` block; fan speeds are flat
  numbered keys on `func/ownContent/root` (`sysfan_count`,
  `sysfan1`..`sysfanN`). Falls back to those when the block is absent.
  Tested against a real, sanitised sysinfo response
  (`tests/fixtures/quts_hero_sysinfo.xml`).
- `get_network_interfaces()` reported 0 for rx/tx on QuTS hero
  (TS-h1887XU-RP, h5.2.10 and h6.0.3). `chart_func=net_usage` has no `net`
  block there, and returns only `authPassed` 0 to a delegated System
  Monitoring account. Falls back to `chart_func=bandwidth`, which answers
  both account types, when the `net` block is absent or empty. Tested
  against a real, sanitised response
  (`tests/fixtures/quts_hero_bandwidth.xml`).

## [1.1.3] - 2026-12-05

### Fixed
- `get_drive_health()` looked for a `hdList/hdInfo` block that doesn't exist
  at all on QTS 5.2.x (confirmed live on a TS-464eU) — it always returned an
  empty list, so no drive entities were ever created. Falls back to the
  flat numbered keys QTS 5.2.x actually uses (`tempc{n}`, `hd_pd_alias{n}`,
  `disk_installed{n}`, `disk_num`) when the structured block is absent.
  This firmware has no true SMART health status anywhere in this response,
  so `health` stays `""` rather than guessing one from the temperature
  alert flag.

## [1.1.2] - 2026-12-05

### Fixed
- `get_firmware_update()` only looked for `newVersion` directly on the
  `firmware`/`ownContent` block. On QTS 5.2.x (confirmed live on a TS-464eU)
  it's nested under `ownContent/official/newVersion` instead, with a
  `recommended` block that reports the literal string `"none"` even when an
  official update **is** available. The entity was reporting no update at
  all despite one existing (5.2.9 → 5.2.11.3683). Now checks `official`
  (and `recommended`) as fallbacks, treats `"none"` as no-update, and trims
  the `" Build NNNNNNNN"` suffix QTS appends so it reads consistently next
  to `current_version`.

## [1.1.1] - 2026-12-05

### Fixed
- `get_system_health()` read `sysHealth/status` at the document root. On QTS 5.2.x
  (confirmed live on a TS-464eU) it's nested under `func/ownContent/sysHealth/status`
  instead, so the call always silently fell back to the `"Unknown"` default. Now checks
  the nested path first, falling back to the root-level path for older firmware.
- `get_memory_stats()` read a `memory_status` block that doesn't exist on QTS 5.2.x;
  `total_memory`/`free_memory` live directly on `func/ownContent/root` as decimal-string
  megabytes (e.g. `"7735.0"`), which `int()` rejected outright even when found. Both
  shapes are now supported, parsed with `float()`.
- `get_volumes()` read `sizeTotal`/`sizeUsed`/`sizeFree` from `volumeList/volume`, which
  on QTS 5.2.x carries no size fields at all — the real totals (`total_size`/`free_size`,
  in bytes) live in a sibling `volumeUseList/volumeUse` block, joined back to a volume by
  its shared `volumeValue`. Both shapes are now supported.
- `get_all()`'s internal `_unwrap` logged a per-field fetch failure at `WARNING` with only
  `str(exc)`, which is why none of the above showed up as errors in Home Assistant logs
  despite every affected call actually throwing. Now logs at `ERROR` with the failing
  call's name and the full exception (`exc_info`).

## [1.0.3] - 2026-05-05

### Fixed
- `ContainerStationClient._ensure_cs_auth()` was referencing `_password_b64` on `QnapClient`,
  which does not exist. Changed to `_password` (the correct attribute). This caused `AttributeError`
  when trying to start/stop containers via Container Station v1 API.

## [1.0.2] - 2026-05-05

### Added
- `Container.state` field (renamed from `status`) — `get_containers()` now maps the raw API
  `status` field to `state` for consistency with the model naming
- `NasData.containers` field — coordinator now populates containers directly on `NasData`

### Changed
- `get_containers()` reads `state` key first, falls back to `status` key from QNAP API response

## [1.0.0] - 2026-05-05

Initial release. Full async rewrite replacing `python-qnapstats`.

### Added
- `QnapClient` — fully async aiohttp-based client
- `ContainerStationClient` — Docker/LXC container management via Container Station API
- Typed dataclass models for all API responses
- Full exception hierarchy (`QnapError`, `QnapAuthError`, `QnapConnectionError`, `QnapTimeoutError`, `QnapAPIError`)
- `get_all()` — fetches all NAS data in parallel with `asyncio.gather`
- Fan speed support (`get_fans()`)
- External drive support (`get_external_drives()`)
- Graceful handling of missing/unexpected API response fields
- Proper handling of `newVersion` key absence in firmware update API
- Graceful skip of unrecognized network interface keys (fixes eth_status5 crash on QNAP-473e)
- Drive temperature returns `None` instead of `0` when data unavailable
- Session auto-retry on 401 for Container Station v1 API
