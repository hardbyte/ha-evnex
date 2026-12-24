"""Tests for Evnex sensors."""

import datetime
from unittest.mock import MagicMock

from evnex.schema.v3.charge_points import (
    EvnexChargePointSession,
    EvnexChargePointSessionAttributes,
    EvnexElectricityCostTotal,
)

from custom_components.evnex.sensor import (
    EvnexChargePortConnectorEnergyMeterSensor,
    EvnexChargerSessionCost,
    EvnexChargerSessionEnergy,
    EvnexChargerSessionHistorySensor,
)

START = datetime.datetime(2026, 12, 23, 11, 35, 55, tzinfo=datetime.timezone.utc)
END = datetime.datetime(2026, 12, 23, 22, 53, 10, tzinfo=datetime.timezone.utc)


def _make_session(
    session_id: str,
    *,
    start: datetime.datetime | None,
    end: datetime.datetime | None,
    energy_wh: float | None = None,
    cost: float | None = None,
) -> EvnexChargePointSession:
    return EvnexChargePointSession(
        id=session_id,
        type="sessions",
        attributes=EvnexChargePointSessionAttributes(
            startDate=start,
            endDate=end,
            totalPowerUsage=energy_wh,
            totalCost=(
                EvnexElectricityCostTotal(currency="NZD", amount=cost)
                if cost is not None
                else None
            ),
            sessionStatus="COMPLETED" if end else "ACTIVE",
            connectorId="1",
        ),
    )


def _make_session_sensor(cls, sessions):
    sensor = cls.__new__(cls)
    sensor.charger_id = "cp-1"
    coordinator = MagicMock()
    coordinator.data.charge_point_sessions = {"cp-1": sessions}
    sensor.coordinator = coordinator
    return sensor


def test_session_energy_retains_completed_session_total() -> None:
    session = _make_session("s1", start=START, end=END, energy_wh=64901.0)
    sensor = _make_session_sensor(EvnexChargerSessionEnergy, [session])

    assert sensor.native_value == 64901.0


def test_session_cost_retains_completed_session_total() -> None:
    session = _make_session("s1", start=START, end=END, cost=12.34)
    sensor = _make_session_sensor(EvnexChargerSessionCost, [session])

    assert sensor.native_value == 12.34


def test_session_energy_and_cost_are_zero_without_sessions() -> None:
    energy = _make_session_sensor(EvnexChargerSessionEnergy, [])
    cost = _make_session_sensor(EvnexChargerSessionCost, [])

    assert energy.native_value == 0.0
    assert cost.native_value == 0.0


def test_session_history_reads_live_coordinator_data() -> None:
    older = _make_session("old", start=START, end=END, energy_wh=100.0)
    newer = _make_session("new", start=START, end=END, energy_wh=200.0)
    sensor = _make_session_sensor(EvnexChargerSessionHistorySensor, [older])

    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["sessions"][0]["session_id"] == "old"

    # Coordinator publishes a newer session after startup.
    sensor.coordinator.data.charge_point_sessions = {"cp-1": [newer, older]}

    assert sensor.native_value == 2
    assert sensor.extra_state_attributes["sessions"][0]["session_id"] == "new"
    assert sensor.extra_state_attributes["sessions"][0]["energy_wh"] == 200.0


def _make_energy_meter_sensor(*, raw_register: float | None):
    """Construct a connector energy sensor with mocked coordinator data."""
    sensor = EvnexChargePortConnectorEnergyMeterSensor.__new__(
        EvnexChargePortConnectorEnergyMeterSensor
    )
    sensor.charger_id = "cp-1"
    sensor.connector_id = "1"

    coordinator = MagicMock()
    connector = MagicMock()
    if raw_register is None:
        connector.meter = None
    else:
        connector.meter.raw_register = raw_register
    coordinator.data.connector_brief = {("cp-1", "1"): connector}
    sensor.coordinator = coordinator
    return sensor


def test_connector_energy_meter_converts_wh_to_kwh() -> None:
    sensor = _make_energy_meter_sensor(raw_register=12345.0)

    assert sensor.native_value == 12.345


def test_connector_energy_meter_is_unavailable_without_meter() -> None:
    sensor = _make_energy_meter_sensor(raw_register=None)

    assert sensor.native_value is None
