"""End-to-end tests against a simulated bottle (needs pytest-homeassistant-custom-component)."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.waterh import protocol as p
from custom_components.waterh.const import CONF_CLEAR_LOGS, DOMAIN, EVENT_DRINK
from homeassistant.util import dt as dt_util

ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


RELEASES = {
    "waterhBoost32Oz": {
        "releaseDate": "2025-05-18T05:24:50.224895Z",
        "releaseNotes": "new version 1.1.4 for boost 32oz",
        "version": "1.1.4",
        "file": {"url": "https://media.waterh.com/release/x.bin", "size": 139000},
        "model": "waterh-boost-32oz",
    },
    "waterhBottle1": {"version": "1.0.6", "model": "waterh-bottle-1"},
}


@pytest.fixture(autouse=True)
def firmware_releases(aioclient_mock):
    """Never reach WaterH's server from tests."""
    from custom_components.waterh.firmware import RELEASES_URL

    aioclient_mock.get(RELEASES_URL, json=RELEASES)
    yield aioclient_mock


def _tlv(t: int, v: bytes) -> bytes:
    return bytes((len(v) + 1, t)) + v


def vita_frame(battery: int = 81) -> bytes:
    data = bytearray(p.MAGIC_RP + b"\x00\x31" + bytes(49))
    data[6] = 18
    data[9] = battery
    data[12:18] = bytes([26, 12, 17, 9, 0, 0])
    data[28:30] = (105).to_bytes(2, "big")
    data[34] = 0
    data[45:47] = (90).to_bytes(2, "big")
    data[49:51] = (400).to_bytes(2, "big")
    return bytes(data)


def log_rec(when: datetime, amount: int, drink: bool = True) -> bytes:
    return (
        bytes((when.year % 100, when.month, when.day, when.hour, when.minute, 0))
        + amount.to_bytes(2, "big")
        + (90).to_bytes(2, "big")
        + bytes((18, 0, 0 if drink else 1))
    )


def boost_frame(today: int, when: datetime) -> bytes:
    """Full data frame of a Boost bottle (layout captured from real hardware)."""
    return (
        bytes.fromhex("5250002702024c0703")
        + bytes((when.year % 100, when.month, when.day, when.hour, when.minute, 0))
        + bytes.fromhex("0304")
        + today.to_bytes(2, "big")
        + bytes.fromhex("03050cb205100071000d0217000726020800140032022a01")
    )


class FakeBottle:
    """Answers GATT writes like the firmware would."""

    def __init__(self, logs: list[bytes], full_frame=None) -> None:
        self.logs = logs
        self.full_frame = full_frame or vita_frame
        self.signature_packets: list[bytes] = []
        self._receiving_signature = False
        self.writes: list[bytes] = []
        self._notify = None
        char = SimpleNamespace(properties=["write", "write-without-response"])
        self.services = SimpleNamespace(get_characteristic=lambda uuid: char)

    async def start_notify(self, uuid, cb):
        self._notify = cb

    async def stop_notify(self, uuid):
        pass

    async def disconnect(self):
        pass

    def _send(self, data: bytes, mtu_payload: int = 20) -> None:
        # Split like a small-MTU link would.
        for i in range(0, len(data), mtu_payload):
            self._notify(None, bytearray(data[i : i + mtu_payload]))

    async def write_gatt_char(self, char, data, response=None):
        data = bytes(data)
        self.writes.append(data)
        if self._receiving_signature and data[:2] != p.MAGIC_PT:
            self.signature_packets.append(data)
            seq = len(self.signature_packets)
            self._send(p.MAGIC_RP + b"\x00\x03" + _tlv(p.T_SIGNATURE, bytes((seq,))))
            return
        if data[:6] == bytes.fromhex("5054000a0920"):
            self._receiving_signature = True
            self.signature_packets.clear()
            self._send(p.MAGIC_RP + b"\x00\x0a" + _tlv(p.T_SIGNATURE, data[6:14]))
            return
        if data == p.CMD_SIGNATURE_END:
            self._receiving_signature = False
            return
        if data == p.CMD_RECALIBRATE:
            for code in (p.RECALIBRATE_STARTED, p.RECALIBRATE_SUCCEEDED):
                self._send(p.MAGIC_RT + b"\x00\x03" + _tlv(p.T_RECALIBRATE, bytes((code,))))
            return
        if data == p.CMD_GET_ALL:
            self._send(self.full_frame())
            if self.full_frame is vita_frame:
                self._send(p.MAGIC_RT + b"\x00\x03" + _tlv(p.T_BATTERY, b"\x50"))
        elif data == p.CMD_GET_WATER_LOGS:
            if not self.logs:
                self._send(p.MAGIC_RP + b"\x00\x03" + _tlv(p.T_WATER_LOG, b"\x00"))
                return
            # Real format: chunk length includes the 06 byte, the stream
            # length includes every chunk's 2 byte header.
            first, rest = self.logs[0], b"".join(self.logs[1:])
            total = len(first) + 2 + (len(rest) + 2 if rest else 0)
            self._notify(
                None,
                bytearray(
                    p.MAGIC_PT
                    + total.to_bytes(2, "big")
                    + bytes((len(first) + 1, 6))
                    + first
                ),
            )
            if rest:
                self._notify(None, bytearray(bytes((len(rest) + 1, 6)) + rest))


