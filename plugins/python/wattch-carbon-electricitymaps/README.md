# wattch-carbon-electricitymaps

A `wattch-convert` plugin: joules → gCO2e / kgCO2e using the carbon intensity
that the [Electricity Maps](https://www.electricitymaps.com/) API reports for
a zone. **Requires your own API key.**

```bash
pip install wattch-carbon-electricitymaps
export ELECTRICITYMAPS_API_KEY=...        # never passed as an option, never recorded
wattch-convert 5400 --to gCO2e --converter carbon-electricitymaps --opt zone=FR
wattch-convert 5400 --to gCO2e --converter carbon-electricitymaps --opt zone=FR \
  --opt datetime=2026-12-01T09:30:00Z --json
```

Options: `zone` (required), `datetime` (ISO 8601 time of the measurement; uses
`/carbon-intensity/past`, which your plan may not include), `emission_factor_type`
(`lifecycle` or `direct`), `base_url`.

## Terms

Wattch does not ship or redistribute Electricity Maps data. Each request is
made with your key, under your Electricity Maps account's terms. The free tier
is limited to non-commercial use; check that your use fits before relying on
it. Being an open-source project does not by itself qualify a use as
non-commercial.

## What the record contains

The conversion record keeps the request URL (without the key), the verbatim
JSON response and its SHA-256, the time it was fetched, and Electricity Maps'
own `isEstimated` / `estimationMethod` flags. Without `datetime`, the record
states that the value is the latest one at fetch time, not necessarily the
intensity during your measurement.

It is not marginal emissions, and it covers only the measured energy boundary.

## Licence

Apache-2.0. No code from `electricitymaps-contrib` (AGPL-3.0) is used.
