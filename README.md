# kinto-share

![kinto-share](assets/banner.svg)

Search available [KINTO Share](https://www.kinto-mobility.se/kinto-share/boka-bil/) cars across multiple Swedish stations at once for a given date/time window. Uses only Python 3.9+ standard library.

## Usage

```bash
# Search around Råsunda for 6 days
python3 search_cars.py -l råsunda --start "2026-12-24 09:00" --days 6

# Search within 7 km of an address for pet-allowed cars and estimate total for 950 km
python3 search_cars.py \
  --address "Råsundavägen 100, Solna" \
  --radius-km 7 \
  --start "2026-12-24 09:00" \
  --days 6 \
  --pets \
  --km 950

# Search all Solna stations, excluding compact cars and cargo vans
python3 search_cars.py \
  -l solna \
  --start "2026-12-23 09:00" \
  --end "2026-12-30 09:00" \
  --exclude-vehicle yaris,proace

# List matched stations or output JSON
python3 search_cars.py -l råsunda --list-stations
python3 search_cars.py -l råsunda --start "2026-12-24 09:00" --days 6 --json
```

Run `python3 search_cars.py --help` for all flags, and `python3 -m unittest discover -s tests` for tests.