async def _setup(
    hass: HomeAssistant, bottle: FakeBottle, options=None, title="WaterH-Test"
):
    hass.config.components.add("bluetooth_adapters")
    hass.config.components.add("bluetooth")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title=title,
        data={"address": ADDRESS, "model": "vita"},
        options=options or {},
    )
    entry.add_to_hass(hass)

    async def fake_connect(*args, **kwargs):
        return bottle

    with (
        patch(
            "custom_components.waterh.coordinator.bluetooth.async_ble_device_from_address",
            return_value=object(),
        ),
        patch(
            "custom_components.waterh.coordinator.bluetooth.async_register_callback",
            return_value=lambda: None,
        ),
        patch("custom_components.waterh.client.establish_connection", fake_connect),
        patch(
            "custom_components.waterh.update.bluetooth.async_last_service_info",
            return_value=None,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_full_poll(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(
        [
            log_rec(now.replace(hour=8, minute=0), 200),
            log_rec(now.replace(hour=9, minute=0), 450, drink=False),
            log_rec(now.replace(hour=10, minute=0), 150),
        ]
    )
    events = []
    hass.bus.async_listen(EVENT_DRINK, events.append)

    await _setup(hass, bottle)

    def st(eid: str) -> str:
        return hass.states.get(eid).state

    assert st("sensor.waterh_test_battery") == "80"  # RT report overrides 81
    assert st("sensor.waterh_test_water_temperature") == "18"
    assert st("sensor.waterh_test_tds") == "90"
    assert st("sensor.waterh_test_water_level") == "75"
    assert st("sensor.waterh_test_firmware") == "1.0.5"
    assert st("sensor.waterh_test_intake_today") == "350"
    assert st("sensor.waterh_test_drinks_today") == "2"
    assert st("sensor.waterh_test_total_intake") == "350"
    assert st("sensor.waterh_test_last_drink") == "150"
    assert st("binary_sensor.waterh_test_charging") == "off"
    assert len(events) == 2
    # Non-destructive by default: logs are not acknowledged.
    assert not any(w[:2] == p.MAGIC_RP for w in bottle.writes)

    # A second poll sees the same logs again and must not double count.
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    with patch(
        "custom_components.waterh.coordinator.bluetooth.async_ble_device_from_address",
        return_value=object(),
    ), patch(
        "custom_components.waterh.client.establish_connection",
        lambda *a, **k: _coro(bottle),
    ):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert st("sensor.waterh_test_intake_today") == "350"
    assert len(events) == 2


async def _coro(value):
    return value


async def test_ack_and_commands(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle([log_rec(now, 100), log_rec(now.replace(minute=1), 120)])
    await _setup(hass, bottle, {CONF_CLEAR_LOGS: True})
    assert p.cmd_ack_water_logs(2) in bottle.writes

    with patch(
        "custom_components.waterh.coordinator.bluetooth.async_ble_device_from_address",
        return_value=object(),
    ), patch(
        "custom_components.waterh.client.establish_connection",
        lambda *a, **k: _coro(bottle),
    ):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.waterh_test_daily_goal", "value": 2200},
            blocking=True,
        )
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.waterh_test_reminder_light_mode", "option": "breathe"},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.waterh_test_flash_light"},
            blocking=True,
        )
    assert p.cmd_set_goal(2200) in bottle.writes
    assert p.cmd_reminder_light(p.LightMode.BREATHE, p.LightColor.BLUE) in bottle.writes
    assert p.CMD_CONTROL_LIGHT in bottle.writes
    assert hass.states.get("number.waterh_test_daily_goal").state == "2200"
    assert hass.states.get("select.waterh_test_reminder_light_mode").state == "breathe"


def _patched(bottle: FakeBottle):
    return (
        patch(
            "custom_components.waterh.coordinator.bluetooth.async_ble_device_from_address",
            return_value=object(),
        ),
        patch(
            "custom_components.waterh.client.establish_connection",
            lambda *a, **k: _coro(bottle),
        ),
    )


async def test_bottle_counter_drives_today(hass: HomeAssistant) -> None:
    """Drinks taken while online are only in the bottle's daily counter."""
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    reading = {"today": 360}
    bottle = FakeBottle([], full_frame=lambda: boost_frame(reading["today"], now))
    events = []
    hass.bus.async_listen(EVENT_DRINK, events.append)
    entry = await _setup(hass, bottle)
    coordinator = entry.runtime_data

    def st(eid: str) -> str:
        return hass.states.get(eid).state

    assert st("sensor.waterh_test_intake_today") == "360"
    assert st("sensor.waterh_test_drinks_today") == "0"
    assert events == []  # first reading of the day is not one drink

    reading["today"] = 430
    a, b = _patched(bottle)
    with a, b:
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert st("sensor.waterh_test_intake_today") == "430"
    assert st("sensor.waterh_test_last_drink") == "70"
    assert st("sensor.waterh_test_drinks_today") == "1"
    assert [e.data["amount"] for e in events] == [70]

    # Counter reset on the bottle (e.g. by the phone app) and 84 mL drunk
    # since: history never goes backwards.
    reading["today"] = 84
    with a, b:
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert st("sensor.waterh_test_intake_today") == "514"
    assert st("sensor.waterh_test_total_intake") == "514"
    assert [e.data["amount"] for e in events] == [70, 84]


async def test_recalibrate_display_text_and_sync(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle([], full_frame=lambda: boost_frame(100, now))
    await _setup(hass, bottle)
    a, b = _patched(bottle)
    with a, b:
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.waterh_test_recalibrate"},
            blocking=True,
        )
        await hass.services.async_call(
            "text",
            "set_value",
            {"entity_id": "text.waterh_test_bottle_name", "value": "Hello there"},
            blocking=True,
        )
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.waterh_test_sync_clock"},
            blocking=True,
        )
    assert p.CMD_RECALIBRATE in bottle.writes
    open_frames = [w for w in bottle.writes if w[:6] == bytes.fromhex("5054000a0920")]
    assert len(open_frames) == 1
    height = int.from_bytes(open_frames[0][6:8], "big")
    width = int.from_bytes(open_frames[0][8:10], "big")
    assert width == 40
    image = b"".join(bottle.signature_packets)
    assert len(image) == height * 5
    assert all(len(pkt) <= 100 for pkt in bottle.signature_packets)
    assert int.from_bytes(open_frames[0][10:14], "big") == sum(image)
    assert p.CMD_SIGNATURE_END in bottle.writes
    assert hass.states.get("text.waterh_test_bottle_name").state == "Hello there"
    # Clock sync echoes the bottle's own goal (3250) and reminder schedule.
    sync = [w for w in bottle.writes if w[:6] == bytes.fromhex("505400140305")]
    assert sync and sync[0][6:8] == (3250).to_bytes(2, "big")
    assert sync[0][-8:] == bytes.fromhex("072602080014") + bytes.fromhex("0032")


