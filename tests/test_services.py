"""Tests for the evnex.set_load_profile action and the timed max-current number."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from evnex.schema.charge_points import EvnexChargePointLoadSchedule
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.evnex.const import DOMAIN, SIGNAL_LOAD_PROFILE_UPDATED
from custom_components.evnex.number import (
    ATTR_LOAD_PROFILE,
    EvnexNumber,
    EvnexNumberDescription,
    active_period,
)
from custom_components.evnex.services import (
    SERVICE_SET_LOAD_PROFILE,
    async_setup_services,
)

from .conftest import USER_ID, make_token_set

TZ = ZoneInfo("Australia/Sydney")
CP = "cp-1"


def schedule(periods, tz="Australia/Sydney"):
    return EvnexChargePointLoadSchedule(
        duration=86400,
        enabled=True,
        timezone=tz,
        units="A",
        chargingProfilePeriods=[{"start": s, "limit": lim} for s, lim in periods],
    )


@pytest.mark.parametrize(
    ("clock", "limit", "change"),
    [
        ("14:00", 0, "2026-12-13T14:10:00"),  # before the window
        ("14:10", 25, "2026-12-13T15:40:00"),  # on the start boundary
        ("15:00", 25, "2026-12-13T15:40:00"),  # inside
        (
            "15:40",
            0,
            "2026-12-14T00:00:00",
        ),  # on the stop boundary: next change is midnight
        ("23:59", 0, "2026-12-14T00:00:00"),
    ],
)
def test_active_period(clock, limit, change) -> None:
    periods = [(0, 0), (14 * 3600 + 600, 25), (15 * 3600 + 2400, 0)]
    hh, mm = map(int, clock.split(":"))
    now = datetime(2026, 12, 13, hh, mm, tzinfo=TZ)
    got_limit, got_change = active_period(periods, now)
    assert got_limit == limit
    assert got_change == datetime.fromisoformat(change).replace(tzinfo=TZ)


def test_active_period_never_returns_a_past_change_on_fall_back() -> None:
    """Auckland repeats 02:00-03:00 on 4 Apr 2027. In the second 02:30 a 02:45
    boundary read as the first 02:45 is already behind us; the next wake-up
    must still be in the future, or Home Assistant would fire it in a loop."""
    nz = ZoneInfo("Pacific/Auckland")
    now = datetime(2027, 4, 4, 2, 30, fold=1, tzinfo=nz)  # 02:30 NZST, second pass
    limit, change = active_period([(0, 0), (9900, 6)], now)
    assert limit == 0
    assert change > now
    assert change.utcoffset() == now.utcoffset()  # the 02:45 still to come


def test_active_period_on_spring_forward() -> None:
    nz = ZoneInfo("Pacific/Auckland")
    now = datetime(2026, 9, 27, 1, 30, tzinfo=nz)  # 02:00-03:00 does not exist today
    limit, change = active_period([(0, 0), (9000, 6)], now)  # 02:30
    assert change > now


def test_active_period_picks_the_earliest_boundary_on_spring_forward() -> None:
    """27 Sep 2026: 02:00-03:00 does not exist in Auckland. A skipped 02:30
    boundary must not hide the 03:00 one behind it."""
    nz = ZoneInfo("Pacific/Auckland")
    now = datetime(2026, 9, 27, 1, 30, tzinfo=nz)
    _, change = active_period([(0, 0), (9000, 25), (10800, 0)], now)
    assert change > now
    assert change.astimezone(timezone.utc) <= datetime(
        2026, 9, 27, 3, 0, tzinfo=nz
    ).astimezone(timezone.utc)


def test_active_period_sees_the_repeat_of_an_earlier_boundary_on_fall_back() -> None:
    """4 Apr 2027, first pass of 02:45: the 02:30 boundary comes round again
    in 45 minutes, not tomorrow."""
    nz = ZoneInfo("Pacific/Auckland")
    now = datetime(2027, 4, 4, 2, 45, fold=0, tzinfo=nz)
    _, change = active_period([(0, 0), (9000, 25), (9900, 0)], now)
    assert (
        change.astimezone(timezone.utc) - now.astimezone(timezone.utc)
    ) <= timedelta(minutes=45)


def test_active_period_walks_a_whole_year_without_stalling() -> None:
    """From any minute, following the returned changes always moves forward."""
    nz = ZoneInfo("Pacific/Auckland")
    periods = [(0, 0), (9000, 25), (9900, 0), (10800, 6), (82800, 0)]
    t = datetime(2026, 9, 26, tzinfo=nz)
    end = datetime(2027, 4, 6, tzinfo=nz)
    while t < end:
        _, change = active_period(periods, t)
        assert change.astimezone(timezone.utc) > t.astimezone(timezone.utc)
        assert change.astimezone(timezone.utc) - t.astimezone(
            timezone.utc
        ) <= timedelta(hours=25)
        t = change


@pytest.fixture
async def charger(hass: HomeAssistant):
    """A loaded evnex entry with one charge point device and the action registered."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USER_ID,
        data={"username": "user@example.com", "tokens": make_token_set().to_dict()},
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    client = MagicMock()
    client.set_charger_load_profile = AsyncMock(
        side_effect=lambda cp, charging_profile_periods, **kw: schedule(
            [(p["start"], p["limit"]) for p in charging_profile_periods],
            tz="Pacific/Auckland",  # what a Melbourne charger's reply said, 18 Dec 2026
        )
    )
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator.data.charge_point_brief = {CP: MagicMock()}
    coordinator.data.charge_point_details = {
        CP: MagicMock(maxCurrent=32.0, timeZone="Australia/Melbourne")
    }
    entry.runtime_data = MagicMock(client=client, coordinator=coordinator)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, CP)}
    )
    async_setup_services(hass)
    return device, client


