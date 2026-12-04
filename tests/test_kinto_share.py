"""Unit tests for the kinto_share package."""

from __future__ import annotations

import gzip
import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

from kinto_share.api import (
    AvailableVehicle,
    KintoApiError,
    Station,
    _decode_response_body,
    fetch_station_availability,
    fetch_stations,
    format_utc_iso,
)
from kinto_share.cli import (
    compute_trip_total,
    main,
    prefilter_stations_by_fleet,
    query_availability,
)
from kinto_share.datetime_utils import STOCKHOLM_TZ, parse_date_range, parse_datetime
from kinto_share.locations import filter_stations, haversine_km


def _sample_stations() -> list[Station]:
    return [
        Station(
            id="st_garvis",
            name="Solna - Garvis Carlssons Gata 10",
            city="Stockholm",
            address="Garvis Carlssons Gata 10",
            postal_code="169 41",
            lat=59.362174,
            lng=17.997336,
            inventory=1,
            is_enabled=True,
            station_vehicle_types=("Toyota Corolla T/S",),
        ),
        Station(
            id="st_mos",
            name="Solna - Mall of Scandinavia Utomhus",
            city="Stockholm",
            address="Pyramidvägen 9C, 169 56 Solna, Sweden",
            postal_code="169 56",
            lat=59.368105,
            lng=18.004479,
            inventory=11,
            is_enabled=True,
            station_vehicle_types=("Toyota Yaris", "Toyota Corolla T/S", "Toyota C-HR"),
        ),
        Station(
            id="st_tule",
            name="Sundbyberg - Tulegaraget",
            city="Stockholm",
            address="Skogsbacken 3",
            postal_code="172 41",
            lat=59.3612,
            lng=17.9776,
            inventory=2,
            is_enabled=True,
            station_vehicle_types=("Toyota Yaris",),
        ),
        Station(
            id="st_fridensborg",
            name="Solna - Fridensborgsvägen 90",
            city="Stockholm",
            address="Fridensborgsvägen 90, 170 69 Solna, Sweden",
            postal_code="170 69",
            lat=59.383398,
            lng=17.990122,
            inventory=1,
            is_enabled=True,
            station_vehicle_types=("Toyota Corolla T/S",),
        ),
        Station(
            id="st_goteborg",
            name="Göteborg - Centralen",
            city="Göteborg",
            address="Drottningtorget 5, Göteborg",
            postal_code="411 03",
            lat=57.7089,
            lng=11.9746,
            inventory=4,
            is_enabled=True,
            station_vehicle_types=("Toyota Yaris",),
        ),
    ]


class _FakeHTTPResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None, status: int = 200) -> None:
        self._body = body
        self.headers = headers or {}
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestDateTimeUtils(unittest.TestCase):
    def test_parse_date_only_applies_default_stockholm_hours(self) -> None:
        dr = parse_date_range("2026-12-08", "2026-12-08")
        self.assertEqual(dr.start, datetime(2026, 12, 8, 9, 0, tzinfo=STOCKHOLM_TZ))
        self.assertEqual(dr.end, datetime(2026, 12, 8, 18, 0, tzinfo=STOCKHOLM_TZ))
        self.assertEqual(format_utc_iso(dr.start), "2026-12-08T08:00:00Z")
        self.assertEqual(format_utc_iso(dr.end), "2026-12-08T17:00:00Z")

    def test_parse_explicit_datetime_and_utc_z(self) -> None:
        dt_local = parse_datetime("2026-07-10 12:30")
        self.assertEqual(format_utc_iso(dt_local), "2026-07-10T10:30:00Z")  # CEST = UTC+2
        dt_z = parse_datetime("2026-12-08T10:00:00Z")
        self.assertEqual(dt_z.hour, 11)  # CET = UTC+1

    def test_inverted_range_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_date_range("2026-12-08 15:00", "2026-12-08 14:00")

    def test_parse_duration_days_and_hours(self) -> None:
        dr = parse_date_range("2026-12-24 09:00", days=6)
        self.assertEqual(dr.duration_hours, 144.0)
        self.assertEqual(dr.end, datetime(2026, 12, 30, 9, 0, tzinfo=STOCKHOLM_TZ))

        dr_h = parse_date_range("2026-12-24 09:00", days=1, hours=3)
        self.assertEqual(dr_h.duration_hours, 27.0)

        with self.assertRaises(ValueError):
            parse_date_range("2026-12-24 09:00", "2026-12-30 09:00", days=6)

        with self.assertRaises(ValueError):
            parse_date_range("2026-12-24 09:00")


