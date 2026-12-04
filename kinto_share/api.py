"""HTTP client and data models for KINTO Share's public booking API."""

from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

API_BASE_URL = "https://api.kinto.services/client"
DEFAULT_TIMEOUT = 15.0
DEFAULT_MARKET_ID = "1"
DEFAULT_EXCLUDE_TAG = "Lease"


class KintoApiError(RuntimeError):
    """Raised when a KINTO Share API request fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Station:
    """A KINTO Share station."""

    id: str
    name: str
    city: str
    address: str
    postal_code: str
    lat: float | None
    lng: float | None
    inventory: int
    is_enabled: bool
    description_url: str | None = None
    station_vehicle_types: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AvailableVehicle:
    """An available vehicle type returned for a station and date range."""

    id: str
    name: str
    max_passengers: int | None
    motor_type: str | None
    transmission_type: str | None
    price_amount: float | None
    price_display: str
    currency: str
    distance_overage_rate: float | None = None
    service_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _decode_response_body(raw: bytes, content_encoding: str | None) -> Any:
    if (content_encoding and "gzip" in content_encoding.lower()) or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def _get_json(
    path: str,
    params: dict[str, str] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = 2,
    base_url: str = API_BASE_URL,
) -> dict[str, Any]:
    """Perform a GET request against the KINTO API and decode JSON (including gzip)."""
    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    if params:
        query = urllib.parse.urlencode(params)
        url = f"{url}?{query}"

    headers = {
        "Accept": "application/json",
        "Accept-Language": "sv-SE",
        "Accept-Encoding": "gzip",
        "User-Agent": "kinto-share-cli/1.0",
    }

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = _decode_response_body(resp.read(), resp.headers.get("Content-Encoding"))
                if not isinstance(data, dict):
                    raise KintoApiError(f"Unexpected JSON payload from {url}")
                return data
        except urllib.error.HTTPError as exc:
            body_text = ""
            try:
                raw = exc.read()
                if (exc.headers and "gzip" in (exc.headers.get("Content-Encoding") or "").lower()) or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                body_text = raw.decode("utf-8", errors="replace")
            except Exception:
                pass

            if exc.code >= 500 and attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                last_error = exc
                continue

            detail = _extract_error_messages(body_text) or body_text[:200] or str(exc)
            raise KintoApiError(f"HTTP {exc.code}: {detail}", status_code=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise KintoApiError(f"Network error contacting KINTO API: {exc}") from exc

    raise KintoApiError(f"Request failed after retries: {last_error}")


def _extract_error_messages(body_text: str) -> str:
    try:
        parsed = json.loads(body_text)
    except Exception:
        return ""
    if isinstance(parsed, dict):
        msgs = parsed.get("messages")
        if isinstance(msgs, list):
            text_parts = [str(m) for m in msgs if isinstance(m, str)]
            if text_parts:
                return "; ".join(text_parts)
        if isinstance(parsed.get("message"), str):
            return parsed["message"]
    return ""


def _parse_station(raw: dict[str, Any]) -> Station:
    loc = raw.get("location") or {}
    address = (
        loc.get("formatted_address")
        or loc.get("display_name")
        or ""
    ).strip()

    lat_val = loc.get("lat")
    lng_val = loc.get("lng")
    lat = float(lat_val) if lat_val is not None else None
    lng = float(lng_val) if lng_val is not None else None

    vehicle_names: list[str] = []
    for detail in raw.get("vehicle_details") or []:
        name = (detail.get("vehicle_type_name") or "").strip()
        if name and name not in vehicle_names:
            vehicle_names.append(name)

    return Station(
        id=str(raw.get("id", "")),
        name=str(raw.get("name", "")).strip(),
        city=str(raw.get("city") or loc.get("locality") or "").strip(),
        address=address,
        postal_code=str(loc.get("postal_code") or "").strip(),
        lat=lat,
        lng=lng,
        inventory=int(raw.get("inventory") or 0),
        is_enabled=bool(raw.get("is_enabled", True)),
        description_url=raw.get("description_url"),
        station_vehicle_types=tuple(vehicle_names),
    )


def _parse_vehicle(raw: dict[str, Any]) -> AvailableVehicle:
    price = raw.get("price") or {}
    amount = price.get("amount")
    amount_display = str(price.get("amount_display") or "").replace("\xa0", " ").strip()
    currency = str(price.get("currency") or "SEK")
    if not amount_display and amount is not None:
        amount_display = f"{amount:.0f} {currency}"

    overage = price.get("distance_overage_rate")
    return AvailableVehicle(
        id=str(raw.get("id", "")),
        name=str(raw.get("name", "")).strip(),
        max_passengers=int(raw["max_passengers"]) if raw.get("max_passengers") is not None else None,
        motor_type=raw.get("motor_type"),
        transmission_type=raw.get("transmission_type"),
        price_amount=float(amount) if amount is not None else None,
        price_display=amount_display,
        currency=currency,
        distance_overage_rate=float(overage) if overage is not None else None,
        service_id=str(raw["service_id"]) if raw.get("service_id") is not None else None,
    )


def format_utc_iso(dt: datetime) -> str:
    """Format an aware datetime as ISO-8601 UTC string ending in Z."""
    if dt.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_stations(
    *,
    market_id: str = DEFAULT_MARKET_ID,
    exclude_tag: str | None = DEFAULT_EXCLUDE_TAG,
    include_disabled: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[Station]:
    """Fetch KINTO Share stations from the public visitor_station endpoint."""
    params: dict[str, str] = {}
    if market_id:
        params["market_id"] = market_id
    if exclude_tag:
        params["exclude_tag"] = exclude_tag

    payload = _get_json("visitor_station", params=params, timeout=timeout)
    raw_stations = (payload.get("data") or {}).get("stations") or []
    stations = [_parse_station(item) for item in raw_stations]
    if not include_disabled:
        stations = [s for s in stations if s.is_enabled]
    return stations


def fetch_station_availability(
    station_id: str,
    start_dt: datetime,
    end_dt: datetime,
    *,
    rental_mode: str = "PERSONAL",
    timeout: float = DEFAULT_TIMEOUT,
) -> list[AvailableVehicle]:
    """Fetch available vehicle types for a single station and time window."""
    mode = rental_mode.upper()
    if mode not in {"PERSONAL", "BUSINESS"}:
        raise ValueError(f"Unsupported rental_mode {rental_mode!r}; expected PERSONAL or BUSINESS")

    params = {
        "start_datetime": format_utc_iso(start_dt),
        "end_datetime": format_utc_iso(end_dt),
        "rental_mode": mode,
    }
    encoded_station_id = urllib.parse.quote(station_id, safe="")
    payload = _get_json(
        f"booking/{encoded_station_id}/station_visitor_available_vehicle_types",
        params=params,
        timeout=timeout,
    )
    raw_types = (payload.get("data") or {}).get("vehicle_types") or []
    return [_parse_vehicle(item) for item in raw_types]
