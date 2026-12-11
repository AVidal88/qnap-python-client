"""Tests for QnapClient."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from aioresponses import aioresponses

from qnap_client import QnapClient, QnapAuthError
from qnap_client.models import DriveHealth, FanStatus, FirmwareUpdate, PowerSupply, StoragePool, SystemHealth, NetworkInterface


FIXTURES = Path(__file__).parent / "fixtures"

BASE = "http://192.168.1.100:8080"
LOGIN_URL = f"{BASE}/cgi-bin/authLogin.cgi"

# Regex patterns — match base URL + any query params (sid gets appended)
RE_SYSINFO = re.compile(r"http://192\.168\.1\.100:8080/cgi-bin/management/manaRequest\.cgi.*")
RE_FIRM = re.compile(r"http://192\.168\.1\.100:8080/cgi-bin/sys/sysRequest\.cgi.*")
RE_NET = re.compile(r"http://192\.168\.1\.100:8080/cgi-bin/management/chartReq\.cgi.*")
RE_NET_USAGE = re.compile(
    r"http://192\.168\.1\.100:8080/cgi-bin/management/chartReq\.cgi.*chart_func=net_usage.*"
)
RE_BANDWIDTH = re.compile(
    r"http://192\.168\.1\.100:8080/cgi-bin/management/chartReq\.cgi.*chart_func=bandwidth.*"
)
RE_POOL_INDEX = re.compile(
    r"http://192\.168\.1\.100:8080/cgi-bin/disk/disk_manage\.cgi.*extra_pool_index=1.*"
)
RE_POOL_INFO_1 = re.compile(
    r"http://192\.168\.1\.100:8080/cgi-bin/disk/disk_manage\.cgi.*[?&]poolID=1(&.*)?$"
)
RE_POOL_INFO_2 = re.compile(
    r"http://192\.168\.1\.100:8080/cgi-bin/disk/disk_manage\.cgi.*[?&]poolID=2(&.*)?$"
)

LOGIN_OK = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot><authPassed>1</authPassed><authSid>abc123sid</authSid></QDocRoot>"""

LOGIN_FAIL = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot><authPassed>0</authPassed><authSid></authSid></QDocRoot>"""

HEALTH_OK = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot><sysHealth><status>Ready</status></sysHealth></QDocRoot>"""

FIRMWARE_NO_NEW_VERSION = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot><firmware><curVersion>5.1.0.2466</curVersion></firmware></QDocRoot>"""

FIRMWARE_UPDATE_AVAILABLE = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot><firmware><curVersion>5.1.0.2466</curVersion><newVersion>5.2.0.2500</newVersion></firmware></QDocRoot>"""

# QTS 5.2.x shape (confirmed live on a TS-464eU): no top-level newVersion at
# all — it's nested under func/ownContent/official/newVersion, with a
# "recommended" block that reports the literal string "none" even though an
# official update exists.
FIRMWARE_UPDATE_QTS52_NESTED = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot>
  <firmware><version>5.2.9</version></firmware>
  <func>
    <ownContent>
      <official><newVersion>5.2.11.3683 Build 20261114</newVersion></official>
      <recommended><newVersion>none</newVersion></recommended>
    </ownContent>
  </func>
</QDocRoot>"""

NET_TWO_IFACES = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot>
  <net>
    <eth0><mac>00:11:22:33:44:55</mac><ip>192.168.1.100</ip><rx>1024</rx><tx>512</tx></eth0>
    <eth1><mac>00:11:22:33:44:56</mac><ip>192.168.1.101</ip><rx>2048</rx><tx>1024</tx></eth1>
  </net>
</QDocRoot>"""