class TestLocations(unittest.TestCase):
    def test_rasunda_preset_matches_nearby_and_sorts_by_distance(self) -> None:
        stations = _sample_stations()
        matched = filter_stations(stations, ["råsunda"])
        ids = [st.id for st, _ in matched]
        self.assertEqual(ids, ["st_garvis", "st_mos", "st_tule"])
        self.assertNotIn("st_fridensborg", ids)  # > 2 km away
        self.assertNotIn("st_goteborg", ids)
        distances = [d for _, d in matched]
        self.assertEqual(distances, sorted(distances))

    def test_rasunda_ascii_alias_and_radius_override(self) -> None:
        stations = _sample_stations()
        matched = filter_stations(stations, ["rasunda"], radius_km=0.5)
        self.assertEqual([st.id for st, _ in matched], ["st_garvis"])

    def test_solna_preset_matches_all_solna_stations(self) -> None:
        stations = _sample_stations()
        matched = filter_stations(stations, ["solna"])
        ids = {st.id for st, _ in matched}
        self.assertEqual(ids, {"st_garvis", "st_mos", "st_fridensborg"})

    def test_multiple_locations_deduplicate_keeping_smallest_distance(self) -> None:
        stations = _sample_stations()
        matched = filter_stations(stations, ["råsunda,solna"])
        ids = [st.id for st, _ in matched]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), {"st_garvis", "st_mos", "st_tule", "st_fridensborg"})

    def test_accent_insensitive_substring_match(self) -> None:
        stations = _sample_stations()
        matched = filter_stations(stations, ["fridensborgsvagen"])
        self.assertEqual([st.id for st, _ in matched], ["st_fridensborg"])

    def test_haversine_zero_distance(self) -> None:
        self.assertAlmostEqual(haversine_km(59.36, 18.0, 59.36, 18.0), 0.0, places=6)


class TestApiClient(unittest.TestCase):
    def test_decode_gzip_and_plain_json(self) -> None:
        payload = {"data": {"stations": []}}
        raw_plain = json.dumps(payload).encode("utf-8")
        raw_gz = gzip.compress(raw_plain)
        self.assertEqual(_decode_response_body(raw_plain, None), payload)
        self.assertEqual(_decode_response_body(raw_gz, "gzip"), payload)
        self.assertEqual(_decode_response_body(raw_gz, None), payload)  # magic-byte fallback

    def test_fetch_stations_parses_and_filters_disabled(self) -> None:
        payload = {
            "data": {
                "stations": [
                    {
                        "id": "st_1",
                        "name": "Solna - Test",
                        "city": "Stockholm",
                        "inventory": 2,
                        "is_enabled": True,
                        "location": {
                            "formatted_address": "Testgatan 1, Solna",
                            "postal_code": "169 58",
                            "lat": 59.36,
                            "lng": 18.00,
                        },
                        "vehicle_details": [
                            {"vehicle_type_name": "Toyota Yaris"},
                            {"vehicle_type_name": "Toyota Yaris"},
                        ],
                    },
                    {
                        "id": "st_disabled",
                        "name": "Solna - Disabled",
                        "is_enabled": False,
                        "inventory": 0,
                        "location": {},
                    },
                ]
            }
        }
        gz_bytes = gzip.compress(json.dumps(payload).encode("utf-8"))
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeHTTPResponse(gz_bytes, {"Content-Encoding": "gzip"}),
        ):
            stations = fetch_stations()
        self.assertEqual(len(stations), 1)
        self.assertEqual(stations[0].id, "st_1")
        self.assertEqual(stations[0].station_vehicle_types, ("Toyota Yaris",))

    def test_fetch_station_availability_parses_prices(self) -> None:
        payload = {
            "data": {
                "vehicle_types": [
                    {
                        "id": "3",
                        "name": "Toyota Yaris",
                        "max_passengers": 5,
                        "motor_type": "HYBRID",
                        "transmission_type": "AUTOMATIC",
                        "service_id": "4",
                        "price": {
                            "amount": 260,
                            "amount_display": "260,00\xa0kr",
                            "currency": "SEK",
                            "distance_overage_rate": 2,
                        },
                    }
                ]
            }
        }
        raw = json.dumps(payload).encode("utf-8")
        with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(raw)):
            vehicles = fetch_station_availability(
                "st_1",
                datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc),
            )
        self.assertEqual(len(vehicles), 1)
        self.assertEqual(vehicles[0].name, "Toyota Yaris")
        self.assertEqual(vehicles[0].price_amount, 260.0)
        self.assertEqual(vehicles[0].price_display, "260,00 kr")


