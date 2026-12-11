# Changelog

All notable changes to `qnap-client` will be documented here.

## [1.2.1] - 2026-12-11

### Fixed
- `ContainerStationClient.container_action()` (`start_container`/`stop_container`/
  `restart_container`) 404'd against the real v3 API unconditionally,
  regardless of container ID freshness — confirmed to predate 1.2.0's
  transport rewrite, reproducing identically on the prior release.

  The actual contract bears no resemblance to the URL structure every
  other v3 endpoint uses: a single `PUT /v3/containers/{action}` (no
  per-container path segment at all), with the container id grouped by
  type in the JSON body, e.g. `{"docker": ["<id>"]}`. Found by
  extracting it directly from Container Station's own web UI JavaScript
  bundle — the request/response shape isn't guessable from the pattern
  the other `/v3/containers/...` endpoints follow (which put the type,
  not the id, in the URL, and pass the id via query params or body).

  A 200 only means the action was *queued*; Container Station runs it as
  an async task (`{"data": {"taskID": "..."}}`) and this does not wait
  for or confirm the task's result — matching the existing fire-and-
  forget contract these methods always had.

  Confirmed live against real hardware (Aurora, TS-464eU): the old URL
  404'd unconditionally; this one returns a real task id, and the task
  reaches `state: "completed"`. Separately observed, and **not** part of
  this fix: one specific container did not actually end up running after
  a `completed` start task with no error — that looks like a container-
  level issue on that NAS, not an API contract problem, and needs its
  own investigation through Container Station's own UI/logs.

## [1.2.0] - 2026-12-11

Soak-tested 8 hours against real hardware (Aurora, TS-464eU, QTS 5.2.9)
as `1.2.0rc1` via a HACS beta pre-release of the `qnap` integration before
merging: zero regressions, zero flapping, exactly one error observed
(the pre-existing Container Station issue noted below, confirmed to
reproduce identically on this release's pre-rewrite predecessor).

A from-scratch rebuild of the client's shared HTTP transport — how every
request is sent and every failure is classified, not what is sent or what
data is parsed. No business-logic method's parsing behavior changed; the
full existing test suite passes unmodified against this rewrite.

### Fixed
- The session ID (`authSid`) was logged at debug level on every login.
  It doubles as the Bearer token for Container Station, so turning on
  debug logging wrote a live credential into the log. No longer logged.
- Every request followed redirects by default and used `raise_for_status()`,
  whose exception carries the full request URL — including the session ID
  in the query string. A compromised or misbehaving redirect target could
  receive it, and a crash could leak it into a log or traceback. Redirects
  are no longer followed at all; every exception is now built from the
  status code alone, never from the raw response.
- `login()` and `_get()` only caught `ClientConnectorError` and
  `TimeoutError`; everything else `aiohttp` can raise (`ClientPayloadError`,
  a mid-read disconnect, a decode failure) propagated as a raw, untyped
  exception straight out of the library. All of it is now caught and
  raised as the library's own typed errors.
- A non-UTF-8 response crashed outright with an unhandled
  `UnicodeDecodeError` (live report: #20, QTS 5.2.10 on a TS-230, failed
  during setup). Now raises a clean `QnapAPIError` instead. This fixes the
  crash; it does not establish why that firmware sends non-UTF-8 bytes.
- HTTP 403 had no handling at all and fell through as an unexplained
  error. New `QnapPermissionError`.
- A failed login inside `async with QnapClient(...)` could leave a session
  open with nothing to close it. `__aenter__` now rolls back cleanly on
  any failure.
- `ContainerStationClient` made its own, separate raw `aiohttp` calls —
  no timeout handling at all, no redirect policy, inconsistent error
  typing from the rest of the library. It now goes through the exact same
  shared transport as every other method.

### Added
- `QnapClient.close(*, logout=True)` — unified session teardown, usable
  with `logout=False` when the NAS may already be unreachable, so closing
  the client sends no further request.
- A single transparent retry-after-relogin on a 401 for read calls
  (`QnapClient._get`, `ContainerStationClient.get_containers`). QNAP
  sessions can be rejected for reasons unrelated to bad credentials — a
  delegated System Monitoring account's session churns against some
  charts (#1) — so one bounded retry avoids a spurious auth error on an
  otherwise healthy account. Concurrent callers hitting a 401 at once
  only trigger one actual re-login, not one per caller. Deliberately NOT
  applied to `ContainerStationClient.container_action()` (start/stop/
  restart) — retrying a mutating action after an unobserved session
  change is a different, higher-stakes risk than retrying a read.
- `QnapAPIError.http_status` — callers can branch on the status code
  (e.g. a 404 after a container is recreated) without string-matching
  the message.

### Known issue found during this work (pre-existing, not introduced here)
- `ContainerStationClient.container_action()` (start/stop/restart)
  currently returns HTTP 404 against a live NAS (confirmed on Aurora,
  QTS 5.2.9, both on this branch and on released `main` with a guaranteed-
  fresh container ID) regardless of ID freshness. A probe of
  `GET /v3/containers/{id}` returns a real validation error
  (`CommonContainerParam.Ctype` / `oneof`) rather than a blank 404,
  meaning the actual v3 API shape for a single container differs from
  what both the old and new code construct. Not fixed in this branch —
  it is independent of the transport change (reproduces identically on
  unmodified `main`) and needs its own investigation into the real
  endpoint/parameter shape.

## [Unreleased]

### Added
- `get_power_supplies()` and a `PowerSupply` model, also on
  `NasData.power_supplies` from `get_all()`. Models with redundant power
  supplies (TS-h1887XU-RP, QuTS hero h5.2.10) report each one in the sysinfo
  response as `Power{n}Status`, `Power{n}Temp` and `PowerFanStatus{n}`.
  Returns an empty list on models that don't send those keys. Tested against
  the real response in `tests/fixtures/quts_hero_sysinfo.xml`.
- `get_storage_pools()` and a `StoragePool` model, also on
  `NasData.storage_pools` from `get_all()`: each pool's status, size, used
  and free space, alert threshold and whether it is over it, and whether it
  is an SSD pool. Read from `disk/disk_manage.cgi?func=extra_get`, one
  request for the list of pools and one per pool (TS-h1887XU-RP, QuTS hero
  h5.2.10 and h6.0.3, where each is a ZFS pool). Returns an empty list when
  the NAS reports no pools. Tested against real, sanitised responses
  (`tests/fixtures/quts_hero_pool_*.xml`).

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