# Sysinfo response with NIC metadata (nic_cnt=2, two NICs with link status/mask/speed)
SYSINFO_NIC_META = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot>
  <func>
    <ownContent>
      <root>
        <nic_cnt>2</nic_cnt>
        <eth_status1>1</eth_status1>
        <eth_max_speed1>1000</eth_max_speed1>
        <eth_mask1>255.255.255.0</eth_mask1>
        <eth_mac1>00:11:22:33:44:55</eth_mac1>
        <eth_ip1>192.168.1.100</eth_ip1>
        <rx_packet1>1000</rx_packet1>
        <tx_packet1>2000</tx_packet1>
        <err_packet1>0</err_packet1>
        <eth_status2>1</eth_status2>
        <eth_max_speed2>1000</eth_max_speed2>
        <eth_mask2>255.255.255.0</eth_mask2>
        <eth_mac2>00:11:22:33:44:56</eth_mac2>
        <eth_ip2>192.168.1.101</eth_ip2>
        <rx_packet2>500</rx_packet2>
        <tx_packet2>300</tx_packet2>
        <err_packet2>0</err_packet2>
      </root>
    </ownContent>
  </func>
</QDocRoot>"""


@pytest.fixture
async def client() -> QnapClient:  # type: ignore[override]
    c = QnapClient("192.168.1.100", 8080, "admin", "password")
    yield c
    if c._session and not c._session.closed:
        await c._session.close()


@pytest.mark.asyncio
async def test_login_success(client: QnapClient) -> None:
    """Successful login stores session ID."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        await client._ensure_session()
        await client.login()
    assert client._sid == "abc123sid"


@pytest.mark.asyncio
async def test_login_failure_raises(client: QnapClient) -> None:
    """Failed login raises QnapAuthError and leaves sid as None."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_FAIL)
        await client._ensure_session()
        with pytest.raises(QnapAuthError):
            await client.login()
    assert client._sid is None


@pytest.mark.asyncio
async def test_system_health(client: QnapClient) -> None:
    """get_system_health returns correct status string."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_SYSINFO, body=HEALTH_OK)
        await client._ensure_session()
        await client.login()
        health = await client.get_system_health()
    assert isinstance(health, SystemHealth)
    assert health.status == "Ready"


@pytest.mark.asyncio
async def test_firmware_update_missing_new_version(client: QnapClient) -> None:
    """get_firmware_update handles missing newVersion key — returns latest_version=None."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_FIRM, body=FIRMWARE_NO_NEW_VERSION)
        await client._ensure_session()
        await client.login()
        result = await client.get_firmware_update()
    assert isinstance(result, FirmwareUpdate)
    assert result.current_version == "5.1.0.2466"
    assert result.latest_version is None  # Must NOT crash


@pytest.mark.asyncio
async def test_firmware_update_available(client: QnapClient) -> None:
    """get_firmware_update returns latest_version when an update exists."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_FIRM, body=FIRMWARE_UPDATE_AVAILABLE)
        await client._ensure_session()
        await client.login()
        result = await client.get_firmware_update()
    assert isinstance(result, FirmwareUpdate)
    assert result.current_version == "5.1.0.2466"
    assert result.latest_version == "5.2.0.2500"


@pytest.mark.asyncio
async def test_firmware_update_qts52_nested_official_version(
    client: QnapClient,
) -> None:
    """get_firmware_update finds newVersion nested under official on QTS 5.2.x.

    Regression test: this shape previously left latest_version as None even
    though an official update was available, because the parser only looked
    for a top-level newVersion key.
    """
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_FIRM, body=FIRMWARE_UPDATE_QTS52_NESTED)
        await client._ensure_session()
        await client.login()
        result = await client.get_firmware_update()
    assert isinstance(result, FirmwareUpdate)
    assert result.current_version == "5.2.9"
    assert result.latest_version == "5.2.11.3683"