async def call(hass, device, periods, **extra):
    return await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_LOAD_PROFILE,
        {"device_id": device.id, "periods": periods, **extra},
        blocking=True,
        return_response=True,
    )


async def test_set_load_profile_sends_periods(hass: HomeAssistant, charger) -> None:
    device, client = charger
    got = []
    unsub = async_dispatcher_connect(
        hass, SIGNAL_LOAD_PROFILE_UPDATED.format(CP), lambda *a: got.append(a)
    )
    resp = await call(
        hass,
        device,
        [
            {"start": 0, "limit": 0},
            {"start": "14:10", "limit": 25},
            {"start": 56400, "limit": 0},
        ],
    )
    await hass.async_block_till_done()
    unsub()

    client.set_charger_load_profile.assert_awaited_once()
    args, kwargs = client.set_charger_load_profile.call_args
    assert args == (CP,)
    assert kwargs["charging_profile_periods"] == [
        {"start": 0, "limit": 0},
        {"start": 51000, "limit": 25},
        {"start": 56400, "limit": 0},
    ]
    assert kwargs["duration"] == 86400 and kwargs["units"] == "A"
    assert resp["periods"][1] == {"start": 51000, "limit": 25}
    # the charger's own zone, not the reply's: the charger reads the times in it
    assert resp["timezone"] == "Australia/Melbourne"
    assert len(got) == 1 and got[0][1] == "Australia/Melbourne"


async def test_set_load_profile_falls_back_to_the_reply_zone(
    hass: HomeAssistant, charger
) -> None:
    device, client = charger
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    entry.runtime_data.coordinator.data.charge_point_details = {
        CP: MagicMock(maxCurrent=32.0, timeZone=None)
    }
    resp = await call(hass, device, [{"start": 0, "limit": 6}])
    assert resp["timezone"] == "Pacific/Auckland"


@pytest.mark.parametrize(
    "periods",
    [
        [{"start": 60, "limit": 0}],  # does not start at midnight
        [
            {"start": 0, "limit": 0},
            {"start": "15:00", "limit": 6},
            {"start": "14:00", "limit": 0},
        ],
        [{"start": 0, "limit": 0}, {"start": 0, "limit": 6}],  # duplicate start
        [{"start": 0, "limit": -1}],
        [{"start": 86400, "limit": 0}],
        [{"start": "25:00", "limit": 0}],
    ],
)
async def test_set_load_profile_rejects_bad_periods(
    hass: HomeAssistant, charger, periods
) -> None:
    device, client = charger
    with pytest.raises(vol.Invalid):
        await call(hass, device, periods)
    client.set_charger_load_profile.assert_not_awaited()


