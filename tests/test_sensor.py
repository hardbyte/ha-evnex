"""Tests for Evnex sensors."""

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.evnex.sensor import (
    EvnexChargePortConnectorEnergyMeterSensor,
    EvnexChargerSessionCost,
    EvnexChargerSessionEnergy,
    EvnexChargerSessionHistorySensor,
    _session_cost,
)

from .conftest import make_session

START = datetime.datetime(2026, 12, 23, 11, 35, 55, tzinfo=datetime.timezone.utc)
END = datetime.datetime(2026, 12, 23, 22, 53, 10, tzinfo=datetime.timezone.utc)


def _make_session_sensor(cls, sessions):
    sensor = cls.__new__(cls)
    sensor.charger_id = "cp-1"
    coordinator = MagicMock()
    coordinator.data.charge_point_sessions = {"cp-1": sessions}
    sensor.coordinator = coordinator
    return sensor


def test_session_energy_retains_completed_session_total() -> None:
    session = make_session("s1", start=START, end=END, energy_wh=64901.0)
    sensor = _make_session_sensor(EvnexChargerSessionEnergy, [session])

    assert sensor.native_value == 64901.0


def test_session_cost_retains_completed_session_total() -> None:
    session = make_session("s1", start=START, end=END, cost=12.34)
    sensor = _make_session_sensor(EvnexChargerSessionCost, [session])

    assert sensor.native_value == 12.34


def test_session_energy_and_cost_are_zero_without_sessions() -> None:
    energy = _make_session_sensor(EvnexChargerSessionEnergy, [])
    cost = _make_session_sensor(EvnexChargerSessionCost, [])

    assert energy.native_value == 0.0
    assert cost.native_value == 0.0


@pytest.mark.parametrize("cls", [EvnexChargerSessionEnergy, EvnexChargerSessionCost])
def test_session_totals_without_reading(cls) -> None:
    """A session is only known to be at zero while it is still running."""
    active = make_session("s1", start=START, end=None)
    completed = make_session("s1", start=START, end=END)

    assert _make_session_sensor(cls, [active]).native_value == 0.0
    assert _make_session_sensor(cls, [completed]).native_value is None


@pytest.mark.parametrize("cls", [EvnexChargerSessionEnergy, EvnexChargerSessionCost])
def test_session_totals_unknown_without_start_date(cls) -> None:
    session = make_session("s1", start=None, end=None, energy_wh=500.0, cost=1.0)
    sensor = _make_session_sensor(cls, [session])

    assert sensor.last_reset is None
    assert sensor.native_value is None


@pytest.mark.parametrize("cls", [EvnexChargerSessionEnergy, EvnexChargerSessionCost])
def test_session_totals_unknown_when_charger_is_missing(cls) -> None:
    sensor = _make_session_sensor(cls, [])
    sensor.coordinator.data.charge_point_sessions = {}

    assert sensor.last_reset is None
    assert sensor.native_value is None


@pytest.mark.parametrize("cls", [EvnexChargerSessionEnergy, EvnexChargerSessionCost])
def test_session_totals_last_reset_is_latest_session_start(cls) -> None:
    older = make_session("old", start=START, end=END, energy_wh=1.0, cost=1.0)
    # A start time without an offset is UTC.
    newer = make_session("new", start=END.replace(tzinfo=None), energy_wh=2.0, cost=2.0)

    assert _make_session_sensor(cls, []).last_reset is None
    assert _make_session_sensor(cls, [older]).last_reset == START
    assert _make_session_sensor(cls, [newer, older]).last_reset == END


def test_session_history_reads_live_coordinator_data() -> None:
    older = make_session("old", start=START, end=END, energy_wh=100.0)
    newer = make_session("new", start=START, end=END, energy_wh=200.0)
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


def _legacy_total_cost(amount: float = 0.0355):
    return SimpleNamespace(amount=amount, currency="AUD")


def test_session_cost_prefers_cost_over_all_tariffs() -> None:
    # A 98.7 % solar session: the legacy totalCost prices only the grid energy,
    # cost.total is what the Evnex app shows (solar at the export rate)
    attrs = SimpleNamespace(
        totalCost=_legacy_total_cost(),
        cost=SimpleNamespace(
            total=0.9415, distributionByTariff={"Flat": 4.4, "Solar": 95.6}
        ),
        chargingConfiguration=SimpleNamespace(currency="AUD"),
    )

    assert _session_cost(attrs) == (0.9415, "AUD")


def test_session_cost_falls_back_to_total_cost_for_older_sessions() -> None:
    attrs = SimpleNamespace(
        totalCost=_legacy_total_cost(0.168), cost=None, chargingConfiguration=None
    )

    assert _session_cost(attrs) == (0.168, "AUD")


def test_session_cost_with_evnex_release_without_cost_field() -> None:
    # evnex <= 0.7.1 does not parse cost at all
    attrs = SimpleNamespace(totalCost=_legacy_total_cost())

    assert _session_cost(attrs) == (0.0355, "AUD")


def test_session_cost_without_any_cost() -> None:
    attrs = SimpleNamespace(totalCost=None, cost=None, chargingConfiguration=None)

    assert _session_cost(attrs) == (None, None)
