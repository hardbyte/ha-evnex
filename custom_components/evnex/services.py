"""Actions (services) for the Evnex integration."""

from __future__ import annotations

import logging
from datetime import time
from typing import Any

import voluptuous as vol
from evnex.schema.charge_points import EvnexChargePointLoadSchedule
from pydantic import ValidationError

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL_LOAD_PROFILE_UPDATED
from .models import describe_validation_error

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_LOAD_PROFILE = "set_load_profile"

ATTR_PERIODS = "periods"
ATTR_START = "start"
ATTR_LIMIT = "limit"

SECONDS_PER_DAY = 86400


def _start_seconds(value: Any) -> int:
    """A period start as seconds after midnight: an integer, or a time such as "16:30"."""
    if isinstance(value, bool):
        raise vol.Invalid("start must be seconds after midnight or a time like 16:30")
    if isinstance(value, time):
        parsed: time | None = value
    elif isinstance(value, (int, float)) or (
        isinstance(value, str) and value.strip().isdigit()
    ):
        seconds = int(value)
        if not 0 <= seconds < SECONDS_PER_DAY:
            raise vol.Invalid(f"start {seconds} is outside 0-{SECONDS_PER_DAY - 1}")
        return seconds
    else:
        parsed = dt_util.parse_time(str(value))
    if parsed is None:
        raise vol.Invalid(f"start {value!r} is not a time like 16:30 or seconds")
    return parsed.hour * 3600 + parsed.minute * 60 + parsed.second


def _check_periods(periods: list[dict[str, int]]) -> list[dict[str, int]]:
    """Periods must begin at midnight and run in time order."""
    starts = [p[ATTR_START] for p in periods]
    if starts[0] != 0:
        raise vol.Invalid("the first period must start at 0 (midnight)")
    if any(b <= a for a, b in zip(starts, starts[1:])):
        raise vol.Invalid("period starts must be in increasing time order")
    return periods


PERIOD_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_START): _start_seconds,
        vol.Required(ATTR_LIMIT): vol.All(vol.Coerce(int), vol.Range(min=0)),
    }
)

SET_LOAD_PROFILE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_PERIODS): vol.All(
            cv.ensure_list, vol.Length(min=1), [PERIOD_SCHEMA], _check_periods
        ),
    }
)


def _resolve_charger(hass: HomeAssistant, device_id: str):
    """Return (config entry, charge point id) for an Evnex charger device."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"Unknown device {device_id}")
    ids = [ident for domain, ident in device.identifiers if domain == DOMAIN]
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (
            entry.entry_id not in device.config_entries
            or entry.state is not ConfigEntryState.LOADED
        ):
            continue
        data = entry.runtime_data.coordinator.data
        for ident in ids:
            if data and ident in data.charge_point_brief:
                return entry, ident
    raise ServiceValidationError(
        f"Device {device.name or device_id} is not a loaded Evnex charge point"
    )


def _charger_zone(entry, charger_id: str) -> str | None:
    """The charger's own time zone, used for profile times.

    The reply to a profile write carries a `timezone` too, but for a charger that reports
    Australia/Melbourne it said Pacific/Auckland, and profiles built in that zone held the
    car at 0 A when they should have let it charge.
    """
    data = entry.runtime_data.coordinator.data
    detail = data.charge_point_details.get(charger_id) if data else None
    zone = getattr(detail, "timeZone", None)
    return zone if isinstance(zone, str) and zone else None


def _max_current(entry, charger_id: str) -> float | None:
    data = entry.runtime_data.coordinator.data
    detail = data.charge_point_details.get(charger_id) if data else None
    return getattr(detail, "maxCurrent", None)


async def _async_set_load_profile(call: ServiceCall) -> ServiceResponse:
    hass = call.hass
    entry, charger_id = _resolve_charger(hass, call.data[ATTR_DEVICE_ID])
    periods = call.data[ATTR_PERIODS]
    max_current = _max_current(entry, charger_id)
    if max_current is not None and any(p[ATTR_LIMIT] > max_current for p in periods):
        raise ServiceValidationError(
            f"A limit is above the charger's maximum of {max_current:g} A"
        )

    _LOGGER.info("Setting load profile on %s: %s", charger_id, periods)
    try:
        resp = await entry.runtime_data.client.set_charger_load_profile(
            charger_id,
            charging_profile_periods=periods,
            enabled=True,
            duration=SECONDS_PER_DAY,  # a daily profile: the number entity models no other
            units="A",
        )
    except ValidationError as err:
        raise HomeAssistantError(describe_validation_error(err)) from None
    except Exception as err:  # httpx and Evnex errors alike: report, don't crash
        raise HomeAssistantError(
            f"Evnex did not accept the load profile: {err}"
        ) from err
    if not isinstance(resp, EvnexChargePointLoadSchedule):
        raise HomeAssistantError(f"Unexpected reply from Evnex: {resp!r}")

    zone = _charger_zone(entry, charger_id) or resp.timezone
    # Load the zone off the event loop; the number entities then read it from cache
    await dt_util.async_get_time_zone(zone)
    async_dispatcher_send(
        hass, SIGNAL_LOAD_PROFILE_UPDATED.format(charger_id), resp, zone
    )
    await entry.runtime_data.coordinator.async_request_refresh()
    if call.return_response:
        return {
            "timezone": zone,
            "duration": resp.duration,
            "units": resp.units,
            "periods": [
                {ATTR_START: p.start, ATTR_LIMIT: p.limit}
                for p in resp.chargingProfilePeriods
            ],
        }
    return None


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_LOAD_PROFILE,
        _async_set_load_profile,
        schema=SET_LOAD_PROFILE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
