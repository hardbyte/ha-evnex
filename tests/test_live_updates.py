"""Tests for live grid power and entities refreshing with the coordinator."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from evnex.errors import ReauthenticationRequiredError
from evnex.schema.charge_points import EvnexChargePointEnergyMeterReading
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pydantic import ValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.evnex import coordinator as coordinator_module
from custom_components.evnex.const import DOMAIN

from .conftest import USER_ID, make_token_set

CP = "cp-1"


def _connector(supply, age, status):
    return SimpleNamespace(
        connectorId="1",
        ocppStatus=status,
        maxAmperage=32.0,
        meter=SimpleNamespace(
            supplyActivePower=supply,
            updatedDate=datetime.now(timezone.utc) - age,
            power=0.0,
            raw_register=1000.0,
            frequency=50.0,
            temperature=None,
            voltageL1N=230.0,
            voltageL2N=None,
            voltageL3N=None,
            currentL1=0.0,
            currentL2=None,
            currentL3=None,
        ),
    )


def _set_charger(
    client, *, supply=800.0, age=timedelta(days=1), status="AVAILABLE", network="ONLINE"
):
    brief = SimpleNamespace(
        id=CP,
        name="Home",
        serial="s",
        networkStatus=network,
        details=SimpleNamespace(model="E2-T2S-3G", firmware="1"),
    )
    detail = SimpleNamespace(
        networkStatus=network, connectors=[_connector(supply, age, status)]
    )
    client.get_org_charge_points = AsyncMock(return_value=[brief])
    client.get_charge_point_detail_v3 = AsyncMock(
        return_value=SimpleNamespace(data=SimpleNamespace(attributes=detail))
    )


@pytest.fixture
def client():
    client = MagicMock()
    org = SimpleNamespace(id="org-1", name="Org", slug="org", tier=1)
    client.get_user_detail = AsyncMock(
        return_value=SimpleNamespace(organisations=[org])
    )
    insight = SimpleNamespace(
        powerUsage=0.0, sessions=0, startDate=datetime.now(timezone.utc)
    )
    client.get_org_insight = AsyncMock(return_value=[insight])
    client.get_charge_point_sessions = AsyncMock(return_value=[])
    client.get_charge_point_override = AsyncMock(
        return_value=SimpleNamespace(chargeNow=False)
    )
    client.get_charge_point_energy_meter_reading = AsyncMock(
        return_value=SimpleNamespace(data=SimpleNamespace(supplyActivePower=1234.0))
    )
    _set_charger(client)
    return client


@pytest.fixture
async def entry(hass: HomeAssistant, client):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USER_ID,
        version=1,
        minor_version=4,
        data={"username": "u", "tokens": make_token_set().to_dict()},
    )
    entry.add_to_hass(hass)

    # Plain attribute containers stand in for the library's pydantic models.
    def make_data():
        return SimpleNamespace(
            user=None,
            org_briefs={},
            org_insights={},
            charge_points_by_org={},
            charge_point_brief={},
            charge_point_details={},
            charge_point_override={},
            charge_point_sessions={},
            energy_meter_reading={},
            connector_brief={},
            charge_point_to_org_map={},
        )

    with (
        patch("custom_components.evnex.Evnex", return_value=client),
        patch.object(coordinator_module, "EvnexCoordinatorData", make_data),
        patch(
            "custom_components.evnex.entity.parse_model",
            return_value=SimpleNamespace(name="E2", colour="Black"),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry


def _state(hass, platform, key):
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, key)
    assert entity_id is not None
    return hass.states.get(entity_id).state


async def _refresh(hass, entry):
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_live_grid_power_replaces_stale_reading(hass, entry) -> None:
    assert float(_state(hass, "sensor", f"{CP}_1_connector_supply_power")) == 1.234


@pytest.mark.parametrize(
    ("age", "expected"),
    [(timedelta(minutes=1), "0.8"), (timedelta(hours=1), "unknown")],
)
async def test_failed_live_reading(hass, entry, client, age, expected) -> None:
    """A failed reading falls back to recent data and never fails the update."""
    client.get_charge_point_energy_meter_reading.side_effect = TimeoutError
    _set_charger(client, age=age)
    await _refresh(hass, entry)
    assert entry.runtime_data.coordinator.last_update_success
    assert _state(hass, "sensor", f"{CP}_1_connector_supply_power") == expected


async def test_unexpected_live_reading_is_not_quoted_in_logs(
    hass, entry, client, caplog
) -> None:
    with pytest.raises(ValidationError) as validation:
        EvnexChargePointEnergyMeterReading.model_validate({"timestamp": "secret"})
    client.get_charge_point_energy_meter_reading.side_effect = validation.value
    await _refresh(hass, entry)
    assert entry.runtime_data.coordinator.last_update_success
    assert "supplyActivePower: Field required" in caplog.text
    assert "secret" not in caplog.text


async def test_auth_failure_during_live_reading_starts_reauth(
    hass, entry, client
) -> None:
    client.get_charge_point_energy_meter_reading.side_effect = (
        ReauthenticationRequiredError("expired")
    )
    await _refresh(hass, entry)
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_no_live_request_without_power_sensor(hass, entry, client) -> None:
    client.get_charge_point_energy_meter_reading.reset_mock()
    _set_charger(client, supply=None)
    await _refresh(hass, entry)
    client.get_charge_point_energy_meter_reading.assert_not_called()


async def test_cached_entities_follow_updates(hass, entry, client) -> None:
    assert _state(hass, "sensor", f"{CP}_charger_network_status") == "online"
    assert _state(hass, "switch", f"{CP}_1_connector_1_availability") == "on"

    session = SimpleNamespace(
        id="s1",
        attributes=SimpleNamespace(
            startDate=datetime.now(timezone.utc),
            endDate=None,
            sessionStatus="ACTIVE",
            connectorId="1",
            totalPowerUsage=1.0,
            totalCost=None,
        ),
    )
    client.get_charge_point_sessions.return_value = [session]
    _set_charger(client, status="CHARGING")
    await _refresh(hass, entry)
    assert _state(hass, "switch", f"{CP}_1_connector_1_availability") == "off"
    assert _state(hass, "sensor", f"{CP}_charger_session_history") == "1"

    _set_charger(client, network="OFFLINE")
    await _refresh(hass, entry)
    assert _state(hass, "sensor", f"{CP}_charger_network_status") == "offline"
