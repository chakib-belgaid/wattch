---
title: Converting energy (units and carbon)
sidebar_label: Converting energy
description: Convert a measured energy value into Wh, kWh or gCO2e with wattch-convert, where every result lists its factors, sources, licences and limitations.
---

`wattch-convert` turns an energy value you have already measured, in joules, into another unit. It is part of the reporting layer. It never runs in, or talks to, a Wattch daemon, and nothing it computes is written back into a run artifact.

Every result is a conversion record. It states the converter and version, each number used and where it came from, the assumptions, and what the result does **not** claim.

The code is in [`clients/python/pywattch/convert/`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/convert/) and [`plugins/python/`](https://github.com/chakib-belgaid/wattch/blob/main/plugins/python/).

## Converters

| Converter | Package | Output | Kind |
|---|---|---|---|
| `units` | built into `pywattch` | J, kJ, MJ, Wh, kWh, MWh, mJ, uJ | `EXACT`: definitional constants only |
| `carbon-ember` | `wattch-carbon-ember` | gCO2e, kgCO2e | `ESTIMATE`: Ember yearly country average, bundled, offline |
| `carbon-electricitymaps` | `wattch-carbon-electricitymaps` | gCO2e, kgCO2e | `ESTIMATE`: Electricity Maps API, your own key |

```bash
wattch-convert --list
wattch-convert 5400 --to Wh
wattch-convert 5400 --to gCO2e --converter carbon-ember --opt country=FRA --label "package-0, run demo"
```

## Rules the converters keep

- **No silent choice.** If two installed converters produce the requested unit, `wattch-convert` stops and asks for `--converter`, because they can give different numbers for the same energy.
- **No ignored options.** An option the converter does not accept is an error, so a typo such as `contry=FRA` cannot be dropped silently.
- **No gap filling.** A missing country or year is an error. No value is interpolated or borrowed from a neighbouring year.
- **Estimates say so.** Carbon results have `kind: ESTIMATE`, and their limitations are printed next to the value.
- **Secrets stay out.** The Electricity Maps key is read from `ELECTRICITYMAPS_API_KEY`. It is not an option and is never written into a record.

## Location

Location is declared by the user, either with `--opt` or a JSON file keyed by converter name:

```json
{
  "carbon-ember": {"country": "FRA"},
  "carbon-electricitymaps": {"zone": "FR"}
}
```

```bash
wattch-convert 5400 --to gCO2e --converter carbon-ember --config convert.json --json
```

Wattch does not guess the location from an IP address. A guessed location could not be audited afterwards.

## What a carbon number does not mean

A carbon conversion multiplies the energy you measured by a grid carbon intensity. It does not cover:

- **Other times.** The Ember factor is a yearly national average, and an Electricity Maps "latest" value was fetched at one moment. Neither is necessarily the intensity during your run.
- **Marginal emissions.** It does not estimate what a change in consumption adds to or removes from the grid.
- **Anything outside the measurement.** Whatever the input energy excludes (other components, power-supply losses, cooling/PUE, network, embodied hardware) is excluded here too.
- **Uncertainty.** Neither source publishes an uncertainty interval with these values, and none is estimated.

## Data sources and terms

**Ember (bundled).** The table is copied verbatim from Our World in Data's `energy-data` repository at a pinned commit (column `carbon_intensity_elec`, sourced from Ember), under CC BY 4.0. A provenance file records the upstream commit and SHA-256 values. The plugin refuses to run if the table has been modified. `scripts/build_ember_table.py` rebuilds it.

**Electricity Maps (your key).** Wattch does not redistribute Electricity Maps data. Each request uses your key, under your account's terms. The free tier is limited to non-commercial use. The plugin calls the HTTP API only and uses no code from the AGPL-3.0 `electricitymaps-contrib` repository. The record keeps the verbatim response and its SHA-256, so the factor can be re-checked without calling the API again. This plugin has been tested against recorded responses only, not against the live API.

## Writing a converter plugin

A converter is any object with `name`, `version`, `output_units()`, `option_names()` and `convert(energy_j, to_unit, options) -> Conversion`. Register it under the `wattch.converters` entry-point group with the entry-point name equal to `name`:

```toml
[project.entry-points."wattch.converters"]
my-converter = "my_package:MyConverter"
```
