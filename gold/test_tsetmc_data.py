import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

import tsetmc_data


class MarketDateHistoryTests(unittest.TestCase):
    def test_snapshots_with_the_same_market_date_are_one_observation(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            original_data_dir = tsetmc_data.DATA_DIR
            original_history_path = tsetmc_data.HISTORY_CSV_PATH
            try:
                tsetmc_data.DATA_DIR = Path(temporary_directory)
                tsetmc_data.HISTORY_CSV_PATH = Path(temporary_directory) / "history.csv"
                snapshots = pd.DataFrame(
                    [
                        {
                            "symbol": "طلا", "fund_name": "طلا", "observed_at": "2026-09-01T15:00:00+03:30",
                            "market_date": "20260901", "last_price": 101, "nav": 100, "nav_bubble": 1,
                        },
                        {
                            "symbol": "طلا", "fund_name": "طلا", "observed_at": "2026-09-02T15:00:00+03:30",
                            "market_date": "20260901", "last_price": 102, "nav": 100, "nav_bubble": 2,
                        },
                    ]
                )
                tsetmc_data.append_daily_snapshot(snapshots.iloc[[0]])
                history = tsetmc_data.append_daily_snapshot(snapshots.iloc[[1]])
            finally:
                tsetmc_data.DATA_DIR = original_data_dir
                tsetmc_data.HISTORY_CSV_PATH = original_history_path

        self.assertEqual(len(history), 1)
        self.assertEqual(history.iloc[0].market_date, "2026-09-01")
        self.assertEqual(history.iloc[0].nav_bubble, 2)


class GoldRefreshTests(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        directory = Path(temporary_directory.name)
        self.latest = directory / "latest.csv"
        self.history = directory / "history.csv"
        paths = patch.multiple(
            tsetmc_data,
            DATA_DIR=directory,
            CSV_PATH=self.latest,
            HISTORY_CSV_PATH=self.history,
            REFRESH_STATUS_PATH=directory / "status.json",
            symbols={"زر": "1", "طلا": "2"},
        )
        paths.start()
        self.addCleanup(paths.stop)

    @staticmethod
    def quote(symbol, price, date="2026-09-01", hour="15:00"):
        return {
            "symbol": symbol,
            "fund_name": tsetmc_data.FUND_NAMES[symbol],
            "observed_at": f"{date}T{hour}:00+03:30",
            "market_date": date.replace("-", ""),
            "last_price": price,
            "nav": 100,
            "nav_bubble": price - 100,
        }

    def refresh(self, *rows):
        available = {row["symbol"]: row for row in rows}

        def fetch(symbol, instrument):
            if symbol not in available:
                raise TimeoutError("No quote returned")
            return available[symbol]

        with patch.object(tsetmc_data, "_collect_one_fund", side_effect=fetch):
            return tsetmc_data.refresh_gold_funds()

    def read_rows(self, path):
        return tsetmc_data.normalize_snapshot(pd.read_csv(path))

    def test_partial_refresh_preserves_failed_fund_and_its_original_dates(self):
        self.refresh(self.quote("زر", 95), self.quote("طلا", 99))
        original = self.read_rows(self.latest).set_index("symbol")
        status = self.refresh(self.quote("طلا", 103, date="2026-09-02"))
        self.assertEqual(status["funds"], 1)
        self.assertEqual(status["failed_symbols"], ["زر"])

        latest = self.read_rows(self.latest).set_index("symbol")
        pd.testing.assert_series_equal(latest.loc["زر"], original.loc["زر"])
        self.assertEqual(latest.loc["طلا", "last_price"], 103)
        self.assertEqual(latest.loc["طلا", "market_date"], "2026-09-02")
        history = self.read_rows(self.history).set_index(["symbol", "market_date"])
        self.assertEqual(
            history["last_price"].to_dict(),
            {("زر", "2026-09-01"): 95, ("طلا", "2026-09-01"): 99, ("طلا", "2026-09-02"): 103},
        )

    def test_total_outage_keeps_both_csv_files_byte_for_byte(self):
        self.refresh(self.quote("زر", 95), self.quote("طلا", 99))
        latest_before = self.latest.read_bytes()
        history_before = self.history.read_bytes()
        status = self.refresh()
        self.assertEqual(status["funds"], 0)
        self.assertCountEqual(status["failed_symbols"], ["زر", "طلا"])
        self.assertEqual(self.latest.read_bytes(), latest_before)
        self.assertEqual(self.history.read_bytes(), history_before)

    def test_cold_start_publishes_only_funds_that_return_data(self):
        status = self.refresh(self.quote("طلا", 101))
        self.assertEqual(status["funds"], 1)
        self.assertEqual(status["failed_symbols"], ["زر"])
        for path in (self.latest, self.history):
            with self.subTest(path=path):
                rows = self.read_rows(path)
                self.assertEqual(rows["symbol"].tolist(), ["طلا"])
                self.assertEqual(rows["last_price"].tolist(), [101])

    def test_older_exchange_session_does_not_replace_a_newer_quote(self):
        self.refresh(self.quote("طلا", 105, date="2026-09-02"))
        status = self.refresh(self.quote("طلا", 90), self.quote("زر", 96))
        latest = self.read_rows(self.latest).set_index("symbol")
        self.assertEqual(status["failed_symbols"], ["طلا"])
        self.assertEqual(status["funds"], 1)
        self.assertEqual(latest.loc["طلا", "last_price"], 105)
        self.assertEqual(latest.loc["زر", "last_price"], 96)

    def test_timeout_then_valid_response_gets_a_second_attempt(self):
        response = Mock()
        response.json.return_value = {"closingPriceInfo": {"dEven": 20260902, "pDrCotVal": 101}}
        with patch.object(tsetmc_data.requests, "get", side_effect=[tsetmc_data.requests.Timeout(), response]) as get:
            price = tsetmc_data._fetch_price_info("2")
        self.assertEqual(get.call_count, 2)
        self.assertEqual(price, {"market_date": "2026-09-02", "last_price": 101})

    def test_second_refresh_in_same_session_replaces_earlier_observation(self):
        self.refresh(self.quote("طلا", 101))
        self.refresh(self.quote("طلا", 104, hour="16:00"))
        for path in (self.latest, self.history):
            with self.subTest(path=path):
                rows = self.read_rows(path)
                self.assertEqual(rows["last_price"].tolist(), [104])
                self.assertEqual(rows.iloc[0]["observed_at"].hour, 16)


if __name__ == "__main__":
    unittest.main()