async def test_set_load_profile_rejects_limit_above_max(
    hass: HomeAssistant, charger
) -> None:
    device, client = charger
    with pytest.raises(ServiceValidationError):
        await call(hass, device, [{"start": 0, "limit": 40}])
    client.set_charger_load_profile.assert_not_awaited()


async def test_set_load_profile_unknown_device(hass: HomeAssistant, charger) -> None:
    other = dr.async_get(hass).async_get_or_create(
        config_entry_id=next(iter(charger[0].config_entries)),
        identifiers={(DOMAIN, "org-1")},
    )
    with pytest.raises(ServiceValidationError):
        await call(hass, other, [{"start": 0, "limit": 0}])


async def test_set_load_profile_api_error(hass: HomeAssistant, charger) -> None:
    device, client = charger
    client.set_charger_load_profile.side_effect = RuntimeError("HTTP 500")
    with pytest.raises(HomeAssistantError, match="HTTP 500"):
        await call(hass, device, [{"start": 0, "limit": 6}])


def make_number(hass):
    desc = EvnexNumberDescription(
        key="connector_1_maximum_current",
        initial_value=32.0,
        native_min_value=0.0,
        native_max_value=32.0,
        native_step=1.0,
    )
    with patch(
        "custom_components.evnex.entity.EvnexChargePointConnectorEntity.__init__",
        return_value=None,
    ):
        num = EvnexNumber(MagicMock(), MagicMock(), CP, "org-1", "1", desc)
    num.hass = hass
    num.charger_id = CP
    num.entity_id = "number.test_max_current"
    num.async_write_ha_state = MagicMock()
    return num


async def test_number_follows_timed_profile(hass: HomeAssistant) -> None:
    num = make_number(hass)
    sched = schedule([(0, 0), (14 * 3600 + 600, 25), (15 * 3600 + 2400, 0)])
    inside = datetime(2026, 12, 13, 15, 0, tzinfo=TZ)
    with (
        patch("custom_components.evnex.number.dt_util.now", return_value=inside),
        patch("custom_components.evnex.number.async_track_point_in_time") as track,
    ):
        num._on_load_profile(sched)
    assert num.native_value == 25.0
    assert track.call_args.args[2] == datetime(2026, 12, 13, 15, 40, tzinfo=TZ)
    attrs = num.extra_state_attributes
    assert attrs[ATTR_LOAD_PROFILE][1] == {"start": 51000, "limit": 25}

    # the charger's clock reaches the stop time: the slider drops to 0 A
    after = datetime(2026, 12, 13, 15, 40, tzinfo=TZ)
    with (
        patch("custom_components.evnex.number.dt_util.now", return_value=after),
        patch("custom_components.evnex.number.async_track_point_in_time"),
    ):
        num._apply_profile(after)
    assert num.native_value == 0.0


async def test_number_uses_the_charger_zone_over_the_reply(
    hass: HomeAssistant,
) -> None:
    num = make_number(hass)
    sched = schedule(
        [(0, 0), (14 * 3600 + 600, 25), (15 * 3600 + 2400, 0)], tz="Pacific/Auckland"
    )
    inside = datetime(2026, 12, 13, 15, 0, tzinfo=TZ)
    with (
        patch(
            "custom_components.evnex.number.dt_util.now",
            side_effect=lambda tz=None: inside.astimezone(tz),
        ),
        patch("custom_components.evnex.number.async_track_point_in_time") as track,
    ):
        num._on_load_profile(sched, "Australia/Sydney")
    assert num.native_value == 25.0  # 15:00 Sydney is inside 14:10-15:40 Sydney
    assert track.call_args.args[2] == datetime(2026, 12, 13, 15, 40, tzinfo=TZ)
    assert num.extra_state_attributes["load_profile_timezone"] == "Australia/Sydney"


async def test_number_flat_profile_clears_timed_one(hass: HomeAssistant) -> None:
    num = make_number(hass)
    with patch("custom_components.evnex.number.async_track_point_in_time"):
        num._on_load_profile(schedule([(0, 0), (3600, 10)]))
    num._on_load_profile(schedule([(0, 16)]))
    assert num.native_value == 16.0
    assert num.extra_state_attributes is None
