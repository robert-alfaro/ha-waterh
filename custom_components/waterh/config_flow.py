"""Config flow for WaterH bottles."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .client import WaterHClient, WaterHError
from .const import (
    CONF_CLEAR_LOGS,
    CONF_FETCH_LOGS,
    CONF_LOCAL_NAME,
    CONF_MODEL,
    CONF_POLL_INTERVAL,
    CONF_PUSH_TODAY_AMOUNT,
    CONF_SYNC_TIME,
    CONF_VOLUME_UNIT,
    DEFAULT_VOLUME_UNIT,
    VOLUME_UNITS,
    DEFAULT_CLEAR_LOGS,
    DEFAULT_FETCH_LOGS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_PUSH_TODAY_AMOUNT,
    DEFAULT_SYNC_TIME,
    DOMAIN,
)
from .protocol import DEVICE_NAME_PREFIX

_LOGGER = logging.getLogger(__name__)


def _is_waterh(info: BluetoothServiceInfoBleak) -> bool:
    return bool(info.name) and info.name.lower().startswith(DEVICE_NAME_PREFIX.lower())


class WaterHConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for WaterH."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}

    async def _probe(self, info: BluetoothServiceInfoBleak) -> str:
        """Connect once to confirm the protocol and learn the model."""
        address = info.address

        def ble_device():
            return (
                bluetooth.async_ble_device_from_address(
                    self.hass, address, connectable=True
                )
                or info.device
            )

        client = WaterHClient(ble_device, info.name or address)
        result = await client.run_session(read_state=True)
        if result.state is None:
            raise WaterHError("bottle did not send its data")
        return result.state.model.value

    async def _create(
        self, info: BluetoothServiceInfoBleak, errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        try:
            model = await self._probe(info)
        except WaterHError as err:
            _LOGGER.warning("Could not talk to %s: %s", info.address, err)
            errors["base"] = "cannot_connect"
            return None
        except Exception:
            _LOGGER.exception("Unexpected error probing %s", info.address)
            errors["base"] = "unknown"
            return None
        return self.async_create_entry(
            title=info.name or f"WaterH {info.address[-5:]}",
            data={
                CONF_ADDRESS: info.address,
                CONF_MODEL: model,
                CONF_LOCAL_NAME: info.name,
            },
        )

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if not _is_waterh(discovery_info):
            return self.async_abort(reason="not_supported")
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info.name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovery is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            if result := await self._create(self._discovery, errors):
                return result
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": self._discovery.name},
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if result := await self._create(self._discovered[address], errors):
                return result

        current = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            if info.address not in current and _is_waterh(info):
                self._discovered[info.address] = info
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            addr: f"{info.name} ({addr})"
                            for addr, info in self._discovered.items()
                        }
                    )
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return WaterHOptionsFlow()


class WaterHOptionsFlow(OptionsFlow):
    """WaterH options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POLL_INTERVAL,
                        default=opts.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
                    vol.Required(
                        CONF_FETCH_LOGS,
                        default=opts.get(CONF_FETCH_LOGS, DEFAULT_FETCH_LOGS),
                    ): bool,
                    vol.Required(
                        CONF_CLEAR_LOGS,
                        default=opts.get(CONF_CLEAR_LOGS, DEFAULT_CLEAR_LOGS),
                    ): bool,
                    vol.Required(
                        CONF_SYNC_TIME,
                        default=opts.get(CONF_SYNC_TIME, DEFAULT_SYNC_TIME),
                    ): bool,
                    vol.Required(
                        CONF_VOLUME_UNIT,
                        default=opts.get(CONF_VOLUME_UNIT, DEFAULT_VOLUME_UNIT),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=VOLUME_UNITS,
                            translation_key=CONF_VOLUME_UNIT,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_PUSH_TODAY_AMOUNT,
                        default=opts.get(
                            CONF_PUSH_TODAY_AMOUNT, DEFAULT_PUSH_TODAY_AMOUNT
                        ),
                    ): bool,
                }
            ),
        )
