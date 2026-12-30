"""Data coordinator for WaterH bottles."""

from __future__ import annotations

import dataclasses
import inspect
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .client import SessionResult, WaterHClient, WaterHError
from .const import (
    ADVERTISEMENT_REFRESH_COOLDOWN,
    CLOCK_DRIFT_TOLERANCE,
    CONF_KEEP_LOGS,
    CONF_MODEL,
    CONF_POLL_INTERVAL,
    CONF_PUSH_TODAY_AMOUNT,
    CONF_SYNC_TIME,
    CONF_VOLUME_UNIT,
    DEFAULT_KEEP_LOGS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_PUSH_TODAY_AMOUNT,
    DEFAULT_SYNC_TIME,
    DEFAULT_VOLUME_UNIT,
    DOMAIN,
    EVENT_DRINK,
    LOG_BATCH_RECORDS,
    MAX_STORED_LOG_KEYS,
    STORAGE_VERSION,
    VOLUME_UNIT_AUTO,
    VOLUME_UNIT_FL_OZ,
)
from .protocol import (
    RECALIBRATE_SUCCEEDED,
    BottleModel,
    BottleState,
    LightColor,
    LightMode,
    WaterLog,
    cmd_reminder_light,
    cmd_set_goal,
    cmd_set_today_amount,
    cmd_set_reminder,
    cmd_sync,
    DEFAULT_REMINDER,
    Reminder,
)
from .ledger import (
    SRC_LOG,
    SRC_MIGRATED,
    DrinkLedger,
    entry_time,
)
from .signature import render_signature
from .statistics import async_clear_intake_statistics, async_import_intake_statistics



_LOGGER = logging.getLogger(__name__)

WaterHConfigEntry = ConfigEntry["WaterHCoordinator"]


@dataclass
class WaterHData:
    """Snapshot exposed to entities."""

    state: BottleState | None
    today_ml: int
    drinks_today: int
    total_ml: int
    last_drink_ml: int | None
    last_drink_at: datetime | None
    last_contact: datetime | None
    goal_percent: float | None = None


def _local(ts: datetime) -> datetime:
    return ts.replace(tzinfo=dt_util.get_default_time_zone())


def _state_to_dict(state: BottleState) -> dict[str, Any]:
    data = asdict(state)
    data["model"] = state.model.value
    data["bottle_time"] = state.bottle_time.isoformat() if state.bottle_time else None
    return data


def _state_from_dict(data: dict[str, Any]) -> BottleState:
    data = dict(data)
    data["model"] = BottleModel(data["model"])
    if data.get("bottle_time"):
        data["bottle_time"] = datetime.fromisoformat(data["bottle_time"])
    return BottleState(**data)