async def test_units_progress_and_show_name(hass: HomeAssistant) -> None:
    """fl oz option, goal progress like the app's "4% of 110 oz", name toggle."""
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle([], full_frame=lambda: boost_frame(130, now))  # goal 3250
    await _setup(hass, bottle, {"volume_unit": "fl_oz"})

    def state(eid: str):
        return hass.states.get(eid)

    today = state("sensor.waterh_test_intake_today")
    assert today.attributes["unit_of_measurement"] == "fl. oz."
    assert round(float(today.state), 1) == round(130 / 29.574, 1)
    goal = state("number.waterh_test_daily_goal")
    assert goal.state == "110" and goal.attributes["unit_of_measurement"] == "fl. oz."
    assert state("sensor.waterh_test_goal_progress").state == "4"

    a, b = _patched(bottle)
    with a, b:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.waterh_test_daily_goal", "value": 100},
            blocking=True,
        )
        assert p.cmd_set_goal(2960) in bottle.writes  # app rounding to 10 mL

        await hass.services.async_call(
            "text",
            "set_value",
            {"entity_id": "text.waterh_test_bottle_name", "value": "Hi"},
            blocking=True,
        )
        assert state("switch.waterh_test_show_name_on_display").state == "on"
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": "switch.waterh_test_show_name_on_display"},
            blocking=True,
        )
        assert p.CMD_SIGNATURE_CLEAR in bottle.writes
        assert state("switch.waterh_test_show_name_on_display").state == "off"
        opens = len([w for w in bottle.writes if w[:6] == bytes.fromhex("5054000a0920")])
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.waterh_test_show_name_on_display"},
            blocking=True,
        )
        assert (
            len([w for w in bottle.writes if w[:6] == bytes.fromhex("5054000a0920")])
            == opens + 1
        )


