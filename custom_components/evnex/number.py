"""Number platform for ocpp."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any


from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    RestoreNumber,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.util import dt as dt_util

from .const import DATA_UPDATED, SIGNAL_LOAD_PROFILE_UPDATED
from .coordinator import EvnexConfigEntry
from .entity import EvnexChargePointConnectorEntity
from evnex.api import Evnex
from evnex.schema.charge_points import EvnexChargePointLoadSchedule
from evnex.schema.v3.charge_points import (
    EvnexChargePointDetail as EvnexChargePointDetailV3,
)


_LOGGER = logging.getLogger(__name__)

ATTR_LOAD_PROFILE = "load_profile"
ATTR_LOAD_PROFILE_TIMEZONE = "load_profile_timezone"
ATTR_NEXT_CHANGE = "next_change"


def active_period(
    periods: list[tuple[int, int]], now: datetime
) -> tuple[int, datetime]:
    """The limit in force at `now` and when it next changes.

    `periods` are (start, limit) pairs, start in seconds after midnight in
    `now`'s timezone, sorted, the first starting at 0. The profile repeats daily.
    The change returned is always later than `now` in real time: in the hour a
    daylight-saving fall-back repeats, a wall-clock boundary can lie behind us
    (and scheduling a wake-up in the past would fire at once, again and again).
    """
    secs = now.hour * 3600 + now.minute * 60 + now.second
    limit = periods[0][1]
    for start, lim in periods:
        if start <= secs:
            limit = lim
    utc_now = now.astimezone(timezone.utc)
    # Every boundary in the next two days, both readings of an ambiguous or
    # skipped wall time (a fall-back repeats an hour, a spring-forward skips
    # one), and the earliest that is still ahead of us in real time. A skipped
    # time can yield a wake-up that changes nothing; it never yields a past one.
    candidates = [
        candidate
        for days in range(3)
        for start, _ in periods
        for candidate in _both_folds(now, days, start)
        if candidate.astimezone(timezone.utc) > utc_now
    ]
    if candidates:
        return limit, min(candidates, key=lambda c: c.astimezone(timezone.utc))
    raise ValueError("no future period boundary")  # unreachable: periods[0] is 0


def _both_folds(now: datetime, days: int, start: int) -> tuple[datetime, datetime]:
    """Wall time `start` seconds after midnight, `days` after `now`'s date."""
    midnight = datetime.combine(now.date() + timedelta(days=days), time())
    wall = (midnight + timedelta(seconds=start)).replace(tzinfo=now.tzinfo)
    return wall, wall.replace(fold=1)


