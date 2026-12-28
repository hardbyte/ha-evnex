"""Tests that long-term statistics add up every charging session."""

import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)

from custom_components.evnex.const import DOMAIN

from .conftest import (
    CHARGER_ID,
    make_coordinator_data,
    make_session,
    publish_poll,
    setup_integration,
)

T0 = datetime.datetime(2026, 1, 1, 8, tzinfo=datetime.timezone.utc)
POLL_INTERVAL = datetime.timedelta(minutes=5)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """Set up the recorder before anything else requests hass."""


async def _final_sums(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, polls: list[list]
) -> dict[str, float]:
    """Feed each poll's sessions through the recorder and return the total sums."""
    freezer.move_to(T0)
    assert await async_setup_component(hass, "sensor", {})
    entry = await setup_integration(hass, make_coordinator_data(sessions=polls[0]))
    registry = er.async_get(hass)
    entity_ids = {
        key: registry.async_get_entity_id("sensor", DOMAIN, f"{CHARGER_ID}_{key}")
        for key in ("session_energy", "session_cost")
    }

    for index, sessions in enumerate(polls):
        period_start = T0 + index * POLL_INTERVAL
        freezer.move_to(period_start + datetime.timedelta(minutes=1))
        await publish_poll(hass, entry, make_coordinator_data(sessions=sessions))
        await async_wait_recording_done(hass)
        freezer.move_to(period_start + POLL_INTERVAL)
        do_adhoc_statistics(hass, start=period_start)
        await async_wait_recording_done(hass)

    stats = await get_instance(hass).async_add_executor_job(
        lambda: statistics_during_period(
            hass,
            T0,
            None,
            set(entity_ids.values()),
            "5minute",
            {"energy": UnitOfEnergy.KILO_WATT_HOUR},
            {"sum"},
        )
    )
    return {key: stats[entity_id][-1]["sum"] for key, entity_id in entity_ids.items()}


def _session(session_id: str, start: int, kwh: float, *, ended: bool = False):
    """Build a session that began at the given poll and costs 0.25 per kWh."""
    start_date = T0 + start * POLL_INTERVAL
    return make_session(
        session_id,
        start=start_date,
        end=start_date + POLL_INTERVAL if ended else None,
        energy_wh=kwh * 1000,
        cost=kwh * 0.25,
    )


@pytest.mark.parametrize("second_session_kwh", [2, 9.5, 12])
async def test_statistics_add_up_consecutive_sessions(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, second_session_kwh: float
) -> None:
    """A new session counts in full whatever its size when first polled.

    Neither 9.5 nor 12 is enough of a drop from 10 for the value alone to show
    that a new session began.
    """
    first_ended = _session("s1", 1, 10, ended=True)
    sums = await _final_sums(
        hass,
        freezer,
        [
            [],
            [_session("s1", 1, 4)],
            [_session("s1", 1, 10)],
            [first_ended],
            [first_ended],
            [_session("s2", 5, second_session_kwh), first_ended],
            [_session("s2", 5, second_session_kwh, ended=True), first_ended],
        ],
    )

    total_kwh = 10 + second_session_kwh
    assert sums["session_energy"] == pytest.approx(total_kwh)
    assert sums["session_cost"] == pytest.approx(total_kwh * 0.25)


async def test_statistics_ignore_session_until_it_has_a_start_date(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    first_ended = _session("s1", 1, 10, ended=True)
    undated = make_session("s2", start=None, energy_wh=2000, cost=0.5)
    sums = await _final_sums(
        hass,
        freezer,
        [
            [],
            [_session("s1", 1, 10)],
            [first_ended],
            [undated, first_ended],
            [_session("s2", 3, 3), first_ended],
        ],
    )

    assert sums["session_energy"] == pytest.approx(13)
    assert sums["session_cost"] == pytest.approx(13 * 0.25)


async def test_statistics_do_not_count_sessions_from_before_setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    before = _session("s0", -5, 40, ended=True)
    sums = await _final_sums(
        hass, freezer, [[before], [before], [_session("s1", 2, 5), before]]
    )

    assert sums["session_energy"] == pytest.approx(5)
    assert sums["session_cost"] == pytest.approx(5 * 0.25)