async def test_reminder_entities(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    # boost_frame reports reminder 02 08:00 20:00 50 min.
    bottle = FakeBottle([], full_frame=lambda: boost_frame(100, now))
    await _setup(hass, bottle)

    def st(eid: str) -> str:
        return hass.states.get(eid).state

    assert st("select.waterh_test_reminder_mode") == "smart"
    assert st("time.waterh_test_reminders_start") == "08:00:00"
    assert st("time.waterh_test_reminders_end") == "20:00:00"
    assert st("select.waterh_test_reminder_interval") == "unknown"  # 50 not offered

    a, b = _patched(bottle)
    with a, b:
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.waterh_test_reminder_interval", "option": "30"},
            blocking=True,
        )
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.waterh_test_reminder_mode", "option": "periodic"},
            blocking=True,
        )
        await hass.services.async_call(
            "time",
            "set_value",
            {"entity_id": "time.waterh_test_reminders_end", "time": "21:30:00"},
            blocking=True,
        )
    assert bytes.fromhex("505400080726" + "02080014001e") in bottle.writes
    assert bytes.fromhex("505400080726" + "01080014001e") in bottle.writes
    assert bytes.fromhex("505400080726" + "01080015" + "1e1e") in bottle.writes
    assert st("select.waterh_test_reminder_mode") == "periodic"
    assert st("select.waterh_test_reminder_interval") == "30"
    assert st("time.waterh_test_reminders_end") == "21:30:00"


def test_release_lookup() -> None:
    from custom_components.waterh.firmware import release_for

    boost = release_for(RELEASES, "WaterH-Boost-32oz")
    assert boost.version == "1.1.4" and boost.release_date == "2025-05-18"
    assert release_for(RELEASES, "WaterH-Boost").version == "1.1.4"  # app alias
    assert release_for(RELEASES, "WaterH-Vita").version == "1.0.6"
    assert release_for(RELEASES, "WaterH-Unknown") is None
    assert release_for(RELEASES, None) is None


async def test_firmware_update_entity(hass: HomeAssistant, firmware_releases) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle([], full_frame=lambda: boost_frame(100, now))
    await _setup(hass, bottle, title="WaterH-Boost-32oz")

    state = hass.states.get("update.waterh_boost_32oz_firmware")
    assert state is not None
    assert state.attributes["installed_version"] == "1.1.3"
    assert state.attributes["latest_version"] == "1.1.4"
    assert state.state == "on"
    assert "1.1.4" in state.attributes["release_summary"]
    assert firmware_releases.call_count == 1  # anonymous GET only


