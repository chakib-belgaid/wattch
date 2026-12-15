# wattch-carbon-ember

A `wattch-convert` plugin: joules → gCO2e / kgCO2e using a country's **yearly
average lifecycle carbon intensity of electricity generation** from
[Ember](https://ember-energy.org/data/yearly-electricity-data/), as republished
by [Our World in Data](https://github.com/owid/energy-data). Works offline.

```bash
pip install wattch-carbon-ember
wattch-convert 5400 --to gCO2e --converter carbon-ember --opt country=FRA
wattch-convert 5400 --to gCO2e --converter carbon-ember --opt country=FRA --opt year=2024 --json
```

Options: `country` (ISO 3166-1 alpha-3, required), `year` (default: latest
year available for that country; a missing year is an error, never
interpolated).

## What the number is, and is not

It is: measured energy × a national yearly average grid intensity
(location-based).

It is not: the emissions at the hour you measured, marginal emissions,
anything outside the measured energy boundary (PUE, other components,
embodied hardware), or a value with an uncertainty interval. Every
conversion record lists these limitations next to the value.

## Data and auditability

- `wattch_carbon_ember/data/ember_yearly_carbon_intensity.csv`: values copied
  verbatim from `owid-energy-data.csv`, column `carbon_intensity_elec`.
- `..._provenance.json`: upstream commit, upstream file SHA-256, licence,
  citation, row count and the table's own SHA-256. The plugin refuses to run
  if the table does not match that hash.
- `scripts/build_ember_table.py` rebuilds the table from the pinned upstream
  file and refuses any file whose hash differs.

## Licence

Code: Apache-2.0. Bundled data: CC BY 4.0. Credit: *Ember (2026); Our World
in Data energy-data, processed by Our World in Data.*