@pytest.mark.asyncio
async def test_network_interfaces_parsed(client: QnapClient) -> None:
    """get_network_interfaces parses both interfaces correctly, including NIC metadata."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_NET, body=NET_TWO_IFACES)
        m.get(RE_SYSINFO, body=SYSINFO_NIC_META)
        await client._ensure_session()
        await client.login()
        ifaces = await client.get_network_interfaces()
    assert len(ifaces) == 2
    names = [i.name for i in ifaces]
    assert "eth0" in names
    assert "eth1" in names
    eth0 = next(i for i in ifaces if i.name == "eth0")
    assert eth0.ip == "192.168.1.100"
    assert eth0.link_status == "Up"
    assert eth0.max_speed == 1000
    assert eth0.mask == "255.255.255.0"


# QTS 5.2.x shape (confirmed live on a TS-464eU): no hdList/hdInfo block at
# all — per-drive temperature and metadata are flat numbered keys directly
# on func/ownContent/root instead. No true SMART health status anywhere.
HD_SMART_QTS52_FLAT = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot>
  <func>
    <ownContent>
      <root>
        <disk_num>4</disk_num>
        <disk_installed1>1</disk_installed1>
        <tempc1>30</tempc1>
        <hd_pd_alias1>3.5" SATA SSD 1</hd_pd_alias1>
        <disk_installed2>1</disk_installed2>
        <tempc2>31</tempc2>
        <hd_pd_alias2>3.5" SATA SSD 2</hd_pd_alias2>
        <disk_installed3>0</disk_installed3>
        <disk_installed4>1</disk_installed4>
        <tempc4>32</tempc4>
        <hd_pd_alias4>3.5" SATA SSD 4</hd_pd_alias4>
      </root>
    </ownContent>
  </func>
</QDocRoot>"""


# What a TS-h1887XU-RP (QuTS hero) sends a delegated System Monitoring
# account for chart_func=net_usage: authPassed 0 and nothing else, as HTTP 200.
NET_USAGE_NO_NET_BLOCK = """<?xml version="1.0" encoding="UTF-8"?>
<QDocRoot version="1.0"><authPassed>0</authPassed></QDocRoot>"""


@pytest.mark.asyncio
async def test_network_interfaces_quts_hero_bandwidth_chart(client: QnapClient) -> None:
    """get_network_interfaces falls back to the bandwidth chart on QuTS hero.

    Regression test: a TS-h1887XU-RP reported 0 rx/tx on every interface,
    because chart_func=net_usage has no net block there. Both fixtures are
    real responses from that NAS (QuTS hero h5.2.10) with the hostname and
    addresses replaced. rx/tx in the bandwidth chart are bytes over a
    5-second interval.
    """
    bandwidth = (FIXTURES / "quts_hero_bandwidth.xml").read_text(encoding="utf-8")
    sysinfo = (FIXTURES / "quts_hero_sysinfo.xml").read_text(encoding="utf-8")
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_NET_USAGE, body=NET_USAGE_NO_NET_BLOCK)
        m.get(RE_BANDWIDTH, body=bandwidth)
        m.get(RE_SYSINFO, body=sysinfo)
        await client._ensure_session()
        await client.login()
        ifaces = await client.get_network_interfaces()
    assert [i.name for i in ifaces] == ["eth0", "eth1", "eth2", "eth3", "eth4", "eth5"]
    eth4 = next(i for i in ifaces if i.name == "eth4")
    assert eth4.rx_bytes_per_sec == pytest.approx(24072227 / 5)
    assert eth4.tx_bytes_per_sec == pytest.approx(3361669 / 5)
    assert eth4.link_status == "Up"
    assert eth4.max_speed == 25000
    assert eth4.ip == "192.0.2.10"
    eth0 = next(i for i in ifaces if i.name == "eth0")
    assert eth0.rx_bytes_per_sec == 0.0
    assert eth0.link_status == "Down"


