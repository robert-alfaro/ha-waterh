"""Unit tests for the WaterH protocol module (no Home Assistant needed)."""

from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
import sys

_PATH = Path(__file__).parents[1] / "custom_components" / "waterh" / "protocol.py"
_spec = importlib.util.spec_from_file_location("waterh_protocol", _PATH)
p = importlib.util.module_from_spec(_spec)
sys.modules["waterh_protocol"] = p
_spec.loader.exec_module(p)


def tlv(t: int, v: bytes) -> bytes:
    return bytes((len(v) + 1, t)) + v


def frame(magic: bytes, payload: bytes) -> bytes:
    return magic + len(payload).to_bytes(2, "big") + payload


# --- commands: must match the literal hex strings in BottleConnection.java ---


def test_commands_match_app() -> None:
    assert p.cmd_set_goal(2000).hex() == "505400040305" + "07d0"
    assert p.cmd_set_today_amount(350).hex() == "505400040304" + "015e"
    assert p.CMD_CONTROL_LIGHT.hex() == "50540003021d01"
    assert p.cmd_ack_water_logs(3).hex() == "525000040306" + f"{3 * 13:04x}"
    assert (
        p.cmd_reminder_light(p.LightMode.WARMTH, p.LightColor.CYAN).hex()
        == "5054000605fb" + "05" + "00ffff"
    )
    when = datetime(2026, 12, 17, 18, 5, 9)
    assert p.cmd_set_time(when).hex() == "505400080703" + "1a0c1112" + "0509"
    # Full sync, same layout as requestSyncData with the app's default reminder.
    reminder = bytes.fromhex("00080014003C")
    assert (
        p.cmd_sync(2000, when, reminder).hex()
        == "505400140305" + "07d0" + "0703" + "1a0c11120509" + "0726" + "00080014003c"
    )
    assert p.DEFAULT_REMINDER.to_bytes() == reminder


def test_reminder_encoding() -> None:
    # Value reported by a real Boost: smart, 08:00-20:00, every 45 minutes.
    real = p.Reminder.from_bytes(bytes.fromhex("02080014002d"))
    assert real == p.Reminder(p.ReminderMode.SMART, 480, 1200, 45)
    assert real.to_bytes().hex() == "02080014002d"
    periodic = p.Reminder(p.ReminderMode.PERIODIC, 7 * 60 + 30, 22 * 60, 90)
    # requestUpdateReminder: "505400080726" + toBottleFormData()
    assert p.cmd_set_reminder(periodic).hex() == "505400080726" + "01071e16005a"


# --- synthetic full-data frames laid out as the TLV list the offsets imply ---


def vita_frame() -> bytes:
    payload = (
        tlv(p.T_TEMPERATURE, bytes([23]))  # [4..6]   temp @6
        + tlv(p.T_BATTERY, bytes([87]))  # [7..9]   power @9
        + tlv(p.T_DATETIME, bytes([26, 12, 17, 9, 30, 15]))  # [10..17] date @12
        + tlv(p.T_TODAY_AMOUNT, (640).to_bytes(2, "big"))  # [18..21]
        + tlv(p.T_GOAL, (2500).to_bytes(2, "big"))  # [22..25]
        + tlv(0x09, (123).to_bytes(2, "big"))  # [26..29] version @28
        + tlv(0x0A, b"\x00")  # [30..32]
        + tlv(p.T_CHARGING, b"\x01")  # [33..35] charging @34? see below
    )
    # Offsets in the app: charging @34, tds @45..46, volume @49..50 (total 53).
    payload = bytearray(payload)
    data = bytearray(p.MAGIC_RP + b"\x00\x31" + bytes(49))
    data[4 : 4 + len(payload)] = payload
    data[34] = 1
    data[45:47] = (180).to_bytes(2, "big")
    data[49:51] = (265).to_bytes(2, "big")
    return bytes(data)


def test_parse_vita() -> None:
    s = p.parse_full_data(vita_frame())
    assert s.model is p.BottleModel.VITA
    assert s.temperature == 23
    assert s.battery == 87
    assert s.bottle_time == datetime(2026, 12, 17, 9, 30, 15)
    assert s.firmware == "1.2.3"
    assert s.charging is True
    assert s.tds == 180
    assert s.volume == 265
    assert s.volume_percent == 50


