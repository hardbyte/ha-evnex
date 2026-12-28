"""Typed coordinator payload for the Evnex integration."""

from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError

from evnex.schema.charge_points import (
    EvnexChargePoint,
    EvnexChargePointEnergyMeterReading,
    EvnexChargePointOverrideConfig,
)
from evnex.schema.org import EvnexOrgBrief, EvnexOrgInsightEntry
from evnex.schema.user import EvnexUserDetail
from evnex.schema.v3.charge_points import (
    EvnexChargePointConnector,
    EvnexChargePointDetail,
    EvnexChargePointSession,
)


class EvnexCoordinatorData(BaseModel):
    """Snapshot of Evnex API state published by the DataUpdateCoordinator."""

    user: EvnexUserDetail | None = None
    # by org_id
    org_briefs: dict[str, EvnexOrgBrief] = Field(default_factory=dict)
    # by org_id
    org_insights: dict[str, list[EvnexOrgInsightEntry]] = Field(default_factory=dict)
    # by org_id -> list of CPs
    charge_points_by_org: dict[str, list[EvnexChargePoint]] = Field(
        default_factory=dict
    )
    # by cp_id
    charge_point_brief: dict[str, EvnexChargePoint] = Field(default_factory=dict)
    # by cp_id
    charge_point_details: dict[str, EvnexChargePointDetail] = Field(
        default_factory=dict
    )
    # by cp_id
    charge_point_override: dict[str, EvnexChargePointOverrideConfig] = Field(
        default_factory=dict
    )
    # by cp_id
    charge_point_sessions: dict[str, list[EvnexChargePointSession]] = Field(
        default_factory=dict
    )
    # by cp_id; only present when a live reading succeeded on this update
    energy_meter_reading: dict[str, EvnexChargePointEnergyMeterReading] = Field(
        default_factory=dict
    )
    # by (cp_id, connectorId)
    connector_brief: dict[tuple[str, str], EvnexChargePointConnector] = Field(
        default_factory=dict
    )
    # by cp_id -> org_id
    charge_point_to_org_map: dict[str, str] = Field(default_factory=dict)


def describe_validation_error(err: ValidationError) -> str:
    """Summarise a schema mismatch without quoting the API response.

    str(err) and its traceback include the response, which holds account
    details, and people paste these logs into public issues. The field paths
    are what is needed to fix the mismatch.
    """
    problems = "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in err.errors(
            include_input=False, include_context=False, include_url=False
        )
    )
    return f"Unexpected Evnex API response for {err.title}: {problems}"
