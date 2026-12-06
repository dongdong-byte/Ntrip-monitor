"""이력 SQLite 저장과 미수신 시작 시각 계산 테스트."""

import sqlite3
import tempfile
from contextlib import closing
import unittest
from pathlib import Path

from history_store import HistoryStore, record_and_fill_missing_since
from liveness_checker import MountResult


def res(**statuses):
    return {m.replace("_", "-"): MountResult(mountpoint=m, status=s, bytes_received=0, detail="d")
            for m, s in statuses.items()}


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HistoryStore(Path(self.temp.name) / "sub" / "h.sqlite3")

    def run_hour(self, hour, caster="gnssdata", **statuses):
        results = res(**statuses)
        record_and_fill_missing_since(self.store, caster, f"2026-12-06 {hour:02d}:00", results,
                                      {"AAAA": {"agency": "기관A", "station_name": "에이"}})
        return results

    def test_missing_since_lifecycle(self):
        r = self.run_hour(10, AAAA_RTCM32="양호")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "")

        r = self.run_hour(11, AAAA_RTCM32="무데이터")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "2026-12-06 11:00")

        # 원인이 바뀌어도(무데이터 → 오류) 시작 시각은 유지된다.
        r = self.run_hour(12, AAAA_RTCM32="오류")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "2026-12-06 11:00")

        # 복구되면 비고, 다시 끊기면 새 시각.
        r = self.run_hour(13, AAAA_RTCM32="양호")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "")
        r = self.run_hour(15, AAAA_RTCM32="무데이터")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "2026-12-06 15:00")

    def test_unchecked_hours_keep_start_time(self):
        self.run_hour(10, AAAA_RTCM32="무데이터")
        # 11~13시는 캐스터 장애로 검사하지 못함 → 행 없음
        r = self.run_hour(14, AAAA_RTCM32="무데이터")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "2026-12-06 10:00")

    def test_casters_are_independent(self):
        self.run_hour(10, caster="seoul", AAAA_RTCM32="무데이터")
        r = self.run_hour(11, caster="gnssdata", AAAA_RTCM32="무데이터")
        self.assertEqual(r["AAAA-RTCM32"].missing_since, "2026-12-06 11:00")

    def test_saved_row_has_excel_columns_and_same_time_overwrites(self):
        self.run_hour(10, AAAA_RTCM32="무데이터")
        self.run_hour(10, AAAA_RTCM32="양호")
        with closing(sqlite3.connect(self.store.db_path)) as conn:
            rows = conn.execute(
                "SELECT check_time, caster, agency, station_name, station_code, mount, status "
                "FROM check_history").fetchall()
        self.assertEqual(rows, [("2026-12-06 10:00", "gnssdata", "기관A", "에이", "AAAA",
                                 "AAAA-RTCM32", "양호")])

    def test_insert_ignore_skips_existing(self):
        row = ("2026-12-06 10:00", "gnssdata", "", "", "AAAA", "AAAA-RTCM32", "양호", None, None)
        self.assertEqual(self.store.insert_ignore([row, row]), 1)
        self.assertEqual(self.store.insert_ignore([row]), 0)


class ExcelImportTests(unittest.TestCase):
    def test_excel_history_imported_once(self):
        from unittest import mock
        import import_excel_history as imp
        import liveness_main as lm

        with tempfile.TemporaryDirectory() as directory:
            config = {"OUTPUT_DIR": directory, "HISTORY_DB": str(Path(directory) / "h.sqlite3")}
            with mock.patch.dict(lm.LIVENESS_CONFIG, config):
                writer = lm.build_writer("gnssdata", {"AAAA": {"agency": "기관A"}})
                writer.write(res(AAAA_RTCM32="양호"), "2026-12-06 10:00")
                writer.write(res(AAAA_RTCM32="무데이터"), "2026-12-06 11:00")
                self.assertEqual(imp.main([]), 0)
                self.assertEqual(imp.main([]), 0)  # 재실행해도 중복 없음

                store = HistoryStore(config["HISTORY_DB"])
                self.assertEqual(store.missing_since("gnssdata"), {"AAAA-RTCM32": "2026-12-06 11:00"})
                with closing(sqlite3.connect(config["HISTORY_DB"])) as conn:
                    count = conn.execute("SELECT COUNT(*) FROM check_history").fetchone()[0]
                self.assertEqual(count, 2)


if __name__ == "__main__":
    unittest.main()
