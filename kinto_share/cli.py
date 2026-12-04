"""Command-line interface for multi-location KINTO Share availability search."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from .api import (
    AvailableVehicle,
    KintoApiError,
    Station,
    fetch_station_availability,
    fetch_stations,
)
from .datetime_utils import DateRange, parse_date_range
from .locations import (
    AREA_PRESETS,
    expand_location_tokens,
    filter_stations,
    geocode_address,
    normalize_text,
)

# KINTO Share allows pets in Toyota Corolla T/S and Toyota Corolla Cross.
PET_ALLOWED_MODEL_KEYWORDS = ("corolla",)
DEFAULT_KM_RATE_SEK = 2.0


@dataclass(frozen=True)
class StationAvailability:
    """Availability lookup result for a single station."""

    station: Station
    distance_km: float | None
    vehicles: tuple[AvailableVehicle, ...]
    error: str | None = None

    def to_dict(self, *, estimated_km: float | None = None) -> dict[str, Any]:
        vehicles_out = []
        for v in self.vehicles:
            item = v.to_dict()
            if estimated_km is not None:
                total = compute_trip_total(v, estimated_km)
                item["estimated_trip_total"] = round(total, 2) if total is not None else None
            vehicles_out.append(item)

        return {
            "station": self.station.to_dict(),
            "distance_km": round(self.distance_km, 2) if self.distance_km is not None else None,
            "available_vehicles": vehicles_out,
            "error": self.error,
        }


def compute_trip_total(vehicle: AvailableVehicle, estimated_km: float) -> float | None:
    """Compute estimated total price (base + mileage) for a vehicle."""
    if vehicle.price_amount is None:
        return None
    rate = (
        vehicle.distance_overage_rate
        if vehicle.distance_overage_rate is not None
        else DEFAULT_KM_RATE_SEK
    )
    return vehicle.price_amount + (estimated_km * rate)


def format_sek(amount: float) -> str:
    """Format a SEK amount using Swedish thousands spacing and comma decimals."""
    formatted = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return f"{formatted} kr"


def vehicle_matches_filters(
    name: str,
    *,
    include_filter: str | None = None,
    exclude_filters: Sequence[str] = (),
    pets_only: bool = False,
) -> bool:
    """Check whether a vehicle model name satisfies include, exclude, and pet filters."""
    norm = normalize_text(name)
    if include_filter and normalize_text(include_filter) not in norm:
        return False
    for excluded in exclude_filters:
        if normalize_text(excluded) in norm:
            return False
    if pets_only and not any(kw in norm for kw in PET_ALLOWED_MODEL_KEYWORDS):
        return False
    return True


def prefilter_stations_by_fleet(
    matched_stations: Sequence[tuple[Station, float | None]],
    *,
    include_filter: str | None = None,
    exclude_filters: Sequence[str] = (),
    pets_only: bool = False,
) -> list[tuple[Station, float | None]]:
    """Skip stations whose listed fleet cannot match the requested vehicle filters.

    Stations without fleet metadata (`station_vehicle_types` empty) are kept so we
    never silently drop a station due to incomplete station metadata.
    """
    if not include_filter and not exclude_filters and not pets_only:
        return list(matched_stations)

    kept: list[tuple[Station, float | None]] = []
    for station, dist in matched_stations:
        if not station.station_vehicle_types:
            kept.append((station, dist))
            continue
        if any(
            vehicle_matches_filters(
                v_name,
                include_filter=include_filter,
                exclude_filters=exclude_filters,
                pets_only=pets_only,
            )
            for v_name in station.station_vehicle_types
        ):
            kept.append((station, dist))
    return kept


def _expand_tokens(values: Iterable[str] | None) -> list[str]:
    if not values:
        return []
    return expand_location_tokens(values)


def build_parser() -> argparse.ArgumentParser:
    preset_list = ", ".join(sorted(p.canonical_name.lower() for p in AREA_PRESETS.values()))
    parser = argparse.ArgumentParser(
        prog="search_cars.py",
        description=(
            "Search available KINTO Share cars across multiple stations for a date/time window. "
            f"Built-in area presets: {preset_list}."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 search_cars.py -l råsunda --start '2026-12-24 09:00' --days 6\n"
            "  python3 search_cars.py --address 'Råsundavägen 100, Solna' --radius-km 7 --start '2026-12-24 09:00' --days 6 --pets --km 950\n"
            "  python3 search_cars.py -l solna --start '2026-12-23 09:00' --end '2026-12-30 09:00' --exclude-vehicle yaris,proace\n"
            "  python3 search_cars.py -l råsunda --list-stations\n"
        ),
    )
    parser.add_argument(
        "--start",
        help=(
            "Start date/time in Europe/Stockholm (e.g. '2026-12-24 09:00' or '2026-12-24' for 09:00). "
            "Required unless --list-stations is set."
        ),
    )
    parser.add_argument(
        "--end",
        help=(
            "End date/time in Europe/Stockholm (e.g. '2026-12-30 09:00' or '2026-12-30' for 18:00). "
            "Alternative to --days / --hours."
        ),
    )
    parser.add_argument(
        "--days",
        type=float,
        default=None,
        help="Rental duration in days (alternative to --end; e.g. --days 6 for 144 h, --days 7 for 168 h).",
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=None,
        help="Rental duration in hours (can be combined with --days; alternative to --end).",
    )
    parser.add_argument(
        "-l",
        "--location",
        action="append",
        help=(
            "Area preset (råsunda, solna, sundbyberg) or station/address substring. "
            "Repeatable or comma-separated. Defaults to 'solna' if no address/coordinates are given."
        ),
    )
    parser.add_argument(
        "--address",
        default=None,
        help="Street address in Sweden to geocode as the search center (used with --radius-km, default 1.5 km).",
    )
    parser.add_argument(
        "--radius-km",
        type=float,
        default=None,
        help="Search radius in km (overrides preset default; e.g. råsunda defaults to 1.2 km).",
    )
    parser.add_argument("--lat", type=float, default=None, help="Custom search center latitude (WGS84).")
    parser.add_argument("--lng", type=float, default=None, help="Custom search center longitude (WGS84).")
    parser.add_argument(
        "--vehicle",
        default=None,
        help="Include only vehicle models matching this substring (e.g. 'corolla', 'rav4').",
    )
    parser.add_argument(
        "--exclude-vehicle",
        action="append",
        help="Exclude vehicle models matching these substrings (repeatable or comma-separated, e.g. 'yaris,proace').",
    )
    parser.add_argument(
        "--pets",
        "--dog-friendly",
        action="store_true",
        dest="pets",
        help="Only show KINTO Share pet-allowed models (Toyota Corolla T/S and Corolla Cross).",
    )
    parser.add_argument(
        "--km",
        type=float,
        default=None,
        help="Estimated driving distance in km to calculate all-in trip totals (base + mileage, fuel included).",
    )
    parser.add_argument(
        "--mode",
        choices=("PERSONAL", "BUSINESS"),
        default="PERSONAL",
        type=str.upper,
        help="Rental pricing mode (default: PERSONAL).",
    )
    parser.add_argument(
        "--show-empty",
        action="store_true",
        help="Also display matched stations that have 0 available cars.",
    )
    parser.add_argument(
        "--list-stations",
        action="store_true",
        help="List matching stations and exit without checking availability.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output results as structured JSON.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=5,
        help="Maximum concurrent availability requests (default: 5).",
    )
    return parser


def query_availability(
    matched_stations: Sequence[tuple[Station, float | None]],
    date_range: DateRange,
    *,
    rental_mode: str = "PERSONAL",
    vehicle_filter: str | None = None,
    exclude_vehicles: Sequence[str] = (),
    pets_only: bool = False,
    workers: int = 5,
    fetcher: Callable[..., list[AvailableVehicle]] = fetch_station_availability,
) -> list[StationAvailability]:
    """Query availability for matched stations in parallel, preserving station order."""
    if not matched_stations:
        return []

    max_workers = max(1, min(workers, len(matched_stations)))

    def _check(station: Station, dist: float | None) -> StationAvailability:
        try:
            vehicles = fetcher(
                station.id,
                date_range.start,
                date_range.end,
                rental_mode=rental_mode,
            )
            vehicles = [
                v
                for v in vehicles
                if vehicle_matches_filters(
                    v.name,
                    include_filter=vehicle_filter,
                    exclude_filters=exclude_vehicles,
                    pets_only=pets_only,
                )
            ]
            vehicles.sort(
                key=lambda v: (
                    v.price_amount is None,
                    v.price_amount if v.price_amount is not None else 0.0,
                    v.name.lower(),
                )
            )
            return StationAvailability(
                station=station,
                distance_km=dist,
                vehicles=tuple(vehicles),
            )
        except Exception as exc:  # noqa: BLE001
            return StationAvailability(
                station=station,
                distance_km=dist,
                vehicles=(),
                error=str(exc),
            )

    results: list[StationAvailability | None] = [None] * len(matched_stations)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_idx = {
            executor.submit(_check, station, dist): idx
            for idx, (station, dist) in enumerate(matched_stations)
        }
        for future in concurrent.futures.as_completed(future_to_idx):
            idx = future_to_idx[future]
            results[idx] = future.result()

    return [r for r in results if r is not None]


def _format_drive(vehicle: AvailableVehicle) -> str:
    parts = [p for p in (vehicle.motor_type, vehicle.transmission_type) if p]
    return " / ".join(p.capitalize() for p in parts) if parts else "-"


def format_stations_text(matched_stations: Sequence[tuple[Station, float | None]]) -> str:
    if not matched_stations:
        return "No KINTO Share stations matched your location filter."

    lines = [f"Matched {len(matched_stations)} KINTO Share station(s):", ""]
    for station, dist in matched_stations:
        dist_str = f" ({dist:.2f} km)" if dist is not None else ""
        lines.append(f"- {station.name}{dist_str}")
        if station.address:
            lines.append(f"  Address:  {station.address}")
        cars = ", ".join(station.station_vehicle_types) if station.station_vehicle_types else "unknown"
        lines.append(f"  Fleet:    {station.inventory} car(s) [{cars}]")
    return "\n".join(lines)


def format_availability_text(
    results: Sequence[StationAvailability],
    date_range: DateRange,
    *,
    locations_label: str,
    rental_mode: str,
    vehicle_filter: str | None = None,
    exclude_vehicles: Sequence[str] = (),
    pets_only: bool = False,
    estimated_km: float | None = None,
    show_empty: bool = False,
) -> str:
    lines = [
        f"KINTO Share Availability ({rental_mode})",
        f"Window:    {date_range.format_local()} ({date_range.duration_hours:g} h)",
        f"Locations: {locations_label}",
    ]
    filter_parts: list[str] = []
    if vehicle_filter:
        filter_parts.append(f"include='{vehicle_filter}'")
    if exclude_vehicles:
        filter_parts.append(f"exclude={','.join(exclude_vehicles)}")
    if pets_only:
        filter_parts.append("pets-allowed")
    if filter_parts:
        lines.append(f"Filters:   {'; '.join(filter_parts)}")
    if estimated_km is not None:
        lines.append(f"Distance:  {estimated_km:g} km (used for Est. Total)")
    lines.append("")

    stations_with_cars = [r for r in results if r.vehicles]
    errors = [r for r in results if r.error]

    displayed = [r for r in results if r.vehicles or r.error or show_empty]
    if not displayed:
        lines.append("No available cars found at the matched stations for this time window.")
    else:
        for res in displayed:
            dist_str = f" ({res.distance_km:.2f} km)" if res.distance_km is not None else ""
            addr_str = f" — {res.station.address}" if res.station.address else ""
            lines.append(f"{res.station.name}{dist_str}{addr_str}")
            if res.error:
                lines.append(f"  [ERROR] {res.error}")
            elif not res.vehicles:
                lines.append("  No available cars")
            else:
                name_w = max(len("Model"), *(len(v.name) for v in res.vehicles))
                drive_vals = [_format_drive(v) for v in res.vehicles]
                drive_w = max(len("Drivetrain"), *(len(d) for d in drive_vals))
                price_w = max(len("Base Price"), *(len(v.price_display) for v in res.vehicles))

                if estimated_km is not None:
                    totals = [
                        format_sek(t) if (t := compute_trip_total(v, estimated_km)) is not None else "-"
                        for v in res.vehicles
                    ]
                    total_hdr = f"Est. Total ({estimated_km:g} km)"
                    total_w = max(len(total_hdr), *(len(t) for t in totals))
                    lines.append(
                        f"  {'Model':<{name_w}}  {'Seats':>5}  {'Drivetrain':<{drive_w}}  "
                        f"{'Base Price':>{price_w}}  {total_hdr:>{total_w}}"
                    )
                    lines.append(
                        f"  {'-' * name_w}  {'-' * 5}  {'-' * drive_w}  {'-' * price_w}  {'-' * total_w}"
                    )
                    for v, drive, total_str in zip(res.vehicles, drive_vals, totals):
                        seats = str(v.max_passengers) if v.max_passengers is not None else "-"
                        lines.append(
                            f"  {v.name:<{name_w}}  {seats:>5}  {drive:<{drive_w}}  "
                            f"{v.price_display:>{price_w}}  {total_str:>{total_w}}"
                        )
                else:
                    lines.append(
                        f"  {'Model':<{name_w}}  {'Seats':>5}  {'Drivetrain':<{drive_w}}  {'Base Price':>{price_w}}"
                    )
                    lines.append(
                        f"  {'-' * name_w}  {'-' * 5}  {'-' * drive_w}  {'-' * price_w}"
                    )
                    for v, drive in zip(res.vehicles, drive_vals):
                        seats = str(v.max_passengers) if v.max_passengers is not None else "-"
                        lines.append(
                            f"  {v.name:<{name_w}}  {seats:>5}  {drive:<{drive_w}}  {v.price_display:>{price_w}}"
                        )
            lines.append("")

    total_options = sum(len(r.vehicles) for r in stations_with_cars)
    summary = (
        f"Summary: {total_options} available vehicle option(s) across "
        f"{len(stations_with_cars)} of {len(results)} station(s)"
    )
    if errors:
        summary += f" ({len(errors)} error(s))"
    lines.append(summary)
    return "\n".join(lines)


def _describe_locations(
    locations: Sequence[str],
    address_label: str | None,
    lat: float | None,
    lng: float | None,
    radius_km: float | None,
) -> str:
    parts: list[str] = list(locations)
    if address_label:
        parts.append(address_label)
    elif lat is not None and lng is not None:
        parts.append(f"coords({lat:.4f}, {lng:.4f})")
    label = ", ".join(parts) if parts else "solna"
    if radius_km is not None:
        label += f" [radius {radius_km:g} km]"
    return label


def main(
    argv: Sequence[str] | None = None,
    *,
    station_fetcher: Callable[..., list[Station]] = fetch_stations,
    availability_fetcher: Callable[..., list[AvailableVehicle]] = fetch_station_availability,
    address_geocoder: Callable[[str], tuple[float, float, str]] = geocode_address,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.workers < 1:
        parser.error("--workers must be at least 1.")
    if args.km is not None and args.km < 0:
        parser.error("--km must be 0 or greater.")
    if args.address and (args.lat is not None or args.lng is not None):
        parser.error("Specify either --address or --lat/--lng, not both.")

    lat, lng = args.lat, args.lng
    address_label: str | None = None
    if args.address:
        try:
            lat, lng, _ = address_geocoder(args.address)
            address_label = args.address.strip()
        except (ValueError, RuntimeError) as exc:
            print(f"Error resolving address: {exc}", file=sys.stderr)
            return 1

    has_geo_center = lat is not None and lng is not None
    locations = args.location or ([] if has_geo_center else ["solna"])
    exclude_vehicles = _expand_tokens(args.exclude_vehicle)

    date_range: DateRange | None = None
    if not args.list_stations:
        if not args.start:
            parser.error("--start is required unless --list-stations is set.")
        try:
            date_range = parse_date_range(
                args.start,
                args.end,
                days=args.days,
                hours=args.hours,
            )
        except ValueError as exc:
            parser.error(str(exc))

    try:
        all_stations = station_fetcher()
    except KintoApiError as exc:
        print(f"Error fetching stations: {exc}", file=sys.stderr)
        return 1

    try:
        matched = filter_stations(
            all_stations,
            locations,
            lat=lat,
            lng=lng,
            radius_km=args.radius_km,
        )
    except ValueError as exc:
        parser.error(str(exc))

    matched = prefilter_stations_by_fleet(
        matched,
        include_filter=args.vehicle,
        exclude_filters=exclude_vehicles,
        pets_only=args.pets,
    )

    if args.list_stations:
        if args.as_json:
            payload = {
                "locations": locations,
                "address": address_label,
                "count": len(matched),
                "stations": [
                    {
                        **st.to_dict(),
                        "distance_km": round(dist, 2) if dist is not None else None,
                    }
                    for st, dist in matched
                ],
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_stations_text(matched))
        return 0

    assert date_range is not None
    if not matched:
        if args.as_json:
            print(
                json.dumps(
                    {
                        "query": {
                            "start": date_range.start.isoformat(),
                            "end": date_range.end.isoformat(),
                            "locations": locations,
                            "address": address_label,
                            "rental_mode": args.mode,
                            "vehicle_filter": args.vehicle,
                            "exclude_vehicles": exclude_vehicles,
                            "pets_only": args.pets,
                            "estimated_km": args.km,
                        },
                        "summary": {
                            "stations_checked": 0,
                            "stations_with_availability": 0,
                            "total_available_options": 0,
                            "errors": 0,
                        },
                        "results": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print("No KINTO Share stations matched your location/vehicle filter.", file=sys.stderr)
        return 1

    results = query_availability(
        matched,
        date_range,
        rental_mode=args.mode,
        vehicle_filter=args.vehicle,
        exclude_vehicles=exclude_vehicles,
        pets_only=args.pets,
        workers=args.workers,
        fetcher=availability_fetcher,
    )

    if args.as_json:
        visible = [r for r in results if r.vehicles or r.error or args.show_empty]
        payload = {
            "query": {
                "start": date_range.start.isoformat(),
                "end": date_range.end.isoformat(),
                "duration_hours": round(date_range.duration_hours, 2),
                "locations": locations,
                "address": address_label,
                "radius_km": args.radius_km,
                "rental_mode": args.mode,
                "vehicle_filter": args.vehicle,
                "exclude_vehicles": exclude_vehicles,
                "pets_only": args.pets,
                "estimated_km": args.km,
            },
            "summary": {
                "stations_checked": len(results),
                "stations_with_availability": sum(1 for r in results if r.vehicles),
                "total_available_options": sum(len(r.vehicles) for r in results),
                "errors": sum(1 for r in results if r.error),
            },
            "results": [r.to_dict(estimated_km=args.km) for r in visible],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            format_availability_text(
                results,
                date_range,
                locations_label=_describe_locations(locations, address_label, lat, lng, args.radius_km),
                rental_mode=args.mode,
                vehicle_filter=args.vehicle,
                exclude_vehicles=exclude_vehicles,
                pets_only=args.pets,
                estimated_km=args.km,
                show_empty=args.show_empty,
            )
        )
    return 0