def test_parse_boost() -> None:
    data = bytearray(p.MAGIC_RP + b"\x00\x27" + bytes(39))
    data[6] = 42
    data[9:15] = bytes([26, 1, 2, 3, 4, 5])
    data[25:27] = (210).to_bytes(2, "big")
    data[31] = 0
    s = p.parse_full_data(bytes(data))
    assert s.model is p.BottleModel.BOOST
    assert s.battery == 42
    assert s.firmware == "2.1.0"
    assert s.charging is False
    assert s.bottle_time == datetime(2026, 1, 2, 3, 4, 5)
    assert s.volume_percent is None


def test_negative_temperature_report() -> None:
    s = p.BottleState(model=p.BottleModel.VITA)
    assert p.apply_report(s, frame(p.MAGIC_RT, tlv(p.T_TEMPERATURE, b"\xfe")))
    assert s.temperature == -2
    assert p.apply_report(s, frame(p.MAGIC_RT, tlv(p.T_TDS, (99).to_bytes(2, "big"))))
    assert s.tds == 99
    assert p.apply_report(s, frame(p.MAGIC_RT, tlv(p.T_CHARGING, b"\x02")))
    assert s.charging is True


# --- decoder ---


def log_record(ts: tuple, amount: int, drink: bool = True) -> bytes:
    return bytes(ts) + amount.to_bytes(2, "big") + (150).to_bytes(2, "big") + bytes(
        [21, 0, 0 if drink else 1]
    )


def test_decoder_reassembles_split_frame() -> None:
    dec = p.NotificationDecoder()
    raw = vita_frame()
    assert dec.feed(raw[:20]) == []
    assert dec.feed(raw[20:40]) == []
    events = dec.feed(raw[40:])
    assert [e.kind for e in events] == [p.EV_FULL_DATA]
    assert events[0].data["state"].battery == 87


def test_decoder_water_logs() -> None:
    dec = p.NotificationDecoder()
    r1 = log_record((26, 12, 17, 8, 0, 0), 120)
    r2 = log_record((26, 12, 17, 9, 0, 0), 300, drink=False)
    r3 = log_record((26, 12, 17, 10, 15, 0), 80)
    # Chunk length counts the 06 byte; the stream length counts each chunk's
    # [len][06] header as well (as observed on a real Boost bottle).
    total = (2 + 26) + (2 + 13)
    first = p.MAGIC_PT + total.to_bytes(2, "big") + bytes([27, 0x06]) + r1 + r2
    sub = bytes([14, 0x06]) + r3
    (ev1,) = dec.feed(first)
    assert ev1.kind == p.EV_LOGS_START
    assert ev1.data["total_bytes"] == total and ev1.data["bytes"] == 28
    assert ev1.data["count"] == 2
    assert [l.amount for l in ev1.data["logs"]] == [120, 300]
    assert ev1.data["logs"][1].is_drink is False
    (ev2,) = dec.feed(sub)
    assert ev2.kind == p.EV_LOGS_CHUNK and ev2.data["count"] == 1
    assert ev2.data["bytes"] == 15
    log = ev2.data["logs"][0]
    assert log.timestamp == datetime(2026, 12, 17, 10, 15)
    assert log.temperature == 21 and log.tds == 150


# --- frames captured from a real WaterH Boost 32oz (firmware 1.1.3) ---

BOOST_FULL = (
    "5250002702024c07031a0c11153307030401ae03050cb205100071000d02170007260208"
    "0014002d022a01"
)
BOOST_LOGS = [
    "5054027c69061a0c0b040c2e002c0000015a001a0c0b04123400160000015a001a0c0b0f3b"
    "21006300000159001a0c0b111c2b008800000159001a0c0b112415003100000159001a0c0b"
    "113919002800000159001a0c0b120213002500000159001a0c0b12051e00220000015900",
    "69061a0c0b122719001b00000159001a0c0b14280d003100000159001a0c0c023712001c00"
    "000158001a0c0c0a0604001600000157001a0c0c0b1923002400000157001a0c0c0c371000"
    "4f00000157001a0c0c0c3715003200000157001a0c0c0d222600350000015700",
    "69061a0c0c0d222e005b00000157001a0c0c0e2c07001200000157001a0c0c0e2c3b004100"
    "000157001a0c0c0e2d04002d00000157001a0c0c0e2e1f002d00000157001a0c0c0e303200"
    "1900000157001a0c0c0e3036002d00000157001a0c0c0e333600100000015700",
    "69061a0c0c0f170a008000000157001a0c0c13041b005200000157001a0c0c130420003800"
    "000157001a0c0c13221d005c00000157001a0c0c14320d001900000157001a0c0c15160b00"
    "2700000157001a0c0c173b23002b00000156001a0c0c173b34001a0000015600",
    "69061a0c0d002923003100000156001a0c0d010539002300000156001a0c0d03351a001e00"
    "000156001a0c0d033a1c002500000156001a0c0d0c1815002300000155001a0c0d0d261600"
    "2b00000155001a0c0d0f1f01001e00000155001a0c0d13302b00720000015500",
    "69061a0c0d141036004f00000155001a0c0d143a20006c00000155001a0c0d150714003000"
    "000155001a0c0d161633002300000154001a0c0d170829002d00000154001a0c0e00201900"
    "2500000154001a0c0e003420002f00000154001a0c0e040a0900360000015400",
]