@dataclass(frozen=True, kw_only=True)
class EvnexNumberDescription(NumberEntityDescription):
    """Class to describe a Number entity."""

    initial_value: float | None = None


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EvnexConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the number sliders."""

    entities = []
    evnex_api_client = config_entry.runtime_data.client
    coordinator = config_entry.runtime_data.coordinator
    if not coordinator.data or not coordinator.data.user:
        _LOGGER.warning(
            "Number setup: Coordinator data or user data not available yet."
        )
        return
    user_detail = coordinator.data.user
    all_org_charge_points_data = coordinator.data.charge_points_by_org

    for org_brief in user_detail.organisations:
        org_id = org_brief.id
        charge_points_in_org = all_org_charge_points_data.get(org_id, [])

        for charge_point_obj in charge_points_in_org:
            charger_id = charge_point_obj.id
            charge_point_detail_v3: EvnexChargePointDetailV3 | None = (
                coordinator.data.charge_point_details.get(charger_id)
            )

            if charge_point_detail_v3 and charge_point_detail_v3.connectors:
                for connector_v3_brief in charge_point_detail_v3.connectors:
                    connector_id = connector_v3_brief.connectorId
                    # connector_v3_brief is the EvnexChargePointConnector object

                    if connector_v3_brief.maxAmperage is not None:
                        description = EvnexNumberDescription(
                            key=f"connector_{connector_id}_maximum_current",  # Unique key
                            icon="mdi:speedometer",  # Changed icon
                            initial_value=float(connector_v3_brief.maxAmperage),
                            native_min_value=0.0,  # Common minimum for EVSEs
                            native_max_value=float(connector_v3_brief.maxAmperage),
                            native_step=1.0,
                            # mode=NumberMode.SLIDER, # Optional: if you want a slider
                        )
                        entities.append(
                            EvnexNumber(
                                evnex_api_client,
                                coordinator,
                                charger_id,
                                org_id,
                                connector_id,
                                description,
                            )
                        )
                    else:
                        _LOGGER.debug(
                            f"Max amperage not available for charger {charger_id} connector {connector_id}"
                        )
            else:
                _LOGGER.debug(
                    f"No V3 connector details for charger {charger_id} in org {org_id} for number entities."
                )

    if entities:
        async_add_entities(entities)


class EvnexNumber(EvnexChargePointConnectorEntity, RestoreNumber, NumberEntity):
    """Individual slider for setting charge rate."""

    entity_description: EvnexNumberDescription

    def __init__(
        self,
        api_client,
        coordinator,
        charger_id,
        org_id,
        connector_id: str,
        description,
    ) -> None:
        """Initialize a Number instance."""
        self.evnex: Evnex = api_client
        self.entity_description = description
        self._attr_native_value = self.entity_description.initial_value
        self._attr_should_poll = False
        # A multi-period load profile written by the evnex.set_load_profile action
        self._profile: list[tuple[int, int]] | None = None
        self._profile_tz: str | None = None
        self._next_change: datetime | None = None
        self._unsub_step = None

        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=description.key,
        )

    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        if restored := await self.async_get_last_number_data():
            self._attr_native_value = restored.native_value
        async_dispatcher_connect(
            self.hass, DATA_UPDATED, self._schedule_immediate_update
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LOAD_PROFILE_UPDATED.format(self.charger_id),
                self._on_load_profile,
            )
        )
        self.async_on_remove(self._cancel_step)
        # The charger keeps its profile across a Home Assistant restart; so do we.
        last = await self.async_get_last_state()
        if last and (saved := last.attributes.get(ATTR_LOAD_PROFILE)):
            try:
                self._profile = [(int(p["start"]), int(p["limit"])) for p in saved]
                self._profile_tz = last.attributes.get(ATTR_LOAD_PROFILE_TIMEZONE)
            except (KeyError, TypeError, ValueError):
                self._profile = None
            else:
                if self._profile_tz:
                    # Load the zone off the event loop, for the cached lookup below
                    await dt_util.async_get_time_zone(self._profile_tz)
                self._apply_profile(write=False)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The timed load profile in force, if one was set."""
        if not self._profile:
            return None
        return {
            ATTR_LOAD_PROFILE: [{"start": s, "limit": lim} for s, lim in self._profile],
            ATTR_LOAD_PROFILE_TIMEZONE: self._profile_tz,
            ATTR_NEXT_CHANGE: self._next_change.isoformat()
            if self._next_change
            else None,
        }

    @callback
    def _cancel_step(self) -> None:
        if self._unsub_step:
            self._unsub_step()
            self._unsub_step = None

    @callback
    def _on_load_profile(
        self, schedule: EvnexChargePointLoadSchedule, zone: str | None = None
    ) -> None:
        """A load profile was written to this charger by the set_load_profile action.

        `zone` is the charger's own time zone, which its profile times are read in.
        """
        periods = sorted((p.start, p.limit) for p in schedule.chargingProfilePeriods)
        if not periods:
            return  # nothing to show: leave the current state alone
        self._profile_tz = zone or schedule.timezone
        if len(periods) == 1:
            # a flat profile is just a limit: show it as one
            self._profile = None
            self._cancel_step()
            self._next_change = None
            self._attr_native_value = float(periods[0][1])
            self.async_write_ha_state()
            return
        self._profile = periods
        self._apply_profile()

    @callback
    def _apply_profile(self, _now: datetime | None = None, write: bool = True) -> None:
        """Show the limit in force now and wake up when it changes."""
        self._cancel_step()
        if not self._profile:
            return
        tz = (
            dt_util.get_time_zone(self._profile_tz) if self._profile_tz else None
        ) or dt_util.get_default_time_zone()
        limit, change = active_period(self._profile, dt_util.now(tz))
        self._attr_native_value = float(limit)
        self._next_change = change
        self._unsub_step = async_track_point_in_time(
            self.hass, self._apply_profile, change
        )
        if write:
            self.async_write_ha_state()

    @callback
    def _schedule_immediate_update(self) -> None:
        self.async_schedule_update_ha_state(True)

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if (
            not self.charge_point_brief
            or self.charge_point_brief.networkStatus == "OFFLINE"
        ):
            return False
        return super().available

    async def async_set_native_value(self, value) -> None:
        """Set new value."""
        num_value = float(value)
        _LOGGER.info(f"Setting current to {num_value}A")

        resp = await self.evnex.set_charger_load_profile(
            self.charger_id,
            charging_profile_periods=[{"limit": num_value, "start": 0}],
            enabled=True,
            duration=86400,
            units="A",
        )

        if isinstance(resp, EvnexChargePointLoadSchedule):
            # a flat limit replaces any timed profile on the charger
            self._profile = None
            self._next_change = None
            self._cancel_step()
            self._attr_native_value = num_value
            self.async_write_ha_state()
            # the profile is the charger's, not this connector's: tell the others
            async_dispatcher_send(
                self.hass, SIGNAL_LOAD_PROFILE_UPDATED.format(self.charger_id), resp
            )
        else:
            _LOGGER.warning(f"Failed request: {resp}")

        await self.coordinator.async_request_refresh()
