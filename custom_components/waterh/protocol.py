"""WaterH smart bottle BLE protocol.

Reverse engineered from the official waterH Android app (com.waterh 3.5.1).
This module is pure Python (no Home Assistant imports) so it can be unit tested.

Transport
---------
* Commands are written to service FFE5 / characteristic FFE9.
* The bottle answers with notifications on service FFE0 / characteristic FFE4.

Frame layout
------------
    [magic 2B][length 2B big endian][payload ...]

Magic values:
    47 54 "GT"  app -> bottle   read request
    50 54 "PT"  app -> bottle   write request  /  bottle -> app water log stream
    52 50 "RP"  bottle -> app   response       /  app -> bottle log acknowledge
    52 54 "RT"  bottle -> app   unsolicited report (value changed)

The payload is a list of TLVs: ``[len][type][value (len-1 bytes)]``.

Known TLV types:
    0x01 temperature (signed, °C)        0x02 battery (%)
    0x03 date/time YY MM DD hh mm ss     0x04 today's intake (mL, 2B)
    0x05 daily goal (mL, 2B)             0x06 water logs
    0x08 water volume (2B)               0x17 charging (1/2 = charging)
    0x1B language                        0x1C registration
    0x1D light control                   0x20 signature image
    0x26 reminder (6B)                   0x28 TDS (ppm, 2B)
    0xA1 / 0xA6 recalibrate              0xF4 exit factory mode
    0xFB reminder light (mode + RGB)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

NOTIFY_SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
NOTIFY_CHAR_UUID = "0000ffe4-0000-1000-8000-00805f9b34fb"
WRITE_SERVICE_UUID = "0000ffe5-0000-1000-8000-00805f9b34fb"
WRITE_CHAR_UUID = "0000ffe9-0000-1000-8000-00805f9b34fb"

DEVICE_NAME_PREFIX = "WaterH"

MAGIC_GT = b"\x47\x54"
MAGIC_PT = b"\x50\x54"
MAGIC_RP = b"\x52\x50"
MAGIC_RT = b"\x52\x54"

T_TEMPERATURE = 0x01
T_BATTERY = 0x02
T_DATETIME = 0x03
T_TODAY_AMOUNT = 0x04
T_GOAL = 0x05
T_WATER_LOG = 0x06
T_VOLUME = 0x08
T_CHARGING = 0x17
T_LANGUAGE = 0x1B
T_REGISTRATION = 0x1C
T_LIGHT_CONTROL = 0x1D
T_SIGNATURE = 0x20
T_REMINDER = 0x26
T_TDS = 0x28
T_RECALIBRATE = 0xA1
T_REMINDER_LIGHT = 0xFB

# Length field of the full data response identifies the model.
FULL_DATA_LEN_VITA = 0x31  # model "001": has temperature, TDS and volume
FULL_DATA_LEN_BOOST = 0x27  # model "003": battery / clock only
SYNC_RESPONSE_LEN = 0x0F

LOG_RECORD_SIZE = 13

# Volume -> percentage conversion used by the app for model 001.
VITA_VOLUME_FULL = 530


class BottleModel(str, Enum):
    """Bottle hardware family."""

    VITA = "vita"
    BOOST = "boost"


class LightMode(str, Enum):
    """Reminder light animation."""

    DEFAULT_BLUE = "default_blue"
    BREATHE = "breathe"
    CALM = "calm"
    RAINBOW_PULSE = "rainbow_pulse"
    WARMTH = "warmth"
    CHRISTMAS = "christmas"


LIGHT_MODE_CODES: dict[LightMode, int] = {
    LightMode.DEFAULT_BLUE: 0x00,
    LightMode.BREATHE: 0x01,
    LightMode.CALM: 0x02,
    LightMode.RAINBOW_PULSE: 0x03,
    LightMode.WARMTH: 0x05,
    LightMode.CHRISTMAS: 0x06,
}


class LightColor(str, Enum):
    """Reminder light colour."""

    RED = "red"
    YELLOW = "yellow"
    GREEN = "green"
    CYAN = "cyan"
    BLUE = "blue"
    PURPLE = "purple"
    WHITE = "white"


LIGHT_COLOR_RGB: dict[LightColor, bytes] = {
    LightColor.RED: b"\xff\x00\x00",
    LightColor.YELLOW: b"\xff\xff\x00",
    LightColor.GREEN: b"\x00\xff\x00",
    LightColor.CYAN: b"\x00\xff\xff",
    LightColor.BLUE: b"\x00\x00\xff",
    LightColor.PURPLE: b"\xff\x00\xff",
    LightColor.WHITE: b"\xff\xff\xff",
}


# --------------------------------------------------------------------------
# Command builders
# --------------------------------------------------------------------------


def _tlv(tlv_type: int, value: bytes) -> bytes:
    return bytes((len(value) + 1, tlv_type)) + value


def _frame(magic: bytes, payload: bytes) -> bytes:
    return magic + len(payload).to_bytes(2, "big") + payload


CMD_GET_ALL = bytes.fromhex("47540001ff")
CMD_GET_WATER_LOGS = bytes.fromhex("4754000106")


def cmd_set_goal(goal_ml: int) -> bytes:
    """Set the daily goal (``requestUpdateGoal``)."""
    return _frame(MAGIC_PT, _tlv(T_GOAL, int(goal_ml).to_bytes(2, "big")))


def cmd_set_today_amount(amount_ml: int) -> bytes:
    """Tell the bottle today's total intake (``requestSyncAmount``)."""
    return _frame(MAGIC_PT, _tlv(T_TODAY_AMOUNT, int(amount_ml).to_bytes(2, "big")))


