"""BLE session handling for WaterH bottles."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    establish_connection,
)

from .const import LOG_BATCH_RECORDS
from .protocol import (
    CMD_GET_ALL,
    CMD_GET_WATER_LOGS,
    CMD_RECALIBRATE,
    CMD_SIGNATURE_CLEAR,
    CMD_SIGNATURE_END,
    EV_FULL_DATA,
    EV_LOGS_CHUNK,
    EV_LOGS_NONE,
    EV_LOGS_START,
    EV_RECALIBRATE,
    EV_REPORT,
    EV_SIGNATURE_ACK,
    EV_SIGNATURE_READY,
    EV_SYNC_ACK,
    NOTIFY_CHAR_UUID,
    RECALIBRATE_FAILED,
    RECALIBRATE_SUCCEEDED,
    SIGNATURE_PACKET_SIZE,
    WRITE_CHAR_UUID,
    BottleState,
    Event,
    NotificationDecoder,
    WaterLog,
    apply_report,
    cmd_ack_water_logs,
    cmd_signature_open,
)
from .signature import SignatureImage

_LOGGER = logging.getLogger(__name__)

DATA_TIMEOUT = 10.0
LOGS_TIMEOUT = 15.0
LOGS_CLEAR_WAIT = 0.5  # what the app waits after clearing records
COMMAND_GAP = 0.3
RECALIBRATE_TIMEOUT = 30.0
SIGNATURE_STEP_TIMEOUT = 5.0


class WaterHError(Exception):
    """Communication with the bottle failed."""


@dataclass
class SessionResult:
    """What one connection to the bottle produced."""

    state: BottleState | None = None
    logs: list[WaterLog] = field(default_factory=list)
    # Records the bottle sent, including any that could not be parsed.
    log_records: int = 0
    logs_complete: bool = False
    logs_acknowledged: bool = False
    recalibrate_code: int | None = None
    signature_sent: bool = False


class WaterHClient:
    """Connects to a bottle, runs a short exchange and disconnects.

    The bottle accepts a single BLE connection, so we never hold it open:
    that keeps the phone app usable as well.
    """

    def __init__(
        self, ble_device_callback: Callable[[], BLEDevice | None], name: str
    ) -> None:
        self._ble_device_callback = ble_device_callback
        self._name = name
        self._lock = asyncio.Lock()

    async def run_session(
        self,
        *,
        read_state: bool = True,
        save_logs: Callable[[SessionResult], Awaitable[bool]] | None = None,
        commands: list[bytes] | None = None,
        commands_after_state: Callable[[BottleState], list[bytes]] | None = None,
        recalibrate: bool = False,
        signature: SignatureImage | None = None,
        clear_signature: bool = False,
    ) -> SessionResult:
        """Connect, perform the requested steps, then disconnect.

        With ``save_logs`` the drink log is read as well. The bottle sends it
        in batches; each time one has arrived completely, ``save_logs`` must
        store it and return whether the bottle may delete it. ``logs`` in the
        result is the last batch.
        """
        async with self._lock:
            device = self._ble_device_callback()
            if device is None:
                raise WaterHError(
                    f"{self._name} hasn't been heard by any Bluetooth adapter or "
                    "proxy recently. Wake it (pick it up or tap the display) and "
                    "make sure the phone app isn't connected to it"
                )
            try:
                return await self._run(
                    device,
                    read_state=read_state,
                    save_logs=save_logs,
                    commands=commands or [],
                    commands_after_state=commands_after_state,
                    recalibrate=recalibrate,
                    signature=signature,
                    clear_signature=clear_signature,
                )
            except (BleakError, TimeoutError, asyncio.TimeoutError) as err:
                raise WaterHError(f"{self._name}: {err}") from err

    async def _run(
        self,
        device: BLEDevice,
        *,
        read_state: bool,
        save_logs: Callable[[SessionResult], Awaitable[bool]] | None,
        commands: list[bytes],
        commands_after_state: Callable[[BottleState], list[bytes]] | None,
        recalibrate: bool,
        signature: SignatureImage | None,
        clear_signature: bool,
    ) -> SessionResult:
        result = SessionResult()
        decoder = NotificationDecoder()
        state_ready = asyncio.Event()
        logs_done = asyncio.Event()
        logs_total_bytes: int | None = None
        logs_received_bytes = 0
        pending_reports: list[bytes] = []
        recalibrate_done = asyncio.Event()
        signature_events: asyncio.Queue[Event] = asyncio.Queue()

        def on_event(event: Event) -> None:
            nonlocal logs_total_bytes, logs_received_bytes
            if event.kind == EV_FULL_DATA:
                result.state = event.data["state"]
                for frame in pending_reports:
                    apply_report(result.state, frame)
                pending_reports.clear()
                state_ready.set()
            elif event.kind == EV_REPORT:
                if result.state is None:
                    pending_reports.append(event.data["frame"])
                else:
                    apply_report(result.state, event.data["frame"])
            elif event.kind == EV_LOGS_NONE:
                result.logs_complete = True
                logs_done.set()
            elif event.kind in (EV_LOGS_START, EV_LOGS_CHUNK):
                if event.kind == EV_LOGS_START:
                    logs_total_bytes = event.data["total_bytes"]
                    logs_received_bytes = 0
                    result.logs.clear()
                    result.log_records = 0
                logs_received_bytes += event.data["bytes"]
                result.logs.extend(event.data["logs"])
                result.log_records += event.data["count"]
                if (
                    logs_total_bytes is not None
                    and logs_received_bytes >= logs_total_bytes
                ):
                    result.logs_complete = True
                    logs_done.set()
            elif event.kind == EV_RECALIBRATE:
                _LOGGER.debug("%s: recalibrate status %s", self._name, event.data["code"])
                result.recalibrate_code = event.data["code"]
                if event.data["code"] in (RECALIBRATE_SUCCEEDED, RECALIBRATE_FAILED):
                    recalibrate_done.set()
            elif event.kind in (EV_SIGNATURE_READY, EV_SIGNATURE_ACK):
                signature_events.put_nowait(event)
            elif event.kind == EV_SYNC_ACK:
                _LOGGER.debug("%s: settings sync acknowledged", self._name)

        def on_notify(_sender: object, data: bytearray) -> None:
            _LOGGER.debug("%s <- %s", self._name, bytes(data).hex())
            try:
                for event in decoder.feed(bytes(data)):
                    on_event(event)
            except Exception:  # noqa: BLE001 - never kill the notify loop
                _LOGGER.exception("%s: failed to decode %s", self._name, data.hex())

        client = await establish_connection(
            BleakClientWithServiceCache,
            device,
            self._name,
            ble_device_callback=self._ble_device_callback,
            max_attempts=3,
        )
        try:
            write_char = client.services.get_characteristic(WRITE_CHAR_UUID)
            if write_char is None:
                raise WaterHError("write characteristic FFE9 not found")
            with_response = "write" in write_char.properties

            async def write(payload: bytes) -> None:
                _LOGGER.debug("%s -> %s", self._name, payload.hex())
                await client.write_gatt_char(
                    write_char, payload, response=with_response
                )
                await asyncio.sleep(COMMAND_GAP)

            await client.start_notify(NOTIFY_CHAR_UUID, on_notify)
            _LOGGER.debug("%s: connected, MTU %s", self._name, getattr(client, "mtu_size", None))

            if read_state or commands_after_state:
                await write(CMD_GET_ALL)
                await asyncio.wait_for(state_ready.wait(), DATA_TIMEOUT)

            for payload in commands:
                await write(payload)

            if commands_after_state and result.state is not None:
                for payload in commands_after_state(result.state):
                    await write(payload)

            previous: list[WaterLog] | None = None
            while save_logs:
                logs_done.clear()
                logs_total_bytes = None
                logs_received_bytes = 0
                result.logs = []
                result.log_records = 0
                result.logs_complete = False
                await write(CMD_GET_WATER_LOGS)
                try:
                    await asyncio.wait_for(logs_done.wait(), LOGS_TIMEOUT)
                except (TimeoutError, asyncio.TimeoutError):
                    _LOGGER.warning(
                        "%s: water log transfer incomplete (%s of %s bytes)",
                        self._name,
                        logs_received_bytes,
                        logs_total_bytes,
                    )
                # Like the app: delete the records only after they are safe.
                if not (
                    result.logs_complete
                    and await save_logs(result)
                    and result.log_records
                ):
                    break
                await write(cmd_ack_water_logs(result.log_records))
                result.logs_acknowledged = True
                # A full batch may have more behind it. The same one again
                # means the bottle didn't clear it.
                if result.log_records < LOG_BATCH_RECORDS or result.logs == previous:
                    break
                previous = result.logs
                await asyncio.sleep(LOGS_CLEAR_WAIT)

            if clear_signature:
                await write(CMD_SIGNATURE_CLEAR)

            if signature is not None:
                await self._send_signature(write, signature, signature_events)
                result.signature_sent = True

            if recalibrate:
                await write(CMD_RECALIBRATE)
                try:
                    await asyncio.wait_for(recalibrate_done.wait(), RECALIBRATE_TIMEOUT)
                except (TimeoutError, asyncio.TimeoutError):
                    _LOGGER.warning(
                        "%s: no recalibration result (last status %s)",
                        self._name,
                        result.recalibrate_code,
                    )

            try:
                await client.stop_notify(NOTIFY_CHAR_UUID)
            except BleakError:
                pass
        finally:
            await client.disconnect()
        return result

    async def _send_signature(
        self,
        write: Callable[[bytes], Awaitable[None]],
        image: SignatureImage,
        events: asyncio.Queue[Event],
    ) -> None:
        """Open, stream 100 byte packets (each acknowledged), then close."""

        async def expect(kind: str, seq: int | None = None) -> None:
            while True:
                try:
                    event = await asyncio.wait_for(events.get(), SIGNATURE_STEP_TIMEOUT)
                except (TimeoutError, asyncio.TimeoutError) as err:
                    raise WaterHError(
                        f"display text transfer: no {kind} {seq or ''} from bottle"
                    ) from err
                if event.kind != kind:
                    continue
                if seq is None or event.data.get("seq") == seq:
                    return
                raise WaterHError(
                    f"display text transfer: ack {event.data.get('seq')}, expected {seq}"
                )

        await write(cmd_signature_open(image.width, image.height, image.checksum))
        await expect(EV_SIGNATURE_READY)
        packets = [
            image.data[i : i + SIGNATURE_PACKET_SIZE]
            for i in range(0, len(image.data), SIGNATURE_PACKET_SIZE)
        ]
        for index, packet in enumerate(packets, start=1):
            await write(packet)
            await expect(EV_SIGNATURE_ACK, index & 0xFF)
        await write(CMD_SIGNATURE_END)
