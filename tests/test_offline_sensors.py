import os
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

# The monitor reads its TOML configuration at import time.
with TemporaryDirectory() as directory:
    config_file = Path(directory) / "config.toml"
    config_file.touch()
    with patch.dict(os.environ, MONITOR_CONFIG_FILE=str(config_file)):
        from japantown_prepared.monitor import monitor
        from japantown_prepared.monitor.data_sources.air_quality_baaqmd import baaqmd
        from japantown_prepared.monitor.data_sources.water_levels_valleywater import (
            valleywater,
        )


def gauge(number, hours_ago=0, stage=0):
    timestamp = datetime.now(UTC) - timedelta(hours=hours_ago)
    return {
        "gageId": number,
        "name": f"Gauge {number}",
        "watershed": "Creek",
        "timestamp": timestamp.isoformat(),
        "stage": stage,
        "flow": None,
        **{f"th{i}_direct": i for i in range(1, 5)},
        "threshold1Desc": "Rising water",
    }


def readings(values):
    stations = [
        {
            "stationId": number,
            "stationName": f"Station {number}",
            "aqiHigh": [{"value": value, "parameterName": "PM2.5"}],
        }
        for number, value in values.items()
    ]
    return {"results": [{"Zone Name": "Valley", "Stations": stations}]}


class OfflineSensors(unittest.TestCase):
    def water(self, stations, **options):
        source = valleywater(cache_directory=".", **options)
        with patch.object(source, "load_water_stations", return_value=stations):
            return source.get_status()

    def air(self, yesterday, today, **options):
        with patch.dict(os.environ, BAAQMD_AUTHKEY="test"):
            source = baaqmd(cache_directory=".", zones=[{"name": "Valley", **options}])
        data = [readings(yesterday), readings(today)]
        with patch.object(source, "query_air_quality_data", return_value=data):
            return source.get_status()

    def test_stale_water_never_triggers_flood_alert(self):
        result = self.water([gauge(1, hours_ago=25, stage=5)])
        self.assertIn("Gauge 1", result["message"])
        self.assertIn("offline", result["message"].lower())
        self.assertNotIn("Flooding", result["message"])
        self.assertNotIn("normal", result["message"])
        self.assertEqual(result["alerts"][0]["severity_label"], "Offline")

    def test_water_missing_timestamp_alongside_high_water(self):
        result = self.water(
            [dict(gauge(1), timestamp=None), gauge(2, stage=1.5)],
            watershed="Creek",
            station_ids=[1],
        )
        self.assertEqual(result["message"].count("Gauge 1"), 1)
        self.assertIn("Take Action", result["message"])
        self.assertEqual(len(result["alerts"]), 2)

    def test_gauge_at_exactly_one_day_old_is_still_online(self):
        now = datetime(2026, 1, 2, tzinfo=UTC)
        station = dict(gauge(1), timestamp=(now - timedelta(days=1)).isoformat())
        with patch(f"{valleywater.__module__}.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            result = self.water([station])
        self.assertEqual(result["message"], "Water levels normal.")

    def test_water_only_reports_selected_gauges(self):
        result = self.water([gauge(1), gauge(2, hours_ago=30)], station_ids=[1])
        self.assertEqual(result["message"], "Water levels normal.")

    def test_missing_configured_stations(self):
        water = self.water([gauge(1)], station_ids=[1, 42])
        air = self.air({1: 10}, {1: 20}, station_ids=[1, 42])
        for result in (water, air):
            self.assertIn("42", result["message"])
            self.assertIn("offline", result["message"].lower())
            self.assertEqual(len(result["alerts"]), 1)

    def test_air_no_valid_reading_on_either_day(self):
        result = self.air({1: -1}, {1: -1})
        self.assertIn("Station 1", result["message"])
        self.assertNotIn("normal", result["message"])
        self.assertEqual(result["alerts"][0]["status"], "Offline")

    def test_air_uses_latest_valid_reading_and_keeps_other_alerts(self):
        result = self.air({1: 80, 2: -1, 3: 90}, {1: -1, 2: -1, 3: 0})
        self.assertIn("Moderate", result["message"])
        self.assertIn("Station 2", result["message"])
        self.assertNotIn("Station 3", result["message"])
        self.assertEqual(len(result["alerts"]), 2)

    def test_air_recovers_even_when_missing_yesterday(self):
        result = self.air({}, {1: 0}, station_ids=[1])
        self.assertEqual(result["message"], "Air levels normal.")

    def test_air_null_reading_does_not_hide_another_station(self):
        result = self.air({1: -1}, {1: None, 2: 80})
        self.assertIn("Station 1", result["message"])
        self.assertIn("Station 2", result["message"])
        self.assertEqual(len(result["alerts"]), 2)

    def test_air_keeps_valid_readings_after_empty_entries(self):
        with patch.dict(os.environ, BAAQMD_AUTHKEY="test"):
            source = baaqmd(cache_directory=".", zones=[{"name": "Valley"}])
        today = readings({1: 80})
        today["results"][0]["Stations"][0]["aqiHigh"].insert(0, {"value": -1})
        with patch.object(
            source, "query_air_quality_data", return_value=[readings({}), today]
        ):
            result = source.get_status()
        self.assertIn("Moderate", result["message"])
        self.assertNotIn("offline", result["message"])

    def test_air_hash_tracks_which_sensor_is_offline(self):
        outage = self.air({1: -1}, {1: -1, 2: 10})
        repeated = self.air({}, {2: 15, 1: -1})
        changed = self.air({}, {1: 15, 2: -1})
        normal = self.air({}, {1: 15, 2: 10})
        self.assertEqual(outage["hash"], repeated["hash"])
        self.assertNotEqual(outage["hash"], changed["hash"])
        self.assertNotEqual(changed["hash"], normal["hash"])

    def test_water_does_not_repeat_outages_when_feed_order_changes(self):
        stations = [gauge(1, hours_ago=25), gauge(2, hours_ago=26)]
        self.assertEqual(
            self.water(stations)["hash"], self.water(stations[::-1])["hash"]
        )

    def test_water_threshold_helper_excludes_stale_gauges(self):
        source = valleywater(cache_directory=".")
        stations = [gauge(1, hours_ago=25, stage=5), gauge(2, stage=1.5)]
        with patch.object(source, "load_water_stations", return_value=stations):
            alerts = source.get_water_stations_above_threshold()
        self.assertEqual([station["gageId"] for station in alerts], [2])

    def test_notify_on_outage_and_recovery_but_not_repeated_outage(self):
        normal = self.water([gauge(1)])
        offline = self.water([gauge(1, hours_ago=25)])
        repeated = self.water([gauge(1, hours_ago=30)])
        with (
            TemporaryDirectory() as directory,
            patch.object(monitor.cache, "cache_directory", directory),
            patch.dict(monitor.config, notify={"enable": True}),
            patch.object(monitor, "get_statuses") as statuses,
            patch.object(monitor, "nofity") as notify,
        ):
            statuses.side_effect = [
                {"valleywater": status}
                for status in (normal, offline, repeated, normal)
            ]
            for expected in (1, 2, 2, 3):
                monitor.main()
                self.assertEqual(notify.call_count, expected)
