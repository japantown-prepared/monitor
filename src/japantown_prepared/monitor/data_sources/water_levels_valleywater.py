from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin

import requests

from .. import cache, logger
from . import DataSource


class valleywater(DataSource):
    base_url = "https://alertdata.valleywater.org/"

    def load_water_stations(self) -> dict:
        results = cache.get(self.__class__.__name__)

        if results is None:
            logger.debug("No water level data in cache.")
            resp = requests.get(
                urljoin(self.base_url, "/Sensor/current"),
                timeout=self.http_timeout_in_seconds,
            )
            results = resp.json()["streams"]
            cache.set(self.__class__.__name__, results)
        else:
            logger.debug("Found water level data in cache.")

        return results

    def get_water_stations(self, watershed=None, station_ids=None) -> list[dict]:
        online, _ = self._partition_stations(watershed, station_ids)
        return online

    def _partition_stations(
        self, watershed=None, station_ids=None
    ) -> tuple[list[dict], list[dict]]:
        if watershed is None:
            watershed = getattr(self, "watershed", None)
        if station_ids is None:
            station_ids = getattr(self, "station_ids", None)

        selected = {}
        for station in self.load_water_stations():
            gage_id = station["gageId"]
            if (
                (watershed is None and station_ids is None)
                or (station_ids is not None and gage_id in station_ids)
                or (watershed is not None and station["watershed"] == watershed)
            ):
                selected[gage_id] = station

        # Explicitly configured gauges can disappear from the feed entirely.
        for gage_id in station_ids or []:
            selected.setdefault(
                gage_id, {"gageId": gage_id, "name": f"Gauge {gage_id}"}
            )

        online, offline = [], []
        cutoff = datetime.now(UTC) - timedelta(days=1)
        for station in selected.values():
            timestamp = station.get("timestamp")
            if not timestamp or datetime.fromisoformat(timestamp) < cutoff:
                offline.append({**station, "severity_label": "Offline"})
            else:
                online.append(station)
        return online, offline

    def get_water_stations_above_threshold(
        self, watershed=None, station_ids=None, above_threshold=1
    ) -> list[dict]:
        stations = self.get_water_stations(watershed=watershed, station_ids=station_ids)
        return self._above_threshold(stations, above_threshold)

    @staticmethod
    def _above_threshold(stations: list[dict], above_threshold: int) -> list[dict]:
        water_severity = {
            0: "Normal",
            1: "Take Action",
            2: "Minor Flooding",
            3: "Moderate Flooding",
            4: "Major Flooding",
        }

        stations_above_threshold = []
        for station in stations:
            is_above_threshold = False
            for threshold in range(above_threshold, 5):
                rated_key = f"th{threshold}_rated"
                direct_key = f"th{threshold}_direct"
                threshold_description_key = f"threshold{threshold}Desc"

                if (
                    (station["flow"] is not None and station[rated_key] != 0)
                    and station["flow"] > station[rated_key]
                ) or (
                    (station["stage"] is not None and station[direct_key] != 0)
                    and station["stage"] > station[direct_key]
                ):
                    extras = {
                        "severity_label": water_severity[threshold],
                        "expected_conditions": station[threshold_description_key],
                    }
                    is_above_threshold = True

            if is_above_threshold:
                station.update(extras)
                stations_above_threshold.append(station)

        return stations_above_threshold

    def get_status(self) -> dict:
        online, offline = self._partition_stations()
        water_stations = self._above_threshold(online, above_threshold=1)

        message = ""

        alerts = []
        hash_strings = []
        if water_stations:
            message = "ALERT!! The following water level readings are above threshold levels:\n"

            for station in water_stations:
                message += f"  Name: {station['name']}\n"
                message += f"  Watershed: {station['watershed']}\n"
                message += f"  Status: {station['severity_label']}\n"
                message += f"  URL: https://alert.valleywater.org/?p=sensor&sid={station['gageId']}&disc=f\n"
                message += "---\n"
                message += (
                    f"  Expected conditions: {station['expected_conditions']}\n\n"
                )
                alerts.append(station)
                hash_strings.append(
                    f"{station['name']}{station['watershed']}{station['severity_label']}"
                )
        if offline:
            message += "The following water level sensors are offline:\n"
            for station in offline:
                message += f"  {station['name']} (ID: {station['gageId']})\n"
                alerts.append(station)
                hash_strings.append(f"offline:{station['gageId']}")

        if not alerts:
            message = "Water levels normal."
            hash_strings.append("normal")

        result = {
            "message": message,
            "alerts": alerts,
            "hash": self.create_hash(hash_strings),
        }

        logger.debug(f"Current water level:\n{result}")

        return result


# Used only for testing
if __name__ == "__main__":
    air_monitor = valleywater(
        watershed="Guadalupe",
    )
    print(air_monitor.get_status()["message"])