def _datetime_bytes(when: datetime) -> bytes:
    return bytes(
        (when.year % 100, when.month, when.day, when.hour, when.minute, when.second)
    )


def cmd_set_time(when: datetime) -> bytes:
    """Set only the bottle clock (time TLV of ``requestSyncData``)."""
    return _frame(MAGIC_PT, _tlv(T_DATETIME, _datetime_bytes(when)))


def cmd_sync(goal_ml: int, when: datetime, reminder: bytes) -> bytes:
    """Full sync exactly as the app sends it: goal + clock + reminder."""
    if len(reminder) != 6:
        raise ValueError("reminder must be 6 bytes")
    payload = (
        _tlv(T_GOAL, int(goal_ml).to_bytes(2, "big"))
        + _tlv(T_DATETIME, _datetime_bytes(when))
        + _tlv(T_REMINDER, reminder)
    )
    return _frame(MAGIC_PT, payload)


class ReminderMode(str, Enum):
    """Hydration reminder type (``ReminderType``)."""

    OFF = "off"  # also the app's "periodic" with "glow bottle" unticked
    PERIODIC = "periodic"  # glow every interval
    SMART = "smart"  # glow if nothing was drunk during the interval


REMINDER_MODE_CODES: dict[ReminderMode, int] = {
    ReminderMode.OFF: 0x00,
    ReminderMode.PERIODIC: 0x01,
    ReminderMode.SMART: 0x02,
}

# Interval choices offered by the app (minutes).
REMINDER_INTERVALS = (15, 30, 45, 60, 90, 120)


