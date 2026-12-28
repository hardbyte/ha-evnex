"""Shared fixtures for evnex integration tests."""

import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from evnex.auth import AuthChallenge, TokenSet
from evnex.schema.charge_points import EvnexChargePoint
from evnex.schema.user import EvnexUserDetail
from evnex.schema.v3.charge_points import (
    EvnexChargePointDetail,
    EvnexChargePointSession,
)
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.evnex.const import DOMAIN
from custom_components.evnex.models import EvnexCoordinatorData

pytest_plugins = "pytest_homeassistant_custom_component"

USER_ID = "4c8aea03-56bf-47e7-9e7a-383a00793420"
CHARGER_ID = "cp-1"
ORG_ID = "org-1"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def make_user_detail(name="Test User"):
    user = MagicMock()
    user.id = USER_ID
    user.name = name
    user.email = "user@example.com"
    user.organisations = []
    return user


def make_token_set(access_token="access-0"):
    return TokenSet(
        access_token=access_token, id_token="id-0", refresh_token="refresh-0"
    )


@pytest.fixture
def mock_auth():
    """A mocked EvnexAuth that authenticates without a challenge."""
    auth = MagicMock()
    auth.start_authentication = AsyncMock(return_value=make_token_set())
    auth.respond_to_challenge = AsyncMock(return_value=make_token_set())
    auth.tokens = make_token_set()
    return auth


@pytest.fixture
def mock_evnex_client():
    """A mocked Evnex client returned once auth succeeds."""
    client = MagicMock()
    client.get_user_detail = AsyncMock(return_value=make_user_detail())
    client.org_id = "org-1"
    return client


@pytest.fixture
def mock_evnex(mock_auth, mock_evnex_client):
    """Patch EvnexAuth and Evnex as used by the config flow.

    The returned mock is the Evnex client, with the EvnexAuth mock attached
    as `.auth` for tests that need to drive authentication behaviour (e.g.
    setting `side_effect` on `start_authentication`/`respond_to_challenge`).
    """
    mock_evnex_client.auth = mock_auth
    with (
        patch(
            "custom_components.evnex.config_flow.EvnexAuth",
            return_value=mock_auth,
        ),
        patch(
            "custom_components.evnex.config_flow.Evnex",
            return_value=mock_evnex_client,
        ),
    ):
        yield mock_evnex_client


def mfa_challenge(friendly_device_name: str | None = "your authenticator app"):
    parameters = {}
    if friendly_device_name is not None:
        parameters["FRIENDLY_DEVICE_NAME"] = friendly_device_name
    return AuthChallenge(
        name="SOFTWARE_TOKEN_MFA",
        session="opaque-session",
        username="user@example.com",
        parameters=parameters,
    )


def make_session(
    session_id: str,
    *,
    start: datetime.datetime | None,
    end: datetime.datetime | None = None,
    energy_wh: float | None = None,
    cost: float | None = None,
) -> EvnexChargePointSession:
    """Build a charging session as returned by the sessions endpoint."""
    return EvnexChargePointSession.model_validate(
        {
            "id": session_id,
            "type": "sessions",
            "attributes": {
                "connectorId": "1",
                "sessionStatus": "COMPLETED" if end else "ACTIVE",
                "startDate": start,
                "endDate": end,
                "totalPowerUsage": energy_wh,
                "totalCost": (
                    None if cost is None else {"currency": "NZD", "amount": cost}
                ),
            },
        }
    )


def make_coordinator_data(
    *,
    sessions: list[EvnexChargePointSession],
    network_status: str = "ONLINE",
    ocpp_status: str = "AVAILABLE",
) -> EvnexCoordinatorData:
    """Build one poll's worth of data for a single charger with one connector."""
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    common = {
        "createdDate": now,
        "updatedDate": now,
        "networkStatusUpdatedDate": now,
        "name": "Garage charger",
        "networkStatus": network_status,
        "ocppChargePointId": "ocpp-1",
        "serial": "serial-1",
        "maxCurrent": 32,
        "tokenRequired": False,
    }
    hardware = {"model": "E2-T2S-3P-3G", "vendor": "evnex", "firmware": "1.0"}
    brief = EvnexChargePoint.model_validate(
        {
            **common,
            "id": CHARGER_ID,
            "details": hardware,
            "needsRegistrationInformation": False,
            "location": {
                "id": "location-1",
                "name": "Home",
                "createdDate": now,
                "updatedDate": now,
                "chargePointCount": 1,
            },
        }
    )
    detail = EvnexChargePointDetail.model_validate(
        {
            **common,
            **hardware,
            "timeZone": "Pacific/Auckland",
            "profiles": {},
            "electricityCost": {
                "currency": "NZD",
                "tariffs": [],
                "tariffType": "Flat",
            },
            "connectors": [
                {
                    "connectorId": "1",
                    "evseId": "1",
                    "connectorFormat": "CABLE",
                    "connectorType": "IEC_62196_T2",
                    "powerType": "AC_1_PHASE",
                    "ocppStatus": ocpp_status,
                    "ocppCode": ocpp_status,
                    "updatedDate": now,
                    "maxVoltage": 230,
                    "maxAmperage": 32,
                    "meter": {
                        "frequency": 50,
                        "power": 0,
                        "register": 1000,
                        "updatedDate": now,
                    },
                }
            ],
        }
    )
    user = EvnexUserDetail.model_validate(
        {
            "id": USER_ID,
            "createdDate": now,
            "updatedDate": now,
            "email": "user@example.com",
            "organisations": [
                {
                    "id": ORG_ID,
                    "isDefault": True,
                    "role": 1,
                    "createdDate": now,
                    "updatedDate": now,
                    "name": "Home",
                    "slug": "home",
                    "tier": 1,
                }
            ],
        }
    )
    return EvnexCoordinatorData(
        user=user,
        charge_points_by_org={ORG_ID: [brief]},
        charge_point_brief={CHARGER_ID: brief},
        charge_point_details={CHARGER_ID: detail},
        charge_point_sessions={CHARGER_ID: sessions},
        connector_brief={(CHARGER_ID, "1"): detail.connectors[0]},
        charge_point_to_org_map={CHARGER_ID: ORG_ID},
    )


async def setup_integration(
    hass: HomeAssistant, data: EvnexCoordinatorData
) -> MockConfigEntry:
    """Set up the integration with data as the result of the first poll."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USER_ID,
        version=1,
        minor_version=4,
        data={"username": "user@example.com", "tokens": make_token_set().to_dict()},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.evnex.coordinator.EvnexCoordinator._async_update_data",
        return_value=data,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def publish_poll(
    hass: HomeAssistant, entry: MockConfigEntry, data: EvnexCoordinatorData
) -> None:
    """Publish data as the result of a later poll."""
    entry.runtime_data.coordinator.async_set_updated_data(data)
    await hass.async_block_till_done()