def test_real_boost_full_data() -> None:
    (event,) = p.NotificationDecoder().feed(bytes.fromhex(BOOST_FULL))
    state = event.data["state"]
    assert state.model is p.BottleModel.BOOST
    assert state.battery == 76
    assert state.firmware == "1.1.3"
    assert state.bottle_time == datetime(2026, 12, 17, 21, 51, 7)
    assert state.today_amount == 430
    assert state.goal == 3250
    assert state.reminder == "02080014002d"
    assert state.charging is False


def test_real_boost_log_stream_completes() -> None:
    dec = p.NotificationDecoder()
    total = received = records = 0
    for chunk in BOOST_LOGS:
        (event,) = dec.feed(bytes.fromhex(chunk))
        if event.kind == p.EV_LOGS_START:
            total = event.data["total_bytes"]
        received += event.data["bytes"]
        records += event.data["count"]
    assert (total, received, records) == (636, 636, 48)


def test_recalibrate_and_signature_frames() -> None:
    assert p.CMD_RECALIBRATE.hex() == "5054000302a601"
    dec = p.NotificationDecoder()
    (ev,) = dec.feed(frame(p.MAGIC_RT, tlv(p.T_RECALIBRATE, b"\x03")))
    assert ev.kind == p.EV_RECALIBRATE and ev.data["code"] == p.RECALIBRATE_SUCCEEDED
    # requestStartOTA-style open: 5054 000a 09 20 [h][w][checksum]
    assert p.cmd_signature_open(40, 36, 0x1952).hex() == (
        "5054000a0920" + "0024" + "0028" + "00001952"
    )
    assert p.CMD_SIGNATURE_END.hex() == "50540003022000"
    assert p.CMD_SIGNATURE_CLEAR.hex() == "505400040320ffff"
    ready = frame(p.MAGIC_RP, tlv(p.T_SIGNATURE, bytes(8)))
    assert dec.feed(ready)[0].kind == p.EV_SIGNATURE_READY
    (ack,) = dec.feed(frame(p.MAGIC_RP, tlv(p.T_SIGNATURE, b"\x02")))
    assert ack.kind == p.EV_SIGNATURE_ACK and ack.data["seq"] == 2


def test_decoder_responses() -> None:
    dec = p.NotificationDecoder()
    no_logs = frame(p.MAGIC_RP, tlv(p.T_WATER_LOG, b"\x00"))
    assert dec.feed(no_logs)[0].kind == p.EV_LOGS_NONE
    some = frame(p.MAGIC_RP, tlv(p.T_WATER_LOG, b"\x01"))
    assert dec.feed(some)[0].kind == p.EV_LOGS_AVAILABLE
    sync = p.MAGIC_RP + b"\x00\x0f" + bytes(15)
    assert dec.feed(sync)[0].kind == p.EV_SYNC_ACK
    report = frame(p.MAGIC_RT, tlv(p.T_BATTERY, b"\x50"))
    assert dec.feed(report)[0].kind == p.EV_REPORT


def test_parse_tlvs_rejects_garbage() -> None:
    assert p.parse_tlvs(b"\x05\x01\x00") is None
    assert p.parse_tlvs(tlv(1, b"\x02") + tlv(5, b"\x07\xd0")) == {
        1: b"\x02",
        5: b"\x07\xd0",
    }
