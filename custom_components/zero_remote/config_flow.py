"""Config flow for Zero Remote: find the Flipper, pair with its PIN, pick entities."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any

from bleak.exc import BleakError
import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_ENTITIES,
    CONF_TOKEN,
    DOMAIN,
    MAX_ENTITIES,
    SERVICE_UUID,
    SUPPORTED_DOMAINS,
)
from .device import async_pair
from .protocol import AlreadyPairedError, InvalidPinError, ZeroRemoteError, new_token

_LOGGER = logging.getLogger(__name__)

CONF_PIN = "pin"
PIN_RE = re.compile(r"^\d{6}$")


def _entities_schema(default: list[str]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_ENTITIES, default=default): EntitySelector(
                EntitySelectorConfig(domain=SUPPORTED_DOMAINS, multiple=True)
            )
        }
    )


def _validate_entities(entities: list[str]) -> dict[str, str]:
    if len(entities) > MAX_ENTITIES:
        return {CONF_ENTITIES: "too_many"}
    return {}


PIN_SCHEMA = vol.Schema(
    {vol.Required(CONF_PIN): TextSelector(TextSelectorConfig(autocomplete="one-time-code"))}
)


class ZeroRemoteConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._address: str | None = None
        self._name: str = "Flipper"
        self._token: bytes | None = None
        self._discovered: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ZeroRemoteOptionsFlow()

    # ----- finding the Flipper -----

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address
        self._name = discovery_info.name or "Flipper"
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_pair()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._address = address
            self._name = self._discovered.get(address, "Flipper")
            return await self.async_step_pair()

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if SERVICE_UUID in info.service_uuids and info.address not in configured:
                self._discovered[info.address] = f"{info.name or 'Flipper'} ({info.address})"
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(self._discovered)}),
        )

    # ----- pairing -----

    async def _async_try_pair(self, pin: str) -> dict[str, str]:
        pin = pin.strip()
        if not PIN_RE.match(pin):
            return {CONF_PIN: "invalid_pin"}
        token = new_token()
        try:
            await async_pair(self.hass, self._address, pin, token)
        except InvalidPinError:
            return {CONF_PIN: "invalid_pin"}
        except AlreadyPairedError:
            return {"base": "already_paired"}
        except (BleakError, TimeoutError, ZeroRemoteError) as err:
            _LOGGER.debug("Pairing with %s failed: %s", self._address, err)
            return {"base": "cannot_connect"}
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error pairing with %s", self._address)
            return {"base": "unknown"}
        self._token = token
        return {}

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_try_pair(user_input[CONF_PIN])
            if not errors:
                return await self.async_step_entities()
        return self.async_show_form(
            step_id="pair",
            data_schema=PIN_SCHEMA,
            errors=errors,
            description_placeholders={"name": self._name, "address": self._address or ""},
        )

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            entities = user_input.get(CONF_ENTITIES, [])
            errors = _validate_entities(entities)
            if not errors:
                return self.async_create_entry(
                    title=f"Zero Remote {self._address}",
                    data={CONF_ADDRESS: self._address, CONF_TOKEN: self._token.hex()},
                    options={CONF_ENTITIES: entities},
                )
        return self.async_show_form(
            step_id="entities", data_schema=_entities_schema([]), errors=errors
        )

    # ----- pairing again -----

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._address = entry_data[CONF_ADDRESS]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_try_pair(user_input[CONF_PIN])
            if not errors:
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(),
                    data_updates={CONF_TOKEN: self._token.hex()},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=PIN_SCHEMA,
            errors=errors,
            description_placeholders={"address": self._address or ""},
        )


class ZeroRemoteOptionsFlow(OptionsFlow):
    """Pick the entities the Flipper shows, in order."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            entities = user_input.get(CONF_ENTITIES, [])
            errors = _validate_entities(entities)
            if not errors:
                return self.async_create_entry(data={CONF_ENTITIES: entities})
        current = self.config_entry.options.get(CONF_ENTITIES, [])
        return self.async_show_form(
            step_id="init", data_schema=_entities_schema(current), errors=errors
        )
