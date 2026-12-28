"""Tests that entities follow the coordinator instead of their first snapshot."""

import datetime

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.evnex.const import DOMAIN

from .conftest import (
    CHARGER_ID,
    make_coordinator_data,
    make_session,
    publish_poll,
    setup_integration,
)

START = datetime.datetime(2026, 1, 1, 8, tzinfo=datetime.timezone.utc)
END = START + datetime.timedelta(hours=2)


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{CHARGER_ID}_{key}"
    )
    assert entity_id is not None
    return entity_id


async def test_network_status_follows_coordinator(hass: HomeAssistant) -> None:
    entry = await setup_integration(hass, make_coordinator_data(sessions=[]))
    entity_id = _entity_id(hass, "sensor", "charger_network_status")
    assert hass.states.get(entity_id).state == "online"

    await publish_poll(
        hass, entry, make_coordinator_data(sessions=[], network_status="OFFLINE")
    )
    assert hass.states.get(entity_id).state == "offline"


async def test_availability_switch_follows_coordinator(hass: HomeAssistant) -> None:
    entry = await setup_integration(hass, make_coordinator_data(sessions=[]))
    entity_id = _entity_id(hass, "switch", "1_connector_1_availability")
    assert hass.states.get(entity_id).state == "on"

    await publish_poll(
        hass, entry, make_coordinator_data(sessions=[], ocpp_status="UNAVAILABLE")
    )
    assert hass.states.get(entity_id).state == "off"


async def test_maximum_current_availability_follows_coordinator(
    hass: HomeAssistant,
) -> None:
    entry = await setup_integration(
        hass, make_coordinator_data(sessions=[], network_status="OFFLINE")
    )
    entity_id = _entity_id(hass, "number", "1_connector_1_maximum_current")
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    await publish_poll(hass, entry, make_coordinator_data(sessions=[]))
    assert hass.states.get(entity_id).state == "32.0"


async def test_session_history_follows_coordinator(hass: HomeAssistant) -> None:
    older = make_session("old", start=START, end=END)
    newer = make_session("new", start=END)
    entry = await setup_integration(hass, make_coordinator_data(sessions=[older]))
    entity_id = _entity_id(hass, "sensor", "charger_session_history")

    await publish_poll(hass, entry, make_coordinator_data(sessions=[newer, older]))
    state = hass.states.get(entity_id)
    assert state.state == "2"
    assert [s["session_id"] for s in state.attributes["sessions"]] == ["new", "old"]


async def test_entities_cope_with_charger_missing_from_a_poll(
    hass: HomeAssistant,
) -> None:
    entry = await setup_integration(
        hass,
        make_coordinator_data(
            sessions=[make_session("s1", start=START, end=END, energy_wh=1.0)]
        ),
    )
    data = make_coordinator_data(sessions=[])
    data.charge_point_brief = {}
    data.charge_point_sessions = {}
    data.connector_brief = {}
    await publish_poll(hass, entry, data)

    for key in ("charger_network_status", "session_energy", "session_cost"):
        assert hass.states.get(_entity_id(hass, "sensor", key)).state == STATE_UNKNOWN
    for platform, key in (
        ("switch", "1_connector_1_availability"),
        ("number", "1_connector_1_maximum_current"),
    ):
        state = hass.states.get(_entity_id(hass, platform, key))
        assert state.state == STATE_UNAVAILABLE
