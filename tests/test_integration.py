"""End-to-end tests against a simulated bottle (needs pytest-homeassistant-custom-component)."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.waterh import protocol as p
from custom_components.waterh.const import CONF_KEEP_LOGS, DOMAIN, EVENT_DRINK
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
        self.clears = True
        self.on_ack = None
        self.complete = True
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
        if data[:2] == p.MAGIC_RP and data[5] == p.T_WATER_LOG:
            if self.on_ack:
                self.on_ack()
            if self.clears:
                self.logs = self.logs[int.from_bytes(data[6:8], "big") // 13 :]
            return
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
            batch = self.logs[:48]  # never hands over more at once
            first = batch[0]
            chunks = [b"".join(batch[i : i + 10]) for i in range(1, len(batch), 10)]
            total = len(first) + 2 + sum(len(c) + 2 for c in chunks)
            self._notify(
                None,
                bytearray(
                    p.MAGIC_PT
                    + total.to_bytes(2, "big")
                    + bytes((len(first) + 1, 6))
                    + first
                ),
            )
            for chunk in chunks[: None if self.complete else -1]:
                self._notify(None, bytearray(bytes((len(chunk) + 1, 6)) + chunk))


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
    hass.bus.async_listen(EVENT_DRINK, callback(lambda event: events.append(event)))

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
    # Cleared from the bottle after saving, refill records included.
    assert p.cmd_ack_water_logs(3) in bottle.writes
    assert bottle.logs == []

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
    await _setup(hass, bottle)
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


async def _poll(hass: HomeAssistant, entry, bottle: FakeBottle) -> None:
    a, b = _patched(bottle)
    with a, b:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()


async def test_every_logged_sip_is_a_drink(hass: HomeAssistant, hass_storage) -> None:
    """Sips between two reads stay separate; the counter adds nothing."""
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    reading = {"today": 360}
    bottle = FakeBottle([], full_frame=lambda: boost_frame(reading["today"], now))
    events = []
    hass.bus.async_listen(EVENT_DRINK, callback(lambda event: events.append(event)))
    entry = await _setup(hass, bottle)

    def st(key: str) -> str:
        return hass.states.get(f"sensor.waterh_test_{key}").state

    # The bottle's counter alone is never a drink, nor an amount.
    assert (st("intake_today"), st("drinks_today")) == ("0", "0")
    reading["today"] = 420
    await _poll(hass, entry, bottle)
    assert (st("intake_today"), st("drinks_today")) == ("0", "0")
    assert events == []

    # Their records, whenever they show up, are.
    bottle.logs = [
        log_rec(now.replace(hour=0, minute=1), 25),
        log_rec(now.replace(hour=0, minute=2), 35),
    ]
    saved = []
    bottle.on_ack = lambda: saved.extend(_stored(hass_storage)["drinks"])
    await _poll(hass, entry, bottle)
    assert (st("intake_today"), st("drinks_today")) == ("60", "2")
    assert st("last_drink") == "35"
    assert [e.data["amount"] for e in events] == [25, 35]
    # Already in storage at the moment the bottle was told to delete them.
    assert [d["ml"] for d in saved] == [25, 35]
    assert bottle.logs == []


async def test_interrupted_log_is_not_cleared(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(
        [log_rec(now.replace(hour=0, minute=i), 10) for i in range(12)]
    )
    bottle.complete = False
    with patch("custom_components.waterh.client.LOGS_TIMEOUT", 0.01):
        entry = await _setup(hass, bottle)
    assert not any(w[:2] == p.MAGIC_RP for w in bottle.writes)
    assert entry.runtime_data.data.drinks_today == 11

    bottle.complete = True
    await _poll(hass, entry, bottle)
    assert bottle.logs == []
    assert entry.runtime_data.data.drinks_today == 12


def _full_log(now: datetime) -> list[bytes]:
    return [log_rec(now.replace(hour=0, minute=i), 10) for i in range(48)]


async def test_upgrade_from_0_4_1(hass: HomeAssistant, hass_storage) -> None:
    """0.4.1 never cleared the log, so newer records waited behind 48 old ones.

    They all arrive in the first session and replace the estimates HA made
    of the same water.
    """
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    old = _full_log(now)
    late = [log_rec(now.replace(hour=0, minute=50 + i), 10) for i in range(6)]
    logs = p.parse_log_records(b"".join(old))
    hass_storage[STORE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORE_KEY,
        "data": {
            "seen": [log.key for log in logs],
            "bottle_last": {"day": now.date().isoformat(), "amount": 555},
            "drinks": [
                {"ts": log.timestamp.isoformat(), "ml": log.amount, "src": "log"}
                for log in logs
            ]
            # 15 mL of this never made it to the log HA can read.
            + [{"ts": now.replace(hour=0, minute=52).isoformat(), "ml": 45, "src": "counter"}]
            + [{"ts": now.replace(hour=0, minute=58).isoformat(), "ml": 30, "src": "counter"}],
        },
    }
    bottle = FakeBottle(old + late)
    # The options saved by 0.4.1 must not keep the log from being cleared.
    entry = await _setup(hass, bottle, {"fetch_logs": True, "clear_logs": False})
    assert bottle.logs == []
    assert not ir.async_get(hass).issues
    entries = _stored(hass_storage)["drinks"]
    assert [e["ml"] for e in entries if e["src"] == "counter"] == [15]
    assert entry.runtime_data.data.today_ml == 555


async def test_cleanup_after_0_4_2(hass: HomeAssistant, hass_storage) -> None:
    """A real day where 0.4.2 stored late records next to their estimates."""
    today = dt_util.now().date().isoformat()
    day = [
        ("02:57:11", 51, "log"),
        ("02:57:18", 70, "log"),
        ("02:59:37", 121, "counter"),
        ("03:04:17", 23, "log"),
        ("03:04:39", 23, "counter"),
        ("03:05:17", 18, "log"),
        ("07:58:10", 39, "log"),
        ("08:02:30", 57, "counter"),
        ("12:04:30", 27, "log"),
        ("12:08:38", 27, "counter"),
        ("12:50:06", 38, "log"),
        ("12:50:39", 23, "log"),
        ("12:51:19", 36, "log"),
        ("12:52:16", 16, "log"),
        ("12:55:39", 31, "log"),
    ]
    hass_storage[STORE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORE_KEY,
        "data": {
            "seen": [],
            "stats_imported": True,
            "goal": 3250,
            "drinks": [
                # The log records before this one don't add up to it: kept.
                {"ts": "2026-01-02T10:00:00", "ml": 40, "src": "log"},
                {"ts": "2026-01-02T10:05:00", "ml": 90, "src": "counter"},
            ]
            + [{"ts": f"{today}T{ts}", "ml": ml, "src": src} for ts, ml, src in day],
        },
    }
    now = dt_util.now().replace(tzinfo=None)
    bottle = FakeBottle([], full_frame=lambda: boost_frame(372, now))
    calls = []
    with (
        patch("custom_components.waterh.statistics._recorder_ready", return_value=True),
        patch(
            "homeassistant.components.recorder.statistics.async_add_external_statistics",
            lambda hass, meta, rows: calls.append(list(rows)),
        ),
    ):
        await _setup(hass, bottle)
    assert hass.states.get("sensor.waterh_test_intake_today").state == "372"
    assert hass.states.get("sensor.waterh_test_drinks_today").state == "11"
    assert hass.states.get("sensor.waterh_test_goal_progress").state == "11.45"
    assert hass.states.get("sensor.waterh_test_total_intake").state == "502"
    sources = [e["src"] for e in _stored(hass_storage)["drinks"]]
    assert sources.count("counter") == 1
    # 08:00 held only an estimate: its old, higher sum must be overwritten.
    assert [r["sum"] - 130 for r in calls[0]] == [121, 162, 201, 201, 372]


async def test_full_log_issues(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(_full_log(now))
    entry = await _setup(hass, bottle, {CONF_KEEP_LOGS: True})
    registry = ir.async_get(hass)

    def keys() -> list[str]:
        return [i.translation_key for i in registry.issues.values()]

    assert keys() == ["log_full"]
    assert len(bottle.logs) == 48
    bottle.logs = []  # synced with the phone app
    await _poll(hass, entry, bottle)
    assert keys() == []


async def test_log_that_does_not_clear(hass: HomeAssistant) -> None:
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(_full_log(now))
    bottle.clears = False
    entry = await _setup(hass, bottle)
    issues = ir.async_get(hass).issues.values()
    assert [i.translation_key for i in issues] == ["log_not_cleared"]
    assert bottle.writes.count(p.CMD_GET_WATER_LOGS) == 2  # gives up
    assert entry.runtime_data.data.drinks_today == 48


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


async def test_goal_progress_keeps_decimals(hass: HomeAssistant) -> None:
    """321 of 3250 mL is 9.88%: the bottle shows 9%, a rounded value 10%."""
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(
        [log_rec(now.replace(hour=0, minute=1), 321)],
        full_frame=lambda: boost_frame(321, now),
    )
    await _setup(hass, bottle)
    eid = "sensor.waterh_test_goal_progress"
    assert hass.states.get(eid).state == "9.88"
    options = er.async_get(hass).async_get(eid).options
    assert options["sensor"]["suggested_display_precision"] == 1


async def test_units_progress_and_show_name(hass: HomeAssistant) -> None:
    """fl oz option, goal progress like the app's "4% of 110 oz", name toggle."""
    now = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
    bottle = FakeBottle(
        [log_rec(now.replace(hour=0, minute=1), 130)],
        full_frame=lambda: boost_frame(130, now),
    )  # goal 3250
    await _setup(hass, bottle, {"volume_unit": "fl_oz"})

    def state(eid: str):
        return hass.states.get(eid)

    today = state("sensor.waterh_test_intake_today")
    assert today.attributes["unit_of_measurement"] == "fl. oz."
    assert round(float(today.state), 1) == round(130 / 29.574, 1)
    goal = state("number.waterh_test_daily_goal")
    assert goal.state == "110" and goal.attributes["unit_of_measurement"] == "fl. oz."
    assert state("sensor.waterh_test_goal_progress").state == "4.0"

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
    entry = await _setup(hass, bottle, {CONF_KEEP_LOGS: True})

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