class TestCli(unittest.TestCase):
    def test_query_availability_filters_vehicle_and_handles_station_errors(self) -> None:
        stations = _sample_stations()[:2]
        matched = [(stations[0], 0.36), (stations[1], 0.73)]
        dr = parse_date_range("2026-12-08 10:00", "2026-12-08 14:00")

        def fake_fetcher(station_id, start, end, rental_mode="PERSONAL"):
            if station_id == "st_garvis":
                raise KintoApiError("HTTP 500: boom", status_code=500)
            return [
                AvailableVehicle("3", "Toyota Yaris", 5, "HYBRID", "AUTOMATIC", 260.0, "260,00 kr", "SEK"),
                AvailableVehicle("1", "Toyota Corolla T/S", 5, "HYBRID", "AUTOMATIC", 316.0, "316,00 kr", "SEK"),
            ]

        results = query_availability(
            matched,
            dr,
            vehicle_filter="corolla",
            workers=2,
            fetcher=fake_fetcher,
        )
        self.assertEqual(len(results), 2)
        self.assertIsNotNone(results[0].error)
        self.assertEqual([v.name for v in results[1].vehicles], ["Toyota Corolla T/S"])

    def test_cli_json_and_table_output(self) -> None:
        stations = _sample_stations()

        def fake_avail(station_id, start, end, rental_mode="PERSONAL"):
            if station_id == "st_mos":
                return [
                    AvailableVehicle("3", "Toyota Yaris", 5, "HYBRID", "AUTOMATIC", 260.0, "260,00 kr", "SEK"),
                ]
            return []

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(
                ["--location", "råsunda", "--start", "2026-12-08 10:00", "--end", "2026-12-08 14:00", "--json"],
                station_fetcher=lambda: stations,
                availability_fetcher=fake_avail,
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["summary"]["stations_checked"], 3)
        self.assertEqual(parsed["summary"]["stations_with_availability"], 1)
        self.assertEqual(parsed["results"][0]["station"]["id"], "st_mos")

        buf_text = io.StringIO()
        with redirect_stdout(buf_text):
            rc = main(
                ["--location", "råsunda", "--start", "2026-12-08 10:00", "--end", "2026-12-08 14:00"],
                station_fetcher=lambda: stations,
                availability_fetcher=fake_avail,
            )
        self.assertEqual(rc, 0)
        out = buf_text.getvalue()
        self.assertIn("Solna - Mall of Scandinavia Utomhus", out)
        self.assertIn("Toyota Yaris", out)
        self.assertIn("260,00 kr", out)

    def test_prefilter_pets_exclude_and_km_total(self) -> None:
        stations = _sample_stations()
        matched = [(st, 0.5) for st in stations[:3]]  # garvis (Corolla), mos (Yaris/Corolla/C-HR), tule (Yaris)

        pet_stations = prefilter_stations_by_fleet(matched, pets_only=True)
        self.assertEqual([st.id for st, _ in pet_stations], ["st_garvis", "st_mos"])

        non_yaris = prefilter_stations_by_fleet(matched, exclude_filters=["yaris"])
        self.assertEqual([st.id for st, _ in non_yaris], ["st_garvis", "st_mos"])

        corolla = AvailableVehicle(
            "1", "Toyota Corolla T/S", 5, "HYBRID", "AUTOMATIC", 2390.0, "2 390,00 kr", "SEK", 2.0
        )
        self.assertEqual(compute_trip_total(corolla, 950.0), 4290.0)

    def test_cli_address_days_pets_and_km(self) -> None:
        stations = _sample_stations()
        queried_ids: list[str] = []

        def fake_avail(station_id, start, end, rental_mode="PERSONAL"):
            queried_ids.append(station_id)
            if station_id == "st_garvis":
                return [
                    AvailableVehicle(
                        "1", "Toyota Corolla T/S", 5, "HYBRID", "AUTOMATIC", 2390.0, "2 390,00 kr", "SEK", 2.0
                    ),
                ]
            return [
                AvailableVehicle(
                    "3", "Toyota Yaris", 5, "HYBRID", "AUTOMATIC", 2390.0, "2 390,00 kr", "SEK", 2.0
                ),
            ]

        def fake_geocode(addr: str) -> tuple[float, float, str]:
            return (59.3647, 17.9935, addr)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(
                [
                    "--address",
                    "Råsundavägen 100, Solna",
                    "--radius-km",
                    "2",
                    "--start",
                    "2026-12-24 09:00",
                    "--days",
                    "6",
                    "--pets",
                    "--km",
                    "950",
                    "--json",
                ],
                station_fetcher=lambda: stations,
                availability_fetcher=fake_avail,
                address_geocoder=fake_geocode,
            )
        self.assertEqual(rc, 0)
        # st_tule only has Yaris, so fleet pre-filtering should skip it
        self.assertNotIn("st_tule", queried_ids)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["query"]["duration_hours"], 144.0)
        self.assertEqual(parsed["query"]["address"], "Råsundavägen 100, Solna")
        self.assertEqual(parsed["results"][0]["available_vehicles"][0]["estimated_trip_total"], 4290.0)

        buf_text = io.StringIO()
        with redirect_stdout(buf_text):
            rc = main(
                [
                    "--address",
                    "Råsundavägen 100, Solna",
                    "--radius-km",
                    "2",
                    "--start",
                    "2026-12-24 09:00",
                    "--days",
                    "6",
                    "--pets",
                    "--km",
                    "950",
                ],
                station_fetcher=lambda: stations,
                availability_fetcher=fake_avail,
                address_geocoder=fake_geocode,
            )
        self.assertEqual(rc, 0)
        out = buf_text.getvalue()
        self.assertIn("Est. Total (950 km)", out)
        self.assertIn("4 290,00 kr", out)


if __name__ == "__main__":
    unittest.main()
