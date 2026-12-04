# kinto-share

![kinto-share — multi-station Christmas car search](assets/banner.svg)

CLI for checking [KINTO Share](https://www.kinto-mobility.se/kinto-share/boka-bil/) car availability across multiple Swedish stations at once for a given date/time range.

The KINTO Share website requires picking a single station before entering dates. This tool queries KINTO's public station and availability endpoints directly so you can search an area, street address, or set of stations in one command.

## Requirements

- Python 3.9+ (uses only the standard library; no external packages required)

## Usage

Check stations around Råsunda for 6 days:

```bash
python3 search_cars.py \
  --location råsunda \
  --start "2026-12-24 09:00" \
  --days 6
```

Search within 7 km of a street address for pet-allowed cars (Corolla T/S and Corolla Cross) and estimate total cost for a 950 km trip:

```bash
python3 search_cars.py \
  --address "Råsundavägen 100, Solna" \
  --radius-km 7 \
  --start "2026-12-24 09:00" \
  --days 6 \
  --pets \
  --km 950
```

Search all Solna stations with explicit start/end timestamps, excluding compact cars and cargo vans:

```bash
python3 search_cars.py \
  --location solna \
  --start "2026-12-23 09:00" \
  --end "2026-12-30 09:00" \
  --exclude-vehicle yaris,proace
```

List matching stations without querying availability:

```bash
python3 search_cars.py --location råsunda --list-stations
```

Output JSON for scripting:

```bash
python3 search_cars.py \
  --location råsunda \
  --start "2026-12-24 09:00" \
  --days 6 \
  --json
```

## Options

| Flag | Description |
| --- | --- |
| `--start` | Start date or datetime in `Europe/Stockholm` (`YYYY-MM-DD`, `YYYY-MM-DD HH:MM`, or ISO-8601). Date-only defaults to `09:00`. |
| `--end` | End date or datetime (date-only defaults to `18:00`). Alternative to `--days` / `--hours`. |
| `--days`, `--hours` | Rental duration from `--start` (e.g. `--days 6` for 144 h, `--days 7` for 168 h). |
| `-l`, `--location` | Built-in preset (`råsunda`, `solna`, `sundbyberg`) or station/address substring. Repeatable or comma-separated. Defaults to `solna` if no `--address` or `--lat`/`--lng` is given. |
| `--address` | Swedish street address geocoded via OpenStreetMap Nominatim as the search center. |
| `--lat`, `--lng` | Explicit WGS84 search center coordinates. |
| `--radius-km` | Search radius in km (defaults: `1.2` for `råsunda`, `1.5` for `--address` or `--lat`/`--lng`). |
| `--vehicle` | Only include models matching this substring (e.g. `corolla`, `rav4`). |
| `--exclude-vehicle` | Exclude models matching substrings (repeatable or comma-separated, e.g. `yaris,proace`). |
| `--pets`, `--dog-friendly` | Filter to KINTO Share pet-allowed models (`Toyota Corolla T/S` and `Toyota Corolla Cross`). |
| `--km` | Estimated distance in km; adds an `Est. Total` column (`base + km * rate`, fuel included). |
| `--mode` | Pricing mode: `PERSONAL` (default) or `BUSINESS`. |
| `--show-empty` | Include matched stations with no available cars. |
| `--list-stations` | Print matching stations and exit. |
| `--json` | Print JSON output. |
| `--workers` | Concurrent availability requests (default: `5`). |

## Notes

- **Pricing:** KINTO's public availability endpoint quotes standard `PERSONAL` (Light membership) base rates plus the per-km rate (fuel included). Add-ons such as excess reduction (*självriskeliminering*) are not included.
- **Rate limits:** KINTO enforces a per-minute rate limit (~120 requests/min) on availability lookups. When searching wide radii, use `--vehicle`, `--exclude-vehicle`, or `--pets` so stations without matching fleet models are skipped before querying availability.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
