"""Sensor platform for evnex."""

import datetime
import logging

from evnex.schema.v3.charge_points import (
    EvnexChargePointSession,
    EvnexChargePointSessionAttributes,
)

from homeassistant.const import UnitOfElectricCurrent, UnitOfTemperature

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfFrequency,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import EvnexConfigEntry
from .entity import (
    EvnexChargePointConnectorEntity,
    EvnexCoordinator,
    EvnexOrgEntity,
    EvnexChargerEntity,
)


_LOGGER = logging.getLogger(__name__)

# Oldest stored meter reading to report as the current grid power
MAX_STORED_METER_AGE = datetime.timedelta(minutes=10)

MAX_SESSIONS_IN_ATTRIBUTES = 10  # Configurable: Number of recent sessions to store


class EvnexOrgWidePowerUsageSensorToday(EvnexOrgEntity, SensorEntity):
    _attr_has_entity_name = True
    entity_description = SensorEntityDescription(
        key="org_wide_power_usage_today",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        org_id: str,
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            org_id=org_id,
        )

    @property
    def native_value(self):
        """Return the state of the sensor."""
        org_insights = self.coordinator.data.org_insights.get(self.org_id)
        if org_insights and len(org_insights) > 0:
            return org_insights[-1].powerUsage
        return None

    @property
    def last_reset(self):
        org_insights = self.coordinator.data.org_insights.get(self.org_id)
        if org_insights and len(org_insights) > 0:
            return org_insights[-1].startDate
        return None


class EvnexOrgWideChargeSessionsCountSensor(EvnexOrgEntity, SensorEntity):
    entity_description = SensorEntityDescription(
        key="org_wide_charger_sessions_today",
        native_unit_of_measurement="sessions",
        state_class=SensorStateClass.TOTAL,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        org_id: str,
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            org_id=org_id,
        )

    @property
    def native_value(self):
        """Return the state of the sensor."""
        org_insights = self.coordinator.data.org_insights.get(self.org_id)
        if org_insights and len(org_insights) > 0:
            return org_insights[-1].sessions
        return None

    @property
    def last_reset(self):
        return self.coordinator.data.org_insights[self.org_id][-1].startDate


class EvnexOrgTierSensor(EvnexOrgEntity, SensorEntity):
    entity_description = SensorEntityDescription(
        key="org_tier",
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        org_id: str,
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            org_id=org_id,
        )

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if self.org_brief:
            return self.org_brief.tier
        return None


class EvnexChargerNetworkStatusSensor(EvnexChargerEntity, SensorEntity):
    entity_description = SensorEntityDescription(
        key="charger_network_status",
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self):
        if self.charge_point_brief:
            return str.lower(self.charge_point_brief.networkStatus)
        return None


def _session_cost(
    attrs: EvnexChargePointSessionAttributes,
) -> tuple[float | None, str | None]:
    """Return a session's cost and currency as shown in the Evnex app.

    The legacy totalCost prices only the grid energy at a single flat rate,
    so it is far off for solar or time-of-use charging. Newer evnex releases
    parse cost, which covers every tariff (solar at the export rate); fall
    back to totalCost for older sessions and older evnex releases.
    """
    cost = getattr(attrs, "cost", None)
    if cost is not None and cost.total is not None:
        config = getattr(attrs, "chargingConfiguration", None)
        currency = config.currency if config is not None else None
        if currency is None and attrs.totalCost is not None:
            currency = attrs.totalCost.currency
        return cost.total, currency
    if attrs.totalCost is not None and attrs.totalCost.amount is not None:
        return attrs.totalCost.amount, attrs.totalCost.currency
    return None, None


