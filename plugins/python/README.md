# Wattch converter plugins (Python)

Reporting-layer plugins for `pywattch.convert`. They turn an energy value you
already measured (joules) into another unit, and every result records how:
each factor, its source, its licence and what the number does **not** claim.

They never run in, or talk to, a Wattch daemon. `wattch-powerd` stays raw.

| Package | Converter name | Output | Data | Network |
|---|---|---|---|---|
| (built into `pywattch`) | `units` | J, kJ, MJ, Wh, kWh, MWh, mJ, uJ | definitions only | none |
| `wattch-carbon-ember` | `carbon-ember` | gCO2e, kgCO2e | Ember yearly country averages, bundled (CC BY 4.0) | none |
| `wattch-carbon-electricitymaps` | `carbon-electricitymaps` | gCO2e, kgCO2e | Electricity Maps API, your own key | yes |

Plugins register under the `wattch.converters` entry-point group. When more
than one installed converter produces the unit you ask for, `wattch-convert`
refuses to pick and asks you to pass `--converter`.

## Development

```bash
python3 -m venv clients/python/.venv
clients/python/.venv/bin/pip install -e clients/python -e plugins/python/wattch-carbon-ember -e plugins/python/wattch-carbon-electricitymaps pytest
just test-plugins
```