@pytest.mark.asyncio
async def test_network_interfaces_no_bandwidth_chart(client: QnapClient) -> None:
    """A NAS with neither chart still returns the sysinfo NIC metadata."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_NET_USAGE, body=NET_USAGE_NO_NET_BLOCK)
        m.get(RE_BANDWIDTH, status=404)
        m.get(RE_SYSINFO, body=SYSINFO_NIC_META)
        await client._ensure_session()
        await client.login()
        ifaces = await client.get_network_interfaces()
    assert [i.name for i in ifaces] == ["eth0", "eth1"]
    assert all(i.rx_bytes_per_sec == 0.0 for i in ifaces)
    assert ifaces[0].link_status == "Up"


@pytest.mark.asyncio
async def test_drive_health_qts52_flat_sysinfo_keys(client: QnapClient) -> None:
    """get_drive_health falls back to flat sysinfo keys on QTS 5.2.x.

    Regression test: this shape previously returned an empty list (no drive
    entities created at all) because the parser only looked for a
    hdList/hdInfo block that doesn't exist on this firmware. Also confirms
    a non-installed slot (disk_installed3=0) is skipped and health stays
    empty rather than being guessed.
    """
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_SYSINFO, body=HD_SMART_QTS52_FLAT)
        await client._ensure_session()
        await client.login()
        drives = await client.get_drive_health()
    assert len(drives) == 3
    numbers = [d.drive_number for d in drives]
    assert numbers == [1, 2, 4]
    drive1 = next(d for d in drives if d.drive_number == 1)
    assert isinstance(drive1, DriveHealth)
    assert drive1.temperature == 30
    assert drive1.model == '3.5" SATA SSD 1'
    assert drive1.health == ""


@pytest.mark.asyncio
async def test_fans_quts_hero_flat_sysinfo_keys(client: QnapClient) -> None:
    """get_fans reads the flat sysfan keys QuTS hero sends.

    Regression test: a TS-h1887XU-RP returned an empty list because the
    parser only looked for a sysfan block, which this response doesn't have.
    The fixture is a real sysinfo response from that NAS (QuTS hero
    h5.2.10), with the hostname, serial number and addresses replaced.
    """
    body = (FIXTURES / "quts_hero_sysinfo.xml").read_text(encoding="utf-8")
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_SYSINFO, body=body)
        await client._ensure_session()
        await client.login()
        fans = await client.get_fans()
    assert fans == [
        FanStatus(fan_number=1, speed_rpm=7756),
        FanStatus(fan_number=2, speed_rpm=7673),
        FanStatus(fan_number=3, speed_rpm=7539),
        FanStatus(fan_number=4, speed_rpm=7592),
    ]


@pytest.mark.asyncio
async def test_power_supplies_quts_hero(client: QnapClient) -> None:
    """get_power_supplies reads both supplies of a redundant-PSU model.

    Same real sysinfo response as the fan test (TS-h1887XU-RP, QuTS hero
    h5.2.10), which has two healthy power supplies.
    """
    body = (FIXTURES / "quts_hero_sysinfo.xml").read_text(encoding="utf-8")
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_SYSINFO, body=body)
        await client._ensure_session()
        await client.login()
        psus = await client.get_power_supplies()
    assert psus == [
        PowerSupply(psu_number=1, status="ok", temperature=40, fan_speed_rpm=2700),
        PowerSupply(psu_number=2, status="ok", temperature=40, fan_speed_rpm=4440),
    ]


@pytest.mark.asyncio
async def test_power_supplies_failed_removed_and_absent(client: QnapClient) -> None:
    """A failed, a removed and an absent supply are told apart.

    The real response edited by hand, since the NAS it came from had two
    healthy supplies: supply 1 failed with its sensors still reading,
    supply 2 pulled out (status, temperature and fan all -1), and a third
    slot the model doesn't have (status -2), which is left out.
    """
    body = (FIXTURES / "quts_hero_sysinfo.xml").read_text(encoding="utf-8")
    for old, new in (
        ("<Power1Status>0</Power1Status>", "<Power1Status>-1</Power1Status>"),
        ("<Power2Temp>40</Power2Temp>", "<Power2Temp>-1</Power2Temp>"),
        (
            "<Power2Status>0</Power2Status>",
            "<Power2Status>-1</Power2Status><Power3Status>-2</Power3Status>",
        ),
        (
            "<PowerFanStatus2>4440</PowerFanStatus2>",
            "<PowerFanStatus2>-1</PowerFanStatus2>",
        ),
    ):
        assert old in body
        body = body.replace(old, new)
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_SYSINFO, body=body)
        await client._ensure_session()
        await client.login()
        psus = await client.get_power_supplies()
    assert psus == [
        PowerSupply(psu_number=1, status="failed", temperature=40, fan_speed_rpm=2700),
        PowerSupply(
            psu_number=2, status="removed", temperature=None, fan_speed_rpm=None
        ),
    ]


@pytest.mark.asyncio
async def test_power_supplies_not_reported(client: QnapClient) -> None:
    """A model that sends no Power keys gives an empty list."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_SYSINFO, body=HD_SMART_QTS52_FLAT)
        await client._ensure_session()
        await client.login()
        psus = await client.get_power_supplies()
    assert psus == []


