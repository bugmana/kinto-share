"""Location presets, distance calculations, and station filtering."""

from __future__ import annotations

import json
import math
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Iterable

from .api import Station

EARTH_RADIUS_KM = 6371.0
DEFAULT_CUSTOM_RADIUS_KM = 1.5
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


@dataclass(frozen=True)
class AreaPreset:
    """Named geographic area preset for station filtering."""

    canonical_name: str
    lat: float
    lng: float
    default_radius_km: float | None = None
    keyword: str | None = None


AREA_PRESETS: dict[str, AreaPreset] = {
    "rasunda": AreaPreset(
        canonical_name="Råsunda",
        lat=59.3647,
        lng=17.9935,
        default_radius_km=1.2,
    ),
    "solna": AreaPreset(
        canonical_name="Solna",
        lat=59.3600,
        lng=18.0009,
        default_radius_km=None,
        keyword="solna",
    ),
    "sundbyberg": AreaPreset(
        canonical_name="Sundbyberg",
        lat=59.3613,
        lng=17.9718,
        default_radius_km=None,
        keyword="sundbyberg",
    ),
}


def normalize_text(text: str) -> str:
    """Lowercase and strip diacritics for accent-insensitive matching."""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def geocode_address(
    address: str,
    *,
    country_codes: str = "se",
    timeout: float = 10.0,
) -> tuple[float, float, str]:
    """Resolve a Swedish street address to `(lat, lng, display_name)` via Nominatim."""
    query = address.strip()
    if not query:
        raise ValueError("Address cannot be empty.")

    params = urllib.parse.urlencode(
        {
            "q": query,
            "format": "json",
            "limit": "1",
            "countrycodes": country_codes,
        }
    )
    req = urllib.request.Request(
        f"{NOMINATIM_URL}?{params}",
        headers={
            "Accept": "application/json",
            "User-Agent": "kinto-share-cli/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            results = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError(f"Failed to geocode address {address!r}: {exc}") from exc

    if not results:
        raise ValueError(f"Address not found: {address!r}")

    top = results[0]
    return float(top["lat"]), float(top["lon"]), str(top.get("display_name") or query)


def expand_location_tokens(locations: Iterable[str]) -> list[str]:
    """Split comma-separated location strings and strip empty tokens."""
    tokens: list[str] = []
    for raw in locations:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                tokens.append(cleaned)
    return tokens


def _station_searchable_text(station: Station) -> str:
    return normalize_text(
        " ".join(
            part
            for part in (
                station.name,
                station.city,
                station.address,
                station.postal_code,
            )
            if part
        )
    )


def filter_stations(
    stations: Iterable[Station],
    locations: Iterable[str] = (),
    *,
    lat: float | None = None,
    lng: float | None = None,
    radius_km: float | None = None,
) -> list[tuple[Station, float | None]]:
    """Filter stations by presets, substring queries, and/or explicit coordinates.

    Returns deduplicated `(station, distance_km)` pairs. When distances are present,
    results are sorted by ascending distance (then station name); otherwise by name.
    """
    if (lat is None) != (lng is None):
        raise ValueError("Both --lat and --lng must be provided together.")
    if radius_km is not None and radius_km <= 0:
        raise ValueError("--radius-km must be greater than 0.")

    station_list = list(stations)
    tokens = expand_location_tokens(locations)

    matched: dict[str, tuple[Station, float | None]] = {}

    def record_match(station: Station, dist: float | None) -> None:
        existing = matched.get(station.id)
        if existing is None:
            matched[station.id] = (station, dist)
            return
        prev_station, prev_dist = existing
        if dist is not None and (prev_dist is None or dist < prev_dist):
            matched[station.id] = (prev_station, dist)

    # Explicit coordinate radius search
    if lat is not None and lng is not None:
        effective_radius = radius_km if radius_km is not None else DEFAULT_CUSTOM_RADIUS_KM
        for st in station_list:
            if st.lat is None or st.lng is None:
                continue
            dist = haversine_km(lat, lng, st.lat, st.lng)
            if dist <= effective_radius:
                record_match(st, dist)

    # Named presets & substring queries
    for token in tokens:
        norm = normalize_text(token)
        preset = AREA_PRESETS.get(norm)
        if preset is not None:
            use_radius = radius_km if radius_km is not None else preset.default_radius_km
            if use_radius is not None:
                for st in station_list:
                    if st.lat is None or st.lng is None:
                        continue
                    dist = haversine_km(preset.lat, preset.lng, st.lat, st.lng)
                    if dist <= use_radius:
                        record_match(st, dist)
            elif preset.keyword:
                for st in station_list:
                    if preset.keyword in _station_searchable_text(st):
                        dist = (
                            haversine_km(preset.lat, preset.lng, st.lat, st.lng)
                            if st.lat is not None and st.lng is not None
                            else None
                        )
                        record_match(st, dist)
        else:
            for st in station_list:
                if norm in _station_searchable_text(st):
                    record_match(st, None)

    results = list(matched.values())
    has_any_distance = any(dist is not None for _, dist in results)
    if has_any_distance:
        results.sort(key=lambda item: (item[1] is None, item[1] or 0.0, item[0].name.lower()))
    else:
        results.sort(key=lambda item: item[0].name.lower())
    return results