@dataclass(frozen=True)
class Reminder:
    """Reminder schedule: ``[mode][start hh][start mm][end hh][end mm][interval]``."""

    mode: ReminderMode
    start_min: int  # minutes after midnight ("wake up")
    end_min: int  # minutes after midnight ("sleep")
    interval_min: int

    def to_bytes(self) -> bytes:
        """``Reminder.toBottleFormData``."""
        return bytes(
            (
                REMINDER_MODE_CODES[self.mode],
                self.start_min // 60,
                self.start_min % 60,
                self.end_min // 60,
                self.end_min % 60,
                self.interval_min & 0xFF,
            )
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> Reminder:
        codes = {v: k for k, v in REMINDER_MODE_CODES.items()}
        return cls(
            mode=codes.get(data[0], ReminderMode.OFF),
            start_min=data[1] * 60 + data[2],
            end_min=data[3] * 60 + data[4],
            interval_min=data[5],
        )


# The app's DEFAULT_REMINDER: off, 08:00-20:00, every 60 minutes.
DEFAULT_REMINDER = Reminder(ReminderMode.OFF, 8 * 60, 20 * 60, 60)


def cmd_set_reminder(reminder: Reminder) -> bytes:
    """``requestUpdateReminder``: ``505400080726`` + 6 bytes."""
    return _frame(MAGIC_PT, _tlv(T_REMINDER, reminder.to_bytes()))


def cmd_reminder_light(mode: LightMode, color: LightColor) -> bytes:
    """Configure the reminder light (``requestReminderLight``)."""
    value = bytes((LIGHT_MODE_CODES[mode],)) + LIGHT_COLOR_RGB[color]
    return _frame(MAGIC_PT, _tlv(T_REMINDER_LIGHT, value))


CMD_CONTROL_LIGHT = bytes.fromhex("50540003021d01")

# ``requestRecalibrate(empty=false)``: the only variant the app uses.  The
# bottle answers with RT reports of type 0xA1: 2 = started, 3 = done, 4 = failed.
CMD_RECALIBRATE = bytes.fromhex("5054000302a601")
RECALIBRATE_STARTED = 2
RECALIBRATE_SUCCEEDED = 3
RECALIBRATE_FAILED = 4

# Display text ("signature") transfer, see ``TextSignatureManager``.
SIGNATURE_PACKET_SIZE = 100
CMD_SIGNATURE_END = bytes.fromhex("50540003022000")
CMD_SIGNATURE_CLEAR = bytes.fromhex("505400040320ffff")


def cmd_signature_open(width: int, height: int, checksum: int) -> bytes:
    """Announce an image: ``[09 20][height 2B][width 2B][checksum 4B]``."""
    value = (
        height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + (checksum & 0xFFFFFFFF).to_bytes(4, "big")
    )
    return _frame(MAGIC_PT, _tlv(T_SIGNATURE, value))


def cmd_ack_water_logs(total_logs: int) -> bytes:
    """Acknowledge received logs; the bottle then deletes them.

    Mirrors ``requestReceivedWaterLogSize`` (note the ``RP`` magic).
    """
    return _frame(
        MAGIC_RP, _tlv(T_WATER_LOG, (total_logs * LOG_RECORD_SIZE).to_bytes(2, "big"))
    )


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def _s8(value: int) -> int:
    return value - 256 if value > 127 else value


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _version(raw: int) -> str:
    return f"{raw // 100}.{(raw % 100) // 10}.{raw % 10}"


def _datetime_from(data: bytes) -> datetime | None:
    try:
        return datetime(2000 + data[0], data[1], data[2], data[3], data[4], data[5])
    except (ValueError, IndexError):
        return None


def parse_tlvs(payload: bytes) -> dict[int, bytes] | None:
    """Parse a TLV payload, returning ``None`` if it is not well formed."""
    result: dict[int, bytes] = {}
    pos = 0
    while pos < len(payload):
        length = payload[pos]
        if length == 0 or pos + 1 + length > len(payload):
            return None
        result[payload[pos + 1]] = bytes(payload[pos + 2 : pos + 1 + length])
        pos += 1 + length
    return result


@dataclass
class BottleState:
    """Live values reported by the bottle."""

    model: BottleModel
    battery: int | None = None
    charging: bool | None = None
    temperature: int | None = None
    tds: int | None = None
    volume: int | None = None
    firmware: str | None = None
    bottle_time: datetime | None = None
    today_amount: int | None = None
    goal: int | None = None
    reminder: str | None = None  # 6 byte reminder schedule, hex
    raw: str | None = None

    @property
    def volume_percent(self) -> int | None:
        """Fill level as the app computes it (model 001 only)."""
        if self.volume is None or self.model is not BottleModel.VITA:
            return None
        return max(0, min(100, round(self.volume / VITA_VOLUME_FULL * 100)))


def parse_full_data(frame: bytes) -> BottleState:
    """Parse the full data response (``buildFrom001Data`` / ``buildFrom003Data``)."""
    if frame[3] == FULL_DATA_LEN_VITA:
        state = BottleState(
            model=BottleModel.VITA,
            temperature=_s8(frame[6]),
            battery=frame[9],
            bottle_time=_datetime_from(frame[12:18]),
            firmware=_version(_u16(frame, 28)),
            charging=frame[34] in (1, 2),
            tds=_u16(frame, 45),
            volume=_u16(frame, 49),
        )
    elif frame[3] == FULL_DATA_LEN_BOOST:
        state = BottleState(
            model=BottleModel.BOOST,
            battery=frame[6],
            bottle_time=_datetime_from(frame[9:15]),
            firmware=_version(_u16(frame, 25)),
            charging=frame[31] in (1, 2),
        )
    else:
        raise ValueError(f"unknown full data frame: {frame.hex()}")

    state.raw = frame.hex()
    # The payload is a TLV list; pick up values the app does not read itself.
    tlvs = parse_tlvs(frame[4 : 4 + _u16(frame, 2)])
    if tlvs:
        if (v := tlvs.get(T_TODAY_AMOUNT)) is not None and len(v) == 2:
            state.today_amount = _u16(v, 0)
        if (v := tlvs.get(T_GOAL)) is not None and len(v) == 2:
            state.goal = _u16(v, 0)
        if (v := tlvs.get(T_REMINDER)) is not None and len(v) == 6:
            state.reminder = v.hex()
    return state


def apply_report(state: BottleState, frame: bytes) -> bool:
    """Apply an ``RT`` report frame (``BottleConnection.updateBottleData``)."""
    if len(frame) < 7:
        return False
    kind = frame[5]
    if kind == T_TEMPERATURE:
        state.temperature = _s8(frame[6])
    elif kind == T_BATTERY:
        state.battery = frame[6]
    elif kind == T_CHARGING:
        state.charging = frame[6] in (1, 2)
    elif kind == T_VOLUME and len(frame) >= 8:
        state.volume = _u16(frame, 6)
    elif kind == T_TDS and len(frame) >= 8:
        state.tds = _u16(frame, 6)
    else:
        return False
    return True


@dataclass(frozen=True)
class WaterLog:
    """One record from the bottle's offline log."""

    timestamp: datetime  # bottle local time, naive
    amount: int  # mL
    tds: int
    temperature: int
    is_drink: bool  # False for "add" (refill) records

    @property
    def key(self) -> str:
        """Stable identifier used to de-duplicate records."""
        return f"{self.timestamp.isoformat()}|{self.amount}|{int(self.is_drink)}"


def parse_log_records(data: bytes) -> list[WaterLog]:
    """Parse consecutive 13 byte records (``BleGattManager.parseWaterLog``)."""
    logs: list[WaterLog] = []
    for i in range(0, len(data) - LOG_RECORD_SIZE + 1, LOG_RECORD_SIZE):
        rec = data[i : i + LOG_RECORD_SIZE]
        when = _datetime_from(rec[0:6])
        if when is None:
            continue
        logs.append(
            WaterLog(
                timestamp=when,
                amount=_u16(rec, 6),
                tds=_u16(rec, 8),
                temperature=_s8(rec[10]),
                is_drink=rec[12] == 0,
            )
        )
    return logs


# --------------------------------------------------------------------------
# Notification decoder
# --------------------------------------------------------------------------


@dataclass
class Event:
    """Decoded notification."""

    kind: str
    data: dict[str, Any] = field(default_factory=dict)


EV_FULL_DATA = "full_data"
EV_REPORT = "report"
EV_SYNC_ACK = "sync_ack"
EV_LOGS_START = "logs_start"
EV_LOGS_CHUNK = "logs_chunk"
EV_LOGS_NONE = "logs_none"
EV_LOGS_AVAILABLE = "logs_available"
EV_RESPONSE = "response"
EV_RECALIBRATE = "recalibrate"
EV_SIGNATURE_READY = "signature_ready"
EV_SIGNATURE_ACK = "signature_ack"
EV_UNKNOWN = "unknown"


class NotificationDecoder:
    """Turn raw notifications into :class:`Event` objects.

    Re-assembles ``RP``/``RT`` frames that were split across several
    notifications (when the negotiated MTU is small).
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._expected = 0

    def feed(self, value: bytes) -> list[Event]:
        if self._buffer:
            self._buffer.extend(value)
            if len(self._buffer) < self._expected:
                return []
            value = bytes(self._buffer)
            self._buffer.clear()
            self._expected = 0
        elif value[:2] in (MAGIC_RP, MAGIC_RT) and len(value) >= 4:
            expected = 4 + _u16(value, 2)
            if len(value) < expected:
                self._buffer.extend(value)
                self._expected = expected
                return []
        return self._decode(bytes(value))

    @staticmethod
    def _decode(value: bytes) -> list[Event]:
        if len(value) < 2:
            return [Event(EV_UNKNOWN, {"raw": value.hex()})]
        magic = value[:2]

        if magic == MAGIC_RP and len(value) >= 4:
            if len(value) >= 7 and value[5] == T_SIGNATURE:
                if value[3] == 3 and value[4] == 2:
                    return [Event(EV_SIGNATURE_ACK, {"seq": value[6]})]
                if value[3] == 10 and value[4] == 9:
                    return [Event(EV_SIGNATURE_READY, {"raw": value.hex()})]
                return [Event(EV_RESPONSE, {"type": T_SIGNATURE, "raw": value.hex()})]
            if value[2] == 0 and value[3] in (FULL_DATA_LEN_VITA, FULL_DATA_LEN_BOOST):
                return [Event(EV_FULL_DATA, {"state": parse_full_data(value)})]
            if value[2] == 0 and value[3] == SYNC_RESPONSE_LEN:
                return [Event(EV_SYNC_ACK, {"raw": value.hex()})]
            if len(value) >= 7 and value[5] == T_WATER_LOG:
                kind = EV_LOGS_AVAILABLE if value[6] == 1 else EV_LOGS_NONE
                return [Event(kind)]
            return [Event(EV_RESPONSE, {"raw": value.hex()})]

        if magic == MAGIC_RT:
            if len(value) >= 7 and value[5] == T_RECALIBRATE:
                return [Event(EV_RECALIBRATE, {"code": value[6]})]
            return [Event(EV_REPORT, {"frame": value})]

        if magic == MAGIC_PT and len(value) >= 6 and value[5] == T_WATER_LOG:
            # The length field is the byte size of the whole stream, which
            # includes every chunk's [len][06] header (chunk length counts the
            # 06 byte, so each chunk is chunk + 1 bytes).
            chunk = value[4]
            body = value[5 + 1 : 5 + chunk]
            return [
                Event(
                    EV_LOGS_START,
                    {
                        "total_bytes": _u16(value, 2),
                        "bytes": chunk + 1,
                        "count": len(body) // LOG_RECORD_SIZE,
                        "logs": parse_log_records(body),
                    },
                )
            ]

        if value[1] == T_WATER_LOG:
            chunk = value[0]
            body = value[2 : 1 + chunk]
            return [
                Event(
                    EV_LOGS_CHUNK,
                    {
                        "bytes": chunk + 1,
                        "count": len(body) // LOG_RECORD_SIZE,
                        "logs": parse_log_records(body),
                    },
                )
            ]

        return [Event(EV_UNKNOWN, {"raw": value.hex()})]
