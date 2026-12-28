[![Validation with hassfest](https://github.com/hardbyte/ha-evnex/actions/workflows/combined.yaml/badge.svg)](https://github.com/hardbyte/ha-evnex/actions/workflows/combined.yaml)

# Evnex for Home Assistant

A cloud-polling Home Assistant component to expose Evnex Charger information.

Adds a device for the Evnex cloud account, as well as any chargers you have access to. Each charger exposes a switch to control starting and pausing of charging.


## Install

Available as an integration in HACS.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=hardbyte&repository=ha-evnex&category=integration)


## Sensors

Each charger device exposes:

- Network status
- Charger status
- Connector status for each connector
- Metered Power/Voltage and Frequency for each metered connection
- Current session information

## Actions

### `evnex.set_load_profile`

Sets a daily current profile on the charger: a list of periods, each with a start time and a current limit in amps. The
charger stores the profile, so a planned stop should still happen if it loses its connection to the cloud.

> [!IMPORTANT]
> Evnex accepts these profiles, but nobody has yet confirmed that a charger follows one at the expected times. Check the
> timing on your own charger before relying on it. "Charge now" overrides a 0 A limit.

```yaml
action: evnex.set_load_profile
data:
  device_id: <your charger's device id>
  periods:
    - start: 0         # midnight: 0 A
      limit: 0
    - start: "14:10"   # 14:10: up to 25 A
      limit: 25
    - start: "15:40"   # 15:40: back to 0 A
      limit: 0
```

- `start` is seconds after midnight, or `"HH:MM"` / `"HH:MM:SS"`. The first period must start at 0, and starts must
  increase. Keep the quotes around times: YAML reads an unquoted `14:10` as the number 850, which is 00:14:10.
- `limit` must be between 0 and the charger's maximum current.
- The profile repeats daily. Setting the maximum current number directly replaces it with a flat limit.
- The times are in the charger's own time zone, the `timeZone` Evnex reports for the charge point. The reply to the
  write also carries a `timezone`, which can differ: for a charger in Melbourne it said Pacific/Auckland, but profiles
  built in that zone did not take effect at the expected times. Called with `response_variable`, the action returns the
  accepted periods and the charger's zone.
- The maximum current number follows the profile, and shows it in its `load_profile`, `load_profile_timezone` and
  `next_change` attributes.

## Screenshot

![EV Charger dashboard in Home Assistant](.github/sensors.png)

## Development

Uses https://github.com/hardbyte/python-evnex

