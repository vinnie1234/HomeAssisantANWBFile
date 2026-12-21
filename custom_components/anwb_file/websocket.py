"""Websocket feed for the ANWB File card.

The card needs every incident (with its path) regardless of which ones are
exposed as map entities, so it subscribes here instead of reading entity states.
"""

from __future__ import annotations

from uuid import uuid4

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import CONF_ROUTE_NAME, CONF_ROUTE_PERSON, CONF_ROUTES, DOMAIN, SIGNAL_READY
from .runtime import ANWBFileRuntime

_ROUTE_END_SCHEMA = vol.Any(
    vol.Schema({vol.Required("entity_id"): vol.All(str, vol.Length(min=1))}),
    vol.Schema({vol.Required("latitude"): vol.Coerce(float), vol.Required("longitude"): vol.Coerce(float)}),
)

ROUTE_INPUT_SCHEMA = vol.Schema(
    {
        vol.Optional("id"): str,
        vol.Required(CONF_ROUTE_NAME): vol.All(str, vol.Length(min=1)),
        vol.Optional(CONF_ROUTE_PERSON): vol.Any(None, str),
        vol.Required("origin"): _ROUTE_END_SCHEMA,
        vol.Required("destination"): _ROUTE_END_SCHEMA,
    }
)


def _loaded_runtime(hass: HomeAssistant) -> ANWBFileRuntime | None:
    # SETUP_IN_PROGRESS: SIGNAL_READY is sent before Home Assistant marks the entry LOADED
    active = (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state in active:
            return getattr(entry, "runtime_data", None)
    return None


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_subscribe)
    websocket_api.async_register_command(hass, ws_list_routes)
    websocket_api.async_register_command(hass, ws_save_route)
    websocket_api.async_register_command(hass, ws_delete_route)


def _loaded_entry(hass: HomeAssistant):
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry
    return None


def _update_routes(hass: HomeAssistant, entry, routes: list[dict]) -> None:
    hass.config_entries.async_update_entry(
        entry, options={**entry.data, **entry.options, CONF_ROUTES: routes}
    )


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/list_routes"})
@callback
def ws_list_routes(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    entry = _loaded_entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_loaded", "ANWB File is not loaded")
        return
    routes = {**entry.data, **entry.options}.get(CONF_ROUTES, [])
    connection.send_result(msg["id"], routes)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/save_route", vol.Required("route"): ROUTE_INPUT_SCHEMA})
@callback
def ws_save_route(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Add a route, or update the one with the given id."""
    entry = _loaded_entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_loaded", "ANWB File is not loaded")
        return
    routes = list({**entry.data, **entry.options}.get(CONF_ROUTES, []))
    data = msg["route"]
    route_id = data.get("id") or uuid4().hex[:8]
    route: dict = {
        "id": route_id,
        CONF_ROUTE_NAME: data[CONF_ROUTE_NAME].strip(),
        "origin": data["origin"],
        "destination": data["destination"],
    }
    if data.get(CONF_ROUTE_PERSON):
        route[CONF_ROUTE_PERSON] = data[CONF_ROUTE_PERSON]

    exists = any(r["id"] == route_id for r in routes)
    updated = [route if r["id"] == route_id else r for r in routes] if exists else [*routes, route]
    _update_routes(hass, entry, updated)
    connection.send_result(msg["id"], {"id": route_id})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/delete_route", vol.Required("route_id"): str})
@callback
def ws_delete_route(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    entry = _loaded_entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_loaded", "ANWB File is not loaded")
        return
    routes = {**entry.data, **entry.options}.get(CONF_ROUTES, [])
    _update_routes(hass, entry, [r for r in routes if r["id"] != msg["route_id"]])
    connection.send_result(msg["id"])


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/subscribe"})
@callback
def ws_subscribe(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    unsubscribe_runtime = None

    @callback
    def _attach() -> None:
        # Also runs when the integration is reloaded (options changed): the old
        # runtime is gone, so move this subscription to the new one.
        nonlocal unsubscribe_runtime
        if unsubscribe_runtime:
            unsubscribe_runtime()
            unsubscribe_runtime = None
        runtime = _loaded_runtime(hass)
        if runtime is None:
            return

        @callback
        def _send() -> None:
            connection.send_message(websocket_api.event_message(msg["id"], runtime.payload()))

        unsubscribe_runtime = runtime.async_add_listener(_send)
        _send()

    unsubscribe_signal = async_dispatcher_connect(hass, SIGNAL_READY, _attach)

    @callback
    def _unsubscribe() -> None:
        unsubscribe_signal()
        if unsubscribe_runtime:
            unsubscribe_runtime()

    connection.subscriptions[msg["id"]] = _unsubscribe
    connection.send_result(msg["id"])
    _attach()