@pytest.mark.asyncio
async def test_storage_pools_quts_hero(client: QnapClient) -> None:
    """get_storage_pools reads both ZFS pools of a QuTS hero NAS.

    The fixtures are real responses from a TS-h1887XU-RP (QuTS hero
    h5.2.10) with the hostname replaced and the list of installed apps
    removed: the pool index, then one Pool_Info response per pool. Pool 1 is
    an SSD mirror, pool 2 the hard drive pool.
    """
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(
            RE_POOL_INDEX,
            body=(FIXTURES / "quts_hero_pool_index.xml").read_text(encoding="utf-8"),
        )
        m.get(
            RE_POOL_INFO_1,
            body=(FIXTURES / "quts_hero_pool_info_1.xml").read_text(encoding="utf-8"),
        )
        m.get(
            RE_POOL_INFO_2,
            body=(FIXTURES / "quts_hero_pool_info_2.xml").read_text(encoding="utf-8"),
        )
        await client._ensure_session()
        await client.login()
        pools = await client.get_storage_pools()
    assert pools == [
        StoragePool(
            pool_id=1,
            status=0,
            total_bytes=2800318676992,
            used_bytes=555628394577,
            free_bytes=1964658414716,
            alert_threshold_percent=80,
            over_threshold=False,
            is_ssd=True,
        ),
        StoragePool(
            pool_id=2,
            status=0,
            total_bytes=152832116260864,
            used_bytes=97793119860275,
            free_bytes=47397390587546,
            alert_threshold_percent=80,
            over_threshold=False,
            is_ssd=False,
        ),
    ]


@pytest.mark.asyncio
async def test_storage_pools_not_reported(client: QnapClient) -> None:
    """A NAS with no pool index gives an empty list, however it says so."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(RE_POOL_INDEX, body=HEALTH_OK)
        m.get(RE_POOL_INDEX, status=404)
        m.get(RE_POOL_INDEX, body="Not found")
        await client._ensure_session()
        await client.login()
        assert await client.get_storage_pools() == []
        assert await client.get_storage_pools() == []
        assert await client.get_storage_pools() == []


@pytest.mark.asyncio
async def test_storage_pools_skips_pool_without_figures(client: QnapClient) -> None:
    """A pool the index lists but Pool_Info has no row for is left out."""
    with aioresponses() as m:
        m.post(LOGIN_URL, body=LOGIN_OK)
        m.get(
            RE_POOL_INDEX,
            body=(FIXTURES / "quts_hero_pool_index.xml").read_text(encoding="utf-8"),
        )
        m.get(RE_POOL_INFO_1, body=HEALTH_OK)
        m.get(
            RE_POOL_INFO_2,
            body=(FIXTURES / "quts_hero_pool_info_2.xml").read_text(encoding="utf-8"),
        )
        await client._ensure_session()
        await client.login()
        pools = await client.get_storage_pools()
    assert [pool.pool_id for pool in pools] == [2]