class EvnexChargerSessionTotalSensor(EvnexChargerEntity, SensorEntity):
    """Total for the latest charging session, held until the next one starts.

    Each session counts up from zero, but a new session can already be larger
    than the last one by the time it is first polled, so its value alone doesn't
    show that a new cycle began. last_reset carries the session's start time so
    that long-term statistics add up every session.
    """

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
    ) -> None:
        """Initialize the session total sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            key=self.entity_description.key,
        )

    def _session_total(self, attrs: EvnexChargePointSessionAttributes) -> float | None:
        """Return this sensor's total for a session."""
        raise NotImplementedError

    @property
    def native_value(self) -> float | None:
        """Return the latest session's total."""
        if self.charger_id not in self.coordinator.data.charge_point_sessions:
            return None
        if not self.charge_point_sessions:
            # A known zero, unlike None, lets statistics count the whole of a
            # new charger's first session.
            return 0.0
        if self.last_reset is None:
            # Without a start time, statistics would treat this session as a
            # continuation of the previous one.
            return None
        attrs = self.charge_point_sessions[0].attributes
        total = self._session_total(attrs)
        if total is None and attrs.endDate is None:
            return 0.0
        return total

    @property
    def last_reset(self) -> datetime.datetime | None:
        """Return when the latest session started."""
        if not self.charge_point_sessions:
            return None
        start_date = self.charge_point_sessions[0].attributes.startDate
        if start_date is not None and start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=datetime.timezone.utc)
        return start_date