class WaterHCoordinator(DataUpdateCoordinator[WaterHData]):
    """Polls the bottle and keeps intake history."""

    config_entry: WaterHConfigEntry

    def __init__(self, hass: HomeAssistant, entry: WaterHConfigEntry) -> None:
        self.address: str = entry.unique_id or entry.data["address"]
        self.model = BottleModel(entry.data.get(CONF_MODEL, BottleModel.VITA))
        interval = entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {self.address}",
            update_interval=timedelta(minutes=interval),
        )
        self.client = WaterHClient(self._ble_device, entry.title)
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{self.address.replace(':', '').lower()}"
        )
        self._stored: dict[str, Any] = {}
        self.ledger = DrinkLedger(self._stored)
        # Earliest drink time whose hour must be (re)written to statistics.
        self._stats_dirty_from: datetime | None = None
        # Times of removed entries: their hours need rewriting even if empty.
        self._stats_removed: list[str] = []
        self._seen: set[str] = set()
        self._last_state: BottleState | None = None
        self._last_contact: datetime | None = None
        self._last_refresh_monotonic = 0.0
        # The previous batch was a full one and the bottle was told to clear it.
        self._cleared_full_batch = False
        self._unsub_adv: CALLBACK_TYPE | None = None

    # ------------------------------------------------------------------ setup

    def _ble_device(self):
        return bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )

    def _opt(self, key: str, default: Any) -> Any:
        return self.config_entry.options.get(key, default)

    async def async_load(self) -> None:
        """Load persisted history and start listening for advertisements."""
        self._stored = await self._store.async_load() or {}
        self._stored.setdefault("seen", [])
        # Written until 0.4.1 and dropped by 0.4.2, which duplicated estimates.
        from_0_4_2 = "bottle_last" not in self._stored
        self._stored.pop("bottle_last", None)
        self.ledger = DrinkLedger(self._stored)
        if "daily" in self._stored:
            self._migrate_daily_totals()
        if not self._stored.get("estimates_checked"):
            if from_0_4_2 and (removed := self.ledger.remove_duplicate_estimates()):
                for ts in removed:
                    self._mark_removed(ts)
                _LOGGER.info(
                    "%s: removed %s estimates that log records had replaced",
                    self.address,
                    len(removed),
                )
            self._stored["estimates_checked"] = True
            await self._store.async_save(self._stored)
        if not self._stored.get("stats_imported") and self.ledger.entries:
            self._stats_dirty_from = entry_time(self.ledger.entries[0])
        self._seen = set(self._stored["seen"])
        if saved := self._stored.get("state"):
            try:
                self._last_state = _state_from_dict(saved)
            except (KeyError, TypeError, ValueError):
                _LOGGER.debug("Ignoring unreadable stored state %s", saved)
        if contact := self._stored.get("last_contact"):
            self._last_contact = dt_util.parse_datetime(contact)
        await self._async_archive_past_years()
        self.data = self._snapshot()
        await self._async_flush_statistics()

        self._unsub_adv = bluetooth.async_register_callback(
            self.hass,
            self._on_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )

    async def async_shutdown(self) -> None:
        if self._unsub_adv:
            self._unsub_adv()
            self._unsub_adv = None
        ir.async_delete_issue(self.hass, DOMAIN, self._log_issue_id)
        await super().async_shutdown()

    @callback
    def _on_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """The bottle wakes up and advertises after it is picked up / used."""
        if time.monotonic() - self._last_refresh_monotonic < ADVERTISEMENT_REFRESH_COOLDOWN:
            return
        self._last_refresh_monotonic = time.monotonic()
        _LOGGER.debug("%s advertised, refreshing", self.address)
        self.hass.async_create_task(self.async_request_refresh())

    # ---------------------------------------------------------------- polling

    def _after_state_commands(self, state: BottleState) -> list[bytes]:
        commands: list[bytes] = []
        if self._opt(CONF_SYNC_TIME, DEFAULT_SYNC_TIME) and state.bottle_time:
            now = dt_util.now().replace(tzinfo=None)
            drift = abs((now - state.bottle_time).total_seconds())
            if drift > CLOCK_DRIFT_TOLERANCE:
                _LOGGER.info("%s clock off by %ss, syncing", self.address, int(drift))
                commands.append(self._sync_command(state))
        return commands

    def _sync_command(self, state: BottleState | None) -> bytes:
        """Clock sync exactly as the app sends it (goal + time + reminder).

        The bottle's own goal and reminder schedule are echoed back so only
        the clock changes.
        """
        goal = (state.goal if state else None) or self.goal or 0
        return cmd_sync(goal, dt_util.now(), self.reminder.to_bytes())

    async def _async_update_data(self) -> WaterHData:
        self._last_refresh_monotonic = time.monotonic()
        try:
            result = await self.client.run_session(
                read_state=True,
                save_logs=self._async_save_logs,
                commands_after_state=self._after_state_commands,
            )
        except WaterHError as err:
            # Drinks may have been saved before the connection dropped.
            self.data = self._snapshot()
            raise UpdateFailed(str(err)) from err

        await self._process(result)

        if result.logs_complete and self._opt(
            CONF_PUSH_TODAY_AMOUNT, DEFAULT_PUSH_TODAY_AMOUNT
        ):
            today = self._snapshot().today_ml
            if result.state and result.state.today_amount != today:
                try:
                    await self.client.run_session(
                        read_state=False, commands=[cmd_set_today_amount(today)]
                    )
                except WaterHError as err:
                    _LOGGER.debug("Could not push today's amount: %s", err)

        return self._snapshot()

    async def _process(self, result: SessionResult) -> None:
        if result.state is not None:
            if result.state.firmware and (
                self._last_state is None
                or self._last_state.firmware != result.state.firmware
            ):
                self._update_firmware(result.state.firmware)
            self._last_state = result.state
            self._stored["state"] = _state_to_dict(result.state)
            # The bottle is the source of truth (the phone app may change it).
            if result.state.goal is not None:
                self._stored["goal"] = result.state.goal
        self._last_contact = dt_util.utcnow()
        self._stored["last_contact"] = self._last_contact.isoformat()

        # Complete logs were already saved during the session; this picks up
        # what arrived of an interrupted transfer.
        self._record_new_logs(result)
        await self._async_persist()

    async def _async_persist(self) -> None:
        self._prune()
        await self._async_archive_past_years()
        await self._store.async_save(self._stored)
        await self._async_flush_statistics()

    def _record_new_logs(self, result: SessionResult) -> int:
        """Add log records not seen before; returns how many there were."""
        new_logs = [log for log in result.logs if log.key not in self._seen]
        for log in sorted(new_logs, key=lambda item: item.timestamp):
            self._record_log(log)
        return len(new_logs)

    async def _async_save_logs(self, result: SessionResult) -> bool:
        """Store a batch of the log; returns whether the bottle may delete it.

        The bottle's log is the only source of drinks. It has to be cleared
        after reading, as the app does: the bottle only hands over its oldest
        records, and newer ones wait behind them.
        """
        new = self._record_new_logs(result)
        if new:
            await self._async_persist()
        keep = self._opt(CONF_KEEP_LOGS, DEFAULT_KEEP_LOGS)
        full = result.log_records >= LOG_BATCH_RECORDS
        self._update_log_issue(
            "log_full"
            if full and keep
            else "log_not_cleared"
            if full and self._cleared_full_batch and not new
            else None
        )
        self._cleared_full_batch = full and not keep
        return not keep

    @property
    def _log_issue_id(self) -> str:
        return f"log_full_{self.config_entry.entry_id}"

    def _update_log_issue(self, translation_key: str | None) -> None:
        if translation_key is None:
            ir.async_delete_issue(self.hass, DOMAIN, self._log_issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._log_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders={"name": self.config_entry.title},
        )

    def _add(self, when: datetime, ml: int, src: str, n: int = 1, **extra: Any) -> None:
        self.ledger.add(when, ml, src, n=n, **extra)
        self._mark_dirty(when.replace(tzinfo=None))

    def _mark_removed(self, ts: str) -> None:
        self._stats_removed.append(ts)
        self._mark_dirty(datetime.fromisoformat(ts))

    def _mark_dirty(self, when: datetime) -> None:
        if self._stats_dirty_from is None or when < self._stats_dirty_from:
            self._stats_dirty_from = when

    def _update_firmware(self, firmware: str) -> None:
        registry = dr.async_get(self.hass)
        if getter := getattr(registry, "async_get_device_by_identifier", None):
            # Newer HA takes the owning entry (identifiers are unique per entry
            # only); some earlier versions took the identifier alone.
            if "config_entry_id" in inspect.signature(getter).parameters:
                device = getter((DOMAIN, self.address), self.config_entry.entry_id)
            else:
                device = getter((DOMAIN, self.address))
        else:
            device = registry.async_get_device(identifiers={(DOMAIN, self.address)})
        if device:
            registry.async_update_device(device.id, sw_version=firmware)

    def _record_log(self, log: WaterLog) -> None:
        self._seen.add(log.key)
        self._stored["seen"].append(log.key)
        if not log.is_drink:
            return
        if replaced := self.ledger.replace_estimate(log.timestamp, log.amount):
            self._mark_removed(replaced)
        self._add(
            log.timestamp, log.amount, SRC_LOG, temp=log.temperature, tds=log.tds
        )
        last = self._stored.get("last_drink")
        if last is None or log.timestamp.isoformat() >= last["ts"]:
            self._stored["last_drink"] = {
                "ts": log.timestamp.isoformat(),
                "amount": log.amount,
            }
        self.hass.bus.async_fire(
            EVENT_DRINK,
            {
                "address": self.address,
                "amount": log.amount,
                "timestamp": _local(log.timestamp).isoformat(),
                "temperature": log.temperature,
                "tds": log.tds,
                "source": "log",
            },
        )

    def _prune(self) -> None:
        seen = self._stored["seen"]
        if len(seen) > MAX_STORED_LOG_KEYS:
            del seen[: len(seen) - MAX_STORED_LOG_KEYS]
            self._seen = set(seen)

    def _snapshot(self) -> WaterHData:
        today = dt_util.now().date().isoformat()
        today_ml = self.ledger.day_total(today)
        last = self._stored.get("last_drink")
        return WaterHData(
            state=self._last_state,
            today_ml=today_ml,
            drinks_today=self.ledger.day_count(today),
            total_ml=self.ledger.total,
            last_drink_ml=last["amount"] if last else None,
            last_drink_at=_local(datetime.fromisoformat(last["ts"])) if last else None,
            last_contact=self._last_contact,
            goal_percent=(
                round(today_ml / goal * 100, 2)
                if (goal := self._stored.get("goal"))
                else None
            ),
        )

    # ---------------------------------------------------------------- history

    def _migrate_daily_totals(self) -> None:
        """Version 0.3 kept per-day totals; turn them into ledger entries."""
        daily = self._stored.pop("daily", {})
        counts = self._stored.pop("daily_count", {})
        bottle_daily = self._stored.pop("bottle_daily", {})
        archived = self._stored.pop("archived_total", 0)
        old_total = self._stored.pop("total", 0)
        today = dt_util.now().date().isoformat()
        contact = self._last_contact_local()
        for day in sorted(set(daily) | set(bottle_daily)):
            amount = max(daily.get(day, 0), bottle_daily.get(day, 0))
            if amount <= 0:
                continue
            if day == today and contact and contact.date().isoformat() == day:
                when = contact
            else:
                when = datetime.fromisoformat(f"{day}T12:00:00")
            self.ledger.add(when, amount, SRC_MIGRATED, n=counts.get(day, 0))
        self._stored["base_total"] = archived
        # Keep the lifetime total where it was.
        if old_total > self.ledger.total:
            self._stored["base_total"] += old_total - self.ledger.total
        _LOGGER.info(
            "%s: moved %s days of totals into the drink log",
            self.address,
            len(self.ledger.entries),
        )

    def _last_contact_local(self) -> datetime | None:
        contact = self._stored.get("last_contact")
        if not contact or not (parsed := dt_util.parse_datetime(contact)):
            return None
        return dt_util.as_local(parsed).replace(tzinfo=None)

    def _year_store(self, year: int) -> Store[dict[str, Any]]:
        return Store(
            self.hass,
            STORAGE_VERSION,
            f"{DOMAIN}.{self.address.replace(':', '').lower()}.{year}",
        )

    async def _async_load_year(self, year: int) -> list[dict[str, Any]]:
        data = await self._year_store(year).async_load()
        return list(data.get("drinks", [])) if data else []

    async def _async_archive_past_years(self) -> None:
        """Move finished years to their own file, which is never rewritten.

        A record for an archived year (a late offline log) is merged into
        that year's file.
        """
        old = self.ledger.pop_years_before(dt_util.now().year)
        for year, entries in old.items():
            merged = sorted(
                await self._async_load_year(year) + entries, key=lambda e: e["ts"]
            )
            await self._year_store(year).async_save({"drinks": merged})
            self.ledger.year_totals[str(year)] = sum(e["ml"] for e in merged)
            _LOGGER.debug("%s: archived %s drinks of %s", self.address, len(entries), year)
        if old:
            await self._store.async_save(self._stored)

    async def async_drinks(
        self, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """Ledger entries with start <= time < end (local, any years)."""
        start_l = dt_util.as_local(start).replace(tzinfo=None)
        end_l = dt_util.as_local(end).replace(tzinfo=None)
        entries: list[dict[str, Any]] = []
        current = dt_util.now().year
        for year in range(start_l.year, min(end_l.year, current - 1) + 1):
            if str(year) in self.ledger.year_totals:
                entries += await self._async_load_year(year)
        entries += self.ledger.entries
        return [e for e in entries if start_l <= entry_time(e) < end_l]

    async def _async_flush_statistics(self) -> None:
        """Write the hours touched since the last flush to statistics."""
        since = self._stats_dirty_from
        if since is None:
            return
        self._stats_dirty_from = None
        hour_year = since.year
        entries: list[dict[str, Any]] = []
        for year in sorted(int(y) for y in self.ledger.year_totals):
            if year >= hour_year:
                entries += await self._async_load_year(year)
        entries += self.ledger.entries
        removed = self._stats_removed
        self._stats_removed = []
        entries += [{"ts": ts, "ml": 0} for ts in removed]
        earlier_years = sum(
            total for y, total in self.ledger.year_totals.items() if int(y) < hour_year
        )
        imported = async_import_intake_statistics(
            self.hass,
            self.address,
            self.config_entry.title,
            entries,
            since,
            base=self.ledger.base_total + earlier_years,
        )
        if not imported:
            self._stats_removed = removed
            self._mark_dirty(since)
        elif not self._stored.get("stats_imported"):
            self._stored["stats_imported"] = True
            await self._store.async_save(self._stored)

    async def async_clear_history(self) -> None:
        """Forget every drink and the imported statistics for this bottle.

        The keys of records already read are kept, so any still on the bottle
        aren't added again.
        """
        for year in list(self.ledger.year_totals):
            await self._year_store(int(year)).async_remove()
        self.ledger.clear()
        self._stored.pop("last_drink", None)
        self._stored["stats_imported"] = False
        self._stats_dirty_from = None
        self._stats_removed = []
        async_clear_intake_statistics(self.hass, self.address)
        await self._store.async_save(self._stored)
        self.async_set_updated_data(self._snapshot())
        _LOGGER.info("%s: drink history cleared", self.address)

    @callback
    def async_midnight_rollover(self) -> None:
        """Recompute 'today' without contacting the bottle."""
        self.async_set_updated_data(self._snapshot())

    # --------------------------------------------------------------- commands

    @property
    def goal(self) -> int | None:
        return self._stored.get("goal")

    @property
    def uses_fl_oz(self) -> bool:
        """Whether volumes are shown in US fl oz instead of mL."""
        unit = self._opt(CONF_VOLUME_UNIT, DEFAULT_VOLUME_UNIT)
        if unit == VOLUME_UNIT_AUTO:
            return self.hass.config.units is US_CUSTOMARY_SYSTEM
        return unit == VOLUME_UNIT_FL_OZ


    @property
    def light_mode(self) -> LightMode:
        return LightMode(self._stored.get("light_mode", LightMode.DEFAULT_BLUE))

    @property
    def light_color(self) -> LightColor:
        return LightColor(self._stored.get("light_color", LightColor.BLUE))

    async def _send(self, commands: list[bytes]) -> None:
        try:
            result = await self.client.run_session(read_state=True, commands=commands)
        except WaterHError as err:
            raise HomeAssistantError(f"Could not reach the bottle: {err}") from err
        await self._process(result)
        self.async_set_updated_data(self._snapshot())

    async def async_set_goal(self, goal_ml: int) -> None:
        await self._send([cmd_set_goal(goal_ml)])
        self._stored["goal"] = goal_ml
        await self._store.async_save(self._stored)
        self.async_update_listeners()

    async def async_set_light(
        self, mode: LightMode | None = None, color: LightColor | None = None
    ) -> None:
        mode = mode or self.light_mode
        color = color or self.light_color
        await self._send([cmd_reminder_light(mode, color)])
        self._stored["light_mode"] = mode.value
        self._stored["light_color"] = color.value
        await self._store.async_save(self._stored)
        self.async_update_listeners()

    @property
    def reminder(self) -> Reminder:
        """Reminder schedule as last reported by (or written to) the bottle."""
        if self._last_state and self._last_state.reminder:
            return Reminder.from_bytes(bytes.fromhex(self._last_state.reminder))
        return DEFAULT_REMINDER

    async def async_set_reminder(self, **changes: Any) -> None:
        """Change part of the reminder schedule, keeping the rest."""
        new = dataclasses.replace(self.reminder, **changes)
        await self._send([cmd_set_reminder(new)])
        # _send reads the state before writing, so record what we wrote.
        if self._last_state is not None:
            self._last_state.reminder = new.to_bytes().hex()
            self._stored["state"] = _state_to_dict(self._last_state)
            await self._store.async_save(self._stored)
        self.async_update_listeners()

    @property
    def display_text(self) -> str | None:
        return self._stored.get("display_text")

    async def async_sync_time(self) -> None:
        await self._send([self._sync_command(self._last_state)])

    async def async_recalibrate(self) -> None:
        """Run the bottle's recalibration (keep it upright on a flat surface)."""
        try:
            result = await self.client.run_session(read_state=True, recalibrate=True)
        except WaterHError as err:
            raise HomeAssistantError(f"Could not reach the bottle: {err}") from err
        await self._process(result)
        self.async_set_updated_data(self._snapshot())
        if result.recalibrate_code != RECALIBRATE_SUCCEEDED:
            raise HomeAssistantError(
                "Recalibration did not complete "
                f"(bottle status: {result.recalibrate_code})"
            )

    @property
    def display_show(self) -> bool:
        """Whether the name is shown on the display (the app's switch)."""
        return self._stored.get("display_show", bool(self.display_text))

    async def _push_display(self, text: str, show: bool) -> None:
        """Upload the name image, or clear it, like the app's switch does."""
        firmware = self._last_state.firmware if self._last_state else None
        try:
            if show and text:
                image = await self.hass.async_add_executor_job(
                    render_signature, text, firmware
                )
                result = await self.client.run_session(read_state=True, signature=image)
            else:
                result = await self.client.run_session(
                    read_state=True, clear_signature=True
                )
        except WaterHError as err:
            raise HomeAssistantError(f"Could not update the display: {err}") from err
        await self._process(result)

    async def async_set_display_text(self, text: str) -> None:
        """Set the bottle name; sent to the display if showing is on."""
        text = text.strip()
        show = bool(text) and self._stored.get("display_show", True)
        await self._push_display(text, show)
        self._stored["display_text"] = text
        self._stored["display_show"] = show
        await self._store.async_save(self._stored)
        self.async_set_updated_data(self._snapshot())

    async def async_set_display_show(self, show: bool) -> None:
        """Show or hide the bottle name on the display."""
        text = self.display_text or ""
        if show and not text:
            raise HomeAssistantError("Set the display text first")
        await self._push_display(text, show)
        self._stored["display_show"] = show
        await self._store.async_save(self._stored)
        self.async_set_updated_data(self._snapshot())

    async def async_refresh_now(self) -> None:
        """Refresh button: like a poll, but report a failure to the user."""
        await self.async_refresh()
        if not self.last_update_success:
            raise HomeAssistantError(
                f"Could not reach the bottle: {self.last_exception}"
            )

    async def async_send_raw(self, commands: list[bytes]) -> None:
        await self._send(commands)
