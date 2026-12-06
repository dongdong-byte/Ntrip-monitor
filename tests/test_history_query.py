"""이력 DB 대화형 조회 테스트. 입력은 정해 둔 답 목록으로 흉내 낸다."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import history_query as hq
from history_store import HistoryStore
from liveness_checker import MountResult


def answers(*values):
    it = iter(values)

    def ask(_prompt):
        try:
            return next(it)
        except StopIteration:
            raise EOFError
    return ask


class HistoryQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HistoryStore(Path(self.temp.name) / "h.sqlite3")
        meta = {"AAAA": {"agency": "기관A", "station_name": "에이"},
                "BBBB": {"agency": "기관B", "station_name": "비"}}
        for time, a, b, c in [
            ("2026-12-05 23:00", "양호", "양호", "양호"),
            ("2026-12-06 10:00", "양호", "무데이터", "오류"),
            ("2026-12-06 11:00", "무데이터", "무데이터", "양호"),
        ]:
            self.store.save("gnssdata", time, {
                "AAAA-RTCM32": MountResult("AAAA-RTCM32", a),
                "BBBB-RTCM32": MountResult("BBBB-RTCM32", b),
                "CCCC-RTCM32": MountResult("CCCC-RTCM32", c),
            }, meta)
        self.store.save("seoul", "2026-12-06 10:00", {"DBON-RTCM32": MountResult("DBON-RTCM32", "양호")})
        self.out = []

    def run_with(self, *values):
        code = hq.run_interactive(self.store, answers(*values), self.out.append)
        return code, "\n".join(self.out)

    def test_lists(self):
        self.assertEqual(self.store.casters(), ["gnssdata", "seoul"])
        self.assertEqual(self.store.dates("gnssdata"), ["2026-12-06", "2026-12-05"])
        self.assertEqual(self.store.agencies("gnssdata", "2026-12-06", "2026-12-06"),
                         ["기관A", "기관B", "소속미확인"])
        self.assertEqual(len(self.store.period_rows("gnssdata", "2026-12-05", "2026-12-06")), 9)

    def test_one_day_with_defaults(self):
        # 캐스터, 시작일 Enter(최근), 종료일 Enter(시작일과 같은 날), 기관 Enter, 보기 Enter
        code, text = self.run_with("gnssdata", "", "", "", "", "q")
        self.assertEqual(code, 0)
        self.assertIn("기록 기간: 2026-12-05 ~ 2026-12-06", text)
        self.assertIn("[gnssdata] 2026-12-06 · 전체 · 마운트 3개", text)
        self.assertIn("== 기관A (마지막 검사 기준 양호 0 / 이상 1) ==", text)
        self.assertIn("== 소속미확인 (마지막 검사 기준 양호 1 / 이상 0) ==", text)
        self.assertRegex(text, r"에이\s+AAAA-RTCM32\s+O  X\s+미수신 시작 2026-12-06 11:00")
        self.assertRegex(text, r"비\s+BBBB-RTCM32\s+X  X\s+미수신 시작 2026-12-06 10:00")
        self.assertRegex(text, r"(?m)CCCC-RTCM32\s+E  O$")
        self.assertIn("조회를 끝냅니다.", text)
        # 안내 줄이 시각 열 바로 위에서 시작한다.
        lines = text.splitlines()
        label = next(i for i, line in enumerate(lines) if line.strip() == "검사 시각(시)")
        self.assertEqual(lines[label].index("검"), hq.width(lines[label + 1].split("10 11")[0]))

    def test_one_agency_by_number_and_name(self):
        _, text = self.run_with("1", "", "", "기관b", "1", "q")
        self.assertIn("· 기관B · 마운트 1개", text)
        self.assertNotIn("AAAA-RTCM32", text.split("· 기관B ·")[1])

    def test_past_day_uses_history_until_that_day(self):
        _, text = self.run_with("gnssdata", "2026-12-05", "", "전체", "", "q")
        self.assertIn("[gnssdata] 2026-12-05 · 전체", text)
        self.assertNotIn("미수신 시작", text)

    def test_period_shows_day_columns_with_problem_counts(self):
        _, text = self.run_with("gnssdata", "12/05", "20261205", "2026-12-06", "", "", "q")
        self.assertIn("YYYY-MM-DD 형식으로 입력하세요.", text)
        self.assertIn("[gnssdata] 2026-12-05 ~ 2026-12-06 · 전체 · 마운트 3개", text)
        self.assertIn("날짜(월-일)", text)
        self.assertRegex(text, r"관측소\s+마운트\s+12-05 12-06")
        self.assertRegex(text, r"AAAA-RTCM32\s+O     1\s+미수신 시작 2026-12-06 11:00")
        self.assertRegex(text, r"BBBB-RTCM32\s+O     2\s+미수신 시작 2026-12-06 10:00")
        self.assertRegex(text, r"(?m)CCCC-RTCM32\s+O     1$")

    def test_period_without_records_asks_again(self):
        _, text = self.run_with("gnssdata", "2026-11-01", "2026-11-30", "", "", "", "", "q")
        self.assertIn("2026-11-01 ~ 2026-11-30에는 검사 기록이 없습니다.", text)
        self.assertIn("[gnssdata] 2026-12-06 · 전체", text)

    def test_start_after_end_warns_and_quits(self):
        code, text = self.run_with("gnssdata", "2026-12-06", "2026-12-05", "", "", "q")
        self.assertEqual(code, 1)
        self.assertIn("[경고] 시작일(2026-12-06)이 종료일(2026-12-05)보다 늦습니다. 조회를 끝냅니다.", text)
        self.assertNotIn("기관을 고르세요.", text)

    def test_normalize_date(self):
        self.assertEqual(hq.normalize_date("2026-12-06"), "2026-12-06")
        self.assertEqual(hq.normalize_date("20261206"), "2026-12-06")
        for bad in ("2026-1206", "26-12-06", "2026/12/06", "abcd-ef-gh", "2026-02-30", "2026-1-6"):
            self.assertEqual(hq.normalize_date(bad), "", bad)

    def test_problems_only_includes_recovered_and_hides_always_ok(self):
        self.store.save("gnssdata", "2026-12-06 12:00",
                        {"DDDD-RTCM32": MountResult("DDDD-RTCM32", "양호")})
        _, text = self.run_with("gnssdata", "", "", "", "2", "q")
        result = text.split("· 이상만 ·")[1]
        self.assertIn("마운트 3/4개", text)
        self.assertIn("AAAA-RTCM32", result)
        self.assertIn("CCCC-RTCM32", result)   # 10시 오류 → 11시 복구도 보인다
        self.assertNotIn("DDDD-RTCM32", result)
        # 집계는 필터와 관계없이 기관 전체 기준
        self.assertIn("== 소속미확인 (마지막 검사 기준 양호 2 / 이상 0) ==", result)

    def test_problems_only_by_name_with_no_problems(self):
        _, text = self.run_with("seoul", "", "", "", "이상만", "q")
        self.assertIn("마운트 0/1개", text)
        self.assertIn("기간 중 양호가 아니었던 마운트가 없습니다.", text)

    def test_invalid_answer_asks_again_and_eof_quits(self):
        code, text = self.run_with("9", "nothing")
        self.assertEqual(code, 0)
        self.assertEqual(text.count("목록의 번호나 이름을 입력하세요."), 2)
        self.assertIn("조회를 끝냅니다.", text)

    def test_empty_db(self):
        empty = HistoryStore(Path(self.temp.name) / "none.sqlite3")
        out = []
        self.assertEqual(hq.run_interactive(empty, answers(), out.append), 1)
        self.assertFalse(empty.db_path.exists())

    def test_korean_width_padding(self):
        self.assertEqual(hq.width("에이A"), 5)
        self.assertEqual(hq.pad("에이", 6), "에이  ")

    def test_db_option_runs_query_without_config(self):
        import liveness_main as lm
        with mock.patch.object(lm, "setup_logging"), \
             mock.patch.object(lm, "load_config") as load, \
             mock.patch.object(lm, "build_history_store", return_value=self.store), \
             mock.patch("history_query.run_interactive", return_value=0) as run, \
             mock.patch("sys.argv", ["liveness_main.py", "--db"]):
            with self.assertRaises(SystemExit) as exit_:
                lm.main()
        self.assertEqual(exit_.exception.code, 0)
        run.assert_called_once_with(self.store)
        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