async def test_firmware_unknown_model(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle([], full_frame=lambda: boost_frame(100, now))
    await _setup(hass, bottle)  # "WaterH-Test" has no published release

    state = hass.states.get("update.waterh_test_firmware")
    assert state.attributes["installed_version"] == "1.1.3"
    assert state.attributes["latest_version"] is None


# --------------------------------------------------------------- drink log

STORE_KEY = "waterh.aabbccddeeff"


def _stored(hass_storage) -> dict:
    return hass_storage[STORE_KEY]["data"]


async def _call(hass: HomeAssistant, service: str, entry, **data):
    return await hass.services.async_call(
        DOMAIN,
        service,
        {"config_entry_id": entry.entry_id, **data},
        blocking=True,
        return_response=service == "get_drinks",
    )


async def test_migrates_daily_totals(hass: HomeAssistant, hass_storage) -> None:
    """0.3 per-day totals become ledger entries; totals don't move."""
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    today = now.date().isoformat()
    yesterday = (now - timedelta(days=1)).date().isoformat()
    hass_storage[STORE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORE_KEY,
        "data": {
            "seen": [],
            "total": 5000,
            "daily": {yesterday: 800, today: 300},
            "daily_count": {yesterday: 4, today: 2},
            "bottle_daily": {today: 350},
            "bottle_last": {"day": today, "amount": 350},
            "archived_total": 3000,
            "last_contact": dt_util.utcnow().isoformat(),
            "last_drink": {"ts": now.isoformat(), "amount": 50},
        },
    }
    bottle = FakeBottle([], full_frame=lambda: boost_frame(350, now))
    entry = await _setup(hass, bottle)

    assert hass.states.get("sensor.waterh_test_intake_today").state == "350"
    assert hass.states.get("sensor.waterh_test_drinks_today").state == "2"
    assert hass.states.get("sensor.waterh_test_total_intake").state == "5000"
    data = _stored(hass_storage)
    assert "daily" not in data and "archived_total" not in data
    assert [(d["ml"], d["src"]) for d in data["drinks"]] == [
        (800, "migrated"),
        (350, "migrated"),
    ]

    resp = await _call(hass, "get_drinks", entry)
    assert resp["total_ml"] == 350 and resp["drink_count"] == 2


async def test_drink_log_years_and_clear(hass: HomeAssistant, hass_storage) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    last_year = now.year - 1
    hass_storage[STORE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORE_KEY,
        "data": {
            "seen": [],
            "drinks": [{"ts": f"{last_year}-12-31T22:00:00", "ml": 500, "src": "log"}],
        },
    }
    bottle = FakeBottle(
        [
            log_rec(now.replace(hour=8, minute=0), 200),
            log_rec(now.replace(hour=10, minute=0), 150),
        ]
    )
    entry = await _setup(hass, bottle)

    # Last year's drink moved to its own file and still counts.
    year_key = f"{STORE_KEY}.{last_year}"
    assert [d["ml"] for d in hass_storage[year_key]["data"]["drinks"]] == [500]
    assert _stored(hass_storage)["year_totals"] == {str(last_year): 500}
    assert hass.states.get("sensor.waterh_test_total_intake").state == "850"
    assert hass.states.get("sensor.waterh_test_intake_today").state == "350"

    resp = await _call(hass, "get_drinks", entry)
    assert [(d["amount_ml"], d["source"]) for d in resp["drinks"]] == [
        (200, "log"),
        (150, "log"),
    ]
    assert resp["drinks"][0]["temperature"] == 18
    old = await _call(
        hass,
        "get_drinks",
        entry,
        start=f"{last_year}-12-31 00:00:00",
        end=f"{now.year}-01-01 00:00:00",
    )
    assert old["total_ml"] == 500

    await _call(hass, "clear_history", entry)
    assert year_key not in hass_storage
    assert hass.states.get("sensor.waterh_test_total_intake").state == "0"
    assert hass.states.get("sensor.waterh_test_intake_today").state == "0"
    assert (await _call(hass, "get_drinks", entry))["drinks"] == []

    # Same logs seen again after clearing are not re-added.
    a, b = _patched(bottle)
    with a, b:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    assert hass.states.get("sensor.waterh_test_total_intake").state == "0"


def test_hourly_rows() -> None:
    from custom_components.waterh.statistics import hourly_rows

    entries = [
        {"ts": "2026-03-01T07:50:00", "ml": 100},
        {"ts": "2026-03-01T08:10:00", "ml": 70},
        {"ts": "2026-03-01T08:40:00", "ml": 30},
        {"ts": "2026-03-01T11:05:00", "ml": 50},
    ]
    rows = hourly_rows(entries, datetime(2026, 3, 1, 8, 30), base=1000)
    assert [total for _, total in rows] == [1200, 1250]  # 1000 + 100 before 8:00
    assert all(hour.minute == 0 and hour.tzinfo for hour, _ in rows)


async def test_statistics_import(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(
        [
            log_rec(now.replace(hour=8, minute=5), 200),
            log_rec(now.replace(hour=8, minute=45), 100),
            log_rec(now.replace(hour=10, minute=0), 150),
        ]
    )
    calls = []
    with (
        patch(
            "custom_components.waterh.statistics._recorder_ready", return_value=True
        ),
        patch(
            "homeassistant.components.recorder.statistics.async_add_external_statistics",
            lambda hass, meta, rows: calls.append((meta, list(rows))),
        ),
    ):
        await _setup(hass, bottle)
    meta, rows = calls[-1]
    assert meta["statistic_id"] == "waterh:aabbccddeeff_intake"
    assert meta["unit_of_measurement"] == "mL" and meta["has_sum"]
    assert [r["sum"] for r in rows] == [300, 450]