class EvnexChargerSessionEnergy(EvnexChargerSessionTotalSensor):
    entity_description = SensorEntityDescription(
        key="session_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )

    def _session_total(self, attrs: EvnexChargePointSessionAttributes) -> float | None:
        return attrs.totalPowerUsage


class EvnexChargerSessionCost(EvnexChargerSessionTotalSensor):
    entity_description = SensorEntityDescription(
        key="session_cost",
        state_class=SensorStateClass.TOTAL,
        device_class=SensorDeviceClass.MONETARY,
    )

    def _session_total(self, attrs: EvnexChargePointSessionAttributes) -> float | None:
        return _session_cost(attrs)[0]


class EvnexChargerSessionTime(EvnexChargerEntity, SensorEntity):
    entity_description = SensorEntityDescription(
        key="session_time",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self):
        sessions = self.coordinator.data.charge_point_sessions.get(self.charger_id)
        if sessions and len(sessions) > 0:
            latest_session: EvnexChargePointSession = sessions[0]
            if latest_session.attributes and latest_session.attributes.startDate:
                start_date = latest_session.attributes.startDate
                if latest_session.attributes.endDate is None:
                    if start_date.tzinfo is None:
                        start_date = start_date.replace(tzinfo=datetime.timezone.utc)
                    now = datetime.datetime.now(datetime.timezone.utc)
                    return (now - start_date).total_seconds()
                elif latest_session.attributes.endDate:
                    end_date = latest_session.attributes.endDate
                    if start_date.tzinfo is None:
                        start_date = start_date.replace(tzinfo=datetime.timezone.utc)
                    if end_date.tzinfo is None:
                        end_date = end_date.replace(tzinfo=datetime.timezone.utc)
                    return (end_date - start_date).total_seconds()
        return None


class EvnexChargerLastSessionStartTime(EvnexChargerEntity, SensorEntity):
    entity_description = SensorEntityDescription(
        key="session_start_time",
        device_class=SensorDeviceClass.TIMESTAMP,
    )

    def __init__(self, coordinator, charger_id, org_id_for_charger) -> None:
        super().__init__(
            coordinator, charger_id, org_id_for_charger, key=self.entity_description.key
        )

    @property
    def native_value(self):
        sessions = self.coordinator.data.charge_point_sessions.get(self.charger_id)
        if sessions and len(sessions) > 0:
            latest_session: EvnexChargePointSession = sessions[0]
            if latest_session.attributes and latest_session.attributes.startDate:
                return latest_session.attributes.startDate
        return None


class EvnexChargerSessionHistorySensor(EvnexChargerEntity, SensorEntity):
    """Sensor to expose recent charging session history."""

    entity_description = SensorEntityDescription(
        key="charger_session_history",
    )

    def __init__(self, coordinator, charger_id, org_id_for_charger) -> None:
        super().__init__(
            coordinator, charger_id, org_id_for_charger, key=self.entity_description.key
        )

    @property
    def native_value(self):
        """Return the state of the sensor (e.g., count of recent sessions)."""
        sessions = self._get_formatted_sessions()
        return len(sessions)

    @property
    def extra_state_attributes(self):
        """Return the recent session data as attributes."""
        attributes = super().extra_state_attributes or {}
        attributes["sessions"] = self._get_formatted_sessions()
        # You could also add the timestamp of the absolute latest session start/end here if useful
        # Or the total energy/cost from these displayed sessions
        return attributes

    def _get_formatted_sessions(self) -> list[dict]:
        """Helper to get and format recent sessions."""
        if not self.charge_point_sessions:
            return []

        formatted_sessions = []
        # API returns sessions newest first, so take the first N sessions
        for session_data in self.charge_point_sessions[:MAX_SESSIONS_IN_ATTRIBUTES]:
            attrs = session_data.attributes
            if not attrs:
                continue

            session_entry = {
                "session_id": session_data.id,
                "start_time": attrs.startDate.isoformat() if attrs.startDate else None,
                "end_time": attrs.endDate.isoformat() if attrs.endDate else None,
                "status": attrs.sessionStatus,  # e.g., "COMPLETED", "ACTIVE"
                "connector_id": attrs.connectorId,
                "energy_wh": attrs.totalPowerUsage,  # This is already in Wh
                "duration_seconds": None,
                "cost": None,
                "currency": None,
            }

            if attrs.startDate and attrs.endDate:
                # Ensure they are timezone-aware for correct subtraction
                start = attrs.startDate
                end = attrs.endDate
                if start.tzinfo is None:
                    start = start.replace(tzinfo=datetime.timezone.utc)
                if end.tzinfo is None:
                    end = end.replace(tzinfo=datetime.timezone.utc)
                session_entry["duration_seconds"] = (end - start).total_seconds()
            elif attrs.startDate and attrs.endDate is None:  # Active session
                start = attrs.startDate
                if start.tzinfo is None:
                    start = start.replace(tzinfo=datetime.timezone.utc)
                now = datetime.datetime.now(datetime.timezone.utc)
                session_entry["duration_seconds"] = (now - start).total_seconds()

            session_entry["cost"], session_entry["currency"] = _session_cost(attrs)

            # You can add more fields if needed, e.g., attrs.reason for session end

            formatted_sessions.append(session_entry)

        return formatted_sessions


class EvnexChargePortConnectorStatusSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    entity_description = SensorEntityDescription(
        key="connector_status",
    )

    def __init__(self, coordinator, charger_id, org_id, connector_id) -> None:
        super().__init__(
            coordinator,
            charger_id,
            org_id,
            connector_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self):
        if self.connector_brief:
            return str.lower(self.connector_brief.ocppStatus)
        return None

    # Icons come from icons.json (keyed by the lowercase state). A previous
    # `icon` property compared against uppercase statuses that never matched
    # the lowercase native_value, so it always fell back to mdi:help-circle
    # and, because an entity-supplied icon overrides icons.json, hid the state
    # icons entirely.


class EvnexChargePortConnectorVoltageSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    entity_description = SensorEntityDescription(
        key="connector_voltage_l1",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(
        self, coordinator, charger_id, org_id, connector_id, line: str = "l1"
    ) -> None:
        super().__init__(
            coordinator,
            charger_id,
            org_id,
            connector_id,
            key=f"connector_voltage_{line}",
        )
        self.line = line

    @property
    def native_value(self):
        if self.connector_brief and self.connector_brief.meter:
            return getattr(
                self.connector_brief.meter, f"voltage{str.capitalize(self.line)}N"
            )
        return None


class EvnexChargePortConnectorCurrentSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    entity_description = SensorEntityDescription(
        key="connector_current_l1",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
        connector_id: str = "1",
        line: str = "l1",
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=f"connector_current_{line}",
        )
        self.line = line

    @property
    def native_value(self):
        if not self.connector_brief or not self.connector_brief.meter:
            return None
        # Meter readings linger after a disconnect; only report current draw
        # while the connector is actively charging.
        if self.connector_brief.ocppStatus != "CHARGING":
            return 0
        return getattr(
            self.connector_brief.meter, f"current{str.capitalize(self.line)}"
        )


class EvnexChargePortConnectorPowerSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    entity_description = SensorEntityDescription(
        key="connector_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
        connector_id: str = "1",
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self):
        if (
            not self.connector_brief
            or not self.connector_brief.meter
            or self.connector_brief.meter.power is None
        ):
            return None
        # Meter readings linger after a disconnect; only report power while
        # the connector is actively charging.
        if self.connector_brief.ocppStatus != "CHARGING":
            return 0
        return self.connector_brief.meter.power / 1000


class EvnexChargePortConnectorEnergyMeterSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    """Lifetime energy imported through a connector."""

    entity_description = SensorEntityDescription(
        key="connector_energy_meter",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
        connector_id: str = "1",
    ) -> None:
        """Initialize the connector energy meter sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self) -> float | None:
        """Return the lifetime imported energy in kWh."""
        connector = self.coordinator.data.connector_brief.get(
            (self.charger_id, self.connector_id)
        )
        if not connector or not connector.meter:
            return None
        return connector.meter.raw_register / 1000


class EvnexChargePortConnectorSupplyPowerSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    """Grid draw measured by the charger's CT clamp, when installed."""

    entity_description = SensorEntityDescription(
        key="connector_supply_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
        connector_id: str = "1",
    ) -> None:
        """Initialize the supply power sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self) -> float | None:
        """Return the live grid draw, or a recent stored reading, in kW."""
        if live := self.coordinator.data.energy_meter_reading.get(self.charger_id):
            return live.supplyActivePower / 1000

        connector = self.connector_brief
        if (
            not connector
            or not connector.meter
            or connector.meter.supplyActivePower is None
        ):
            return None
        # The stored reading stops updating when the vehicle is unplugged;
        # report unknown rather than presenting an old value as current.
        updated = connector.meter.updatedDate
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=datetime.timezone.utc)
        age = datetime.datetime.now(datetime.timezone.utc) - updated
        if age > MAX_STORED_METER_AGE:
            return None
        return connector.meter.supplyActivePower / 1000


class EvnexChargePortConnectorFrequencySensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    entity_description = SensorEntityDescription(
        key="connector_frequency",
        device_class=SensorDeviceClass.FREQUENCY,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
        connector_id: str = "1",
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self):
        if self.connector_brief and self.connector_brief.meter:
            return self.connector_brief.meter.frequency
        return None


class EvnexChargePortConnectorTemperatureSensor(
    EvnexChargePointConnectorEntity, SensorEntity
):
    entity_description = SensorEntityDescription(
        key="connector_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    )

    def __init__(
        self,
        coordinator: EvnexCoordinator,
        charger_id: str,
        org_id: str,
        connector_id: str = "1",
    ) -> None:
        """Initialize the current sensor."""
        super().__init__(
            coordinator=coordinator,
            charger_id=charger_id,
            org_id=org_id,
            connector_id=connector_id,
            key=self.entity_description.key,
        )

    @property
    def native_value(self):
        if (
            self.connector_brief
            and self.connector_brief.meter
            and self.connector_brief.meter.temperature is not None
        ):
            return self.connector_brief.meter.temperature
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EvnexConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensor platform."""

    coordinator = config_entry.runtime_data.coordinator

    entities: list[SensorEntity] = []
    if not coordinator.data:
        _LOGGER.warning("Coordinator data not available for sensor setup")
        return

    charge_point_to_org_map = coordinator.data.charge_point_to_org_map

    # Org Sensors
    # This Sensor shows org wide weekly summary of powerUsage, charging sessions, cost
    for org_id in coordinator.data.org_briefs.keys():
        entities.append(
            EvnexOrgWidePowerUsageSensorToday(coordinator=coordinator, org_id=org_id)
        )
        entities.append(
            EvnexOrgWideChargeSessionsCountSensor(
                coordinator=coordinator, org_id=org_id
            )
        )
        entities.append(EvnexOrgTierSensor(coordinator=coordinator, org_id=org_id))

    # Charger and Connector Sensors
    for charger_id, charger_brief_obj in coordinator.data.charge_point_brief.items():
        org_id_for_charger = charge_point_to_org_map.get(charger_id)
        if org_id_for_charger is None:
            _LOGGER.warning(
                f"Charger {charger_id} does not have an associated organization ID."
            )
            continue

        # Charger-level sensors
        entities.append(
            EvnexChargerNetworkStatusSensor(coordinator, charger_id, org_id_for_charger)
        )
        entities.append(
            EvnexChargerSessionEnergy(coordinator, charger_id, org_id_for_charger)
        )
        entities.append(
            EvnexChargerSessionCost(coordinator, charger_id, org_id_for_charger)
        )
        entities.append(
            EvnexChargerSessionTime(coordinator, charger_id, org_id_for_charger)
        )
        entities.append(
            EvnexChargerLastSessionStartTime(
                coordinator, charger_id, org_id_for_charger
            )
        )
        entities.append(
            EvnexChargerSessionHistorySensor(
                coordinator, charger_id, org_id_for_charger
            )
        )

        # Connector-level sensors
        charge_point_detail_v3 = coordinator.data.charge_point_details.get(charger_id)
        if charge_point_detail_v3 and charge_point_detail_v3.connectors:
            for connector_detail_v3 in charge_point_detail_v3.connectors:
                connector_id = connector_detail_v3.connectorId

                entities.append(
                    EvnexChargePortConnectorStatusSensor(
                        coordinator, charger_id, org_id_for_charger, connector_id
                    )
                )
                entities.append(
                    EvnexChargePortConnectorVoltageSensor(
                        coordinator, charger_id, org_id_for_charger, connector_id
                    )
                )
                if connector_detail_v3.meter.voltageL2N is not None:
                    entities.append(
                        EvnexChargePortConnectorVoltageSensor(
                            coordinator,
                            charger_id,
                            org_id_for_charger,
                            connector_id,
                            "l2",
                        )
                    )
                if connector_detail_v3.meter.voltageL3N is not None:
                    entities.append(
                        EvnexChargePortConnectorVoltageSensor(
                            coordinator,
                            charger_id,
                            org_id_for_charger,
                            connector_id,
                            "l3",
                        )
                    )

                entities.append(
                    EvnexChargePortConnectorCurrentSensor(
                        coordinator, charger_id, org_id_for_charger, connector_id
                    )
                )
                if connector_detail_v3.meter.currentL2 is not None:
                    entities.append(
                        EvnexChargePortConnectorCurrentSensor(
                            coordinator,
                            charger_id,
                            org_id_for_charger,
                            connector_id,
                            "l2",
                        )
                    )

                if connector_detail_v3.meter.currentL3 is not None:
                    entities.append(
                        EvnexChargePortConnectorCurrentSensor(
                            coordinator,
                            charger_id,
                            org_id_for_charger,
                            connector_id,
                            "l3",
                        )
                    )

                if connector_detail_v3.meter.temperature is not None:
                    entities.append(
                        EvnexChargePortConnectorTemperatureSensor(
                            coordinator, charger_id, org_id_for_charger, connector_id
                        )
                    )

                entities.append(
                    EvnexChargePortConnectorPowerSensor(
                        coordinator, charger_id, org_id_for_charger, connector_id
                    )
                )
                entities.append(
                    EvnexChargePortConnectorEnergyMeterSensor(
                        coordinator, charger_id, org_id_for_charger, connector_id
                    )
                )
                if connector_detail_v3.meter.supplyActivePower is not None:
                    entities.append(
                        EvnexChargePortConnectorSupplyPowerSensor(
                            coordinator, charger_id, org_id_for_charger, connector_id
                        )
                    )
                entities.append(
                    EvnexChargePortConnectorFrequencySensor(
                        coordinator, charger_id, org_id_for_charger, connector_id
                    )
                )

    async_add_entities(entities)
