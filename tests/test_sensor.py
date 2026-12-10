"""Tests for Evnex sensors."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from custom_components.evnex.sensor import (
    EvnexChargePortConnectorEnergyMeterSensor,
    _session_cost,
)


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
