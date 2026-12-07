"""캐스터 반복 실행과 장애 격리 테스트. 네트워크·실제 엑셀을 사용하지 않는다."""

import unittest
import tempfile
from pathlib import Path
from unittest import mock

import liveness_main as lm
from config_loader import CasterConfig
from liveness_checker import MountResult


def caster(name):
    return CasterConfig(name=name, host=f"{name}.example", port=2101, user="u", password="p")


def results(*statuses):
    return {
        f"M{i:03d}-RTCM32": MountResult(mountpoint=f"M{i:03d}-RTCM32", status=s)
        for i, s in enumerate(statuses)
    }


class ParseArgumentsTests(unittest.TestCase):
    def test_options_and_filters(self):
        o = lm.parse_arguments(
            ["--caster", "gnssdata,seoul", "--caster", "nmpnt", "--mail",
             "--source", "FILE", "--protocol", "all", "ANHN", "BOEN-RTCM32"]
        )
        self.assertEqual(o.casters, ["gnssdata", "seoul", "nmpnt"])
        self.assertTrue(o.send_mail)
        self.assertEqual(o.mount_source, "file")
        self.assertEqual(o.protocol_mode, "all")
        self.assertEqual(o.filters, ["ANHN", "BOEN-RTCM32"])
        self.assertFalse(o.save_excel)
        self.assertTrue(lm.parse_arguments(["--excel"]).save_excel)

    def test_errors(self):
        for args in (["--caster"], ["--caster", ", ,"], ["--caster", "--mail"], ["--loop", "0"], ["--source", "x"], ["--unknown"]):
            with self.assertRaises(ValueError, msg=args):
                lm.parse_arguments(args)


class SelectCastersTests(unittest.TestCase):
    def test_all_when_not_specified(self):
        casters = [caster("gnssdata"), caster("seoul")]
        self.assertEqual(lm.select_casters(casters, []), casters)

    def test_select_case_insensitive_keeps_config_order(self):
        casters = [caster("gnssdata"), caster("seoul"), caster("nmpnt")]
        picked = lm.select_casters(casters, ["NMPNT", "gnssdata"])
        self.assertEqual([c.name for c in picked], ["gnssdata", "nmpnt"])

    def test_unknown_name_rejected(self):
        with self.assertRaises(ValueError):
            lm.select_casters([caster("gnssdata")], ["seoul"])


class MountSourceTests(unittest.TestCase):
    def test_seoul_always_uses_local_mounts_and_read_only_metadata(self):
        checker = mock.Mock()
        with tempfile.TemporaryDirectory() as directory:
            mount_file = Path(directory) / "seoul.txt"
            mount_file.write_text("DBON-RTCM32\nGANS-RTCM32\n", encoding="utf-8")
            metadata_file = Path(directory) / "seoul.json"
            metadata = '{"DBON": {"station_name": "도봉", "agency": "도봉"}}'
            metadata_file.write_text(metadata, encoding="utf-8")
            with mock.patch.dict(lm.LIVENESS_CONFIG, MOUNTS_DIR=directory, METADATA_DIR=directory):
                for source in (None, "auto", "caster", "file"):
                    with self.subTest(source=source):
                        self.assertEqual(
                            lm.resolve_mounts(checker, "seoul", source),
                            (["DBON-RTCM32", "GANS-RTCM32"], lm.SOURCE_LOCAL),
                        )
                self.assertEqual(
                    lm.sync_station_metadata("seoul", ["DBON-RTCM32", "GANS-RTCM32"]),
                    {"DBON": {"station_name": "도봉", "agency": "도봉"}},
                )
                self.assertEqual(metadata_file.read_text(encoding="utf-8"), metadata)
                mount_file.unlink()
                self.assertEqual(lm.resolve_mounts(checker, "seoul", "caster"), ([], ""))
        checker.fetch_mountpoints.assert_not_called()

    def test_nmpnt_uses_local_file_in_auto_mode(self):
        checker = mock.Mock()
        mounts = ["ANHN_RTCM23", "DBON-RTCM23"]
        with mock.patch.object(lm.mount_cache, "read_mounts", return_value=mounts) as read:
            for source in (None, "auto"):
                with self.subTest(source=source):
                    self.assertEqual(
                        lm.resolve_mounts(checker, "nmpnt", source),
                        (mounts, lm.SOURCE_LOCAL),
                    )
        self.assertEqual(read.call_args.args[0].name, "nmpnt.txt")
        checker.fetch_mountpoints.assert_not_called()

    def test_explicit_nmpnt_sourcetable_lookup_preserves_local_file(self):
        checker = mock.Mock()
        checker.fetch_mountpoints.return_value = ["DBON_RTCM23"]
        with mock.patch.object(lm.mount_cache, "write_mounts") as write:
            self.assertEqual(
                lm.resolve_mounts(checker, "nmpnt", "caster"),
                (["DBON_RTCM23"], lm.SOURCE_SOURCETABLE),
            )
        checker.fetch_mountpoints.assert_called_once_with()
        write.assert_not_called()


class RunAllIsolationTests(unittest.TestCase):
    def test_list_exception_does_not_stop_next_caster(self):
        checker = mock.Mock()
        with mock.patch.object(lm, "build_checker", side_effect=[RuntimeError("first failed"), checker]), mock.patch.object(
            lm, "resolve_mounts", return_value=(["ANHN-RTCM32"], lm.SOURCE_SOURCETABLE)
        ) as resolve, mock.patch.object(lm, "sync_station_metadata"):
            self.assertFalse(lm.list_mounts([caster("first"), caster("second")], lm.Options()))
        self.assertEqual(resolve.call_args.args[1], "second")

    def test_exception_in_one_caster_does_not_stop_others(self):
        good = lm.CasterOutcome(name="seoul", results=results("양호"), check_time="t",
                                mount_source=lm.SOURCE_SOURCETABLE, excel_path="x.xlsx")

        def fake_run(c, options):
            if c.name == "gnssdata":
                raise RuntimeError("boom")
            return good

        with mock.patch.object(lm, "run_caster", side_effect=fake_run):
            outcomes = lm.run_all([caster("gnssdata"), caster("seoul")], lm.Options())

        self.assertEqual([o.name for o in outcomes], ["gnssdata", "seoul"])
        self.assertIn("boom", outcomes[0].error)
        self.assertFalse(outcomes[0].ok)
        self.assertTrue(outcomes[1].ok)


class RunCasterTests(unittest.TestCase):
    def setUp(self):
        self.checker = mock.Mock()
        self.checker.check_all.return_value = results("양호", "무데이터")
        self.writer = mock.Mock(output_path="out/생존현황_gnssdata.xlsx")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = lm.history_store.HistoryStore(Path(self.temp.name) / "h.sqlite3")
        patches = [
            mock.patch.object(lm, "build_checker", return_value=self.checker),
            mock.patch.object(lm, "build_writer", return_value=self.writer),
            mock.patch.object(lm, "build_history_store", return_value=self.store),
            mock.patch.object(lm, "sync_station_metadata", return_value={}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_with_mounts(self, mounts, source=lm.SOURCE_SOURCETABLE, options=None):
        with mock.patch.object(lm, "resolve_mounts", return_value=(mounts, source)):
            return lm.run_caster(caster("gnssdata"), options or lm.Options(save_excel=True))

    def test_default_skips_excel_but_records_history(self):
        o = self.run_with_mounts(["M000-RTCM32", "M001-RTCM32"], options=lm.Options())
        self.writer.write.assert_not_called()
        self.assertIsNone(o.excel_path)
        self.assertTrue(o.ok)
        self.assertEqual(self.store.missing_since("gnssdata"), {"M001-RTCM32": o.check_time})

    def test_success(self):
        o = self.run_with_mounts(["M000-RTCM32", "M001-RTCM32"])
        self.assertTrue(o.ok)
        self.assertEqual(o.excel_path, "out/생존현황_gnssdata.xlsx")
        self.assertEqual(len(o.results), 2)

    def test_missing_since_filled_from_history(self):
        o = self.run_with_mounts(["M000-RTCM32", "M001-RTCM32"])
        self.assertEqual(o.results["M000-RTCM32"].missing_since, "")
        self.assertEqual(o.results["M001-RTCM32"].missing_since, o.check_time)
        self.assertEqual(o.history_error, "")

    def test_history_failure_keeps_excel_and_results(self):
        with mock.patch.object(lm, "build_history_store", side_effect=OSError("db locked")):
            o = self.run_with_mounts(["M000-RTCM32", "M001-RTCM32"])
        self.assertIn("db locked", o.history_error)
        self.assertEqual(o.excel_path, "out/생존현황_gnssdata.xlsx")
        self.assertTrue(o.ok)

    def test_excel_failure_keeps_results(self):
        self.writer.write.side_effect = PermissionError("파일이 열려 있음")
        o = self.run_with_mounts(["M000-RTCM32", "M001-RTCM32"])
        self.assertFalse(o.ok)
        self.assertIsNone(o.excel_path)
        self.assertIn("PermissionError", o.excel_error)
        self.assertEqual(len(o.results), 2)
        self.assertTrue(o.check_time)

    def test_writer_creation_failure_keeps_results(self):
        with mock.patch.object(lm, "build_writer", side_effect=OSError("creation failed")):
            o = self.run_with_mounts(["M000-RTCM32", "M001-RTCM32"])
        self.assertEqual(len(o.results), 2)
        self.assertIn("creation failed", o.excel_error)
        self.assertIsNone(o.excel_path)
        self.assertFalse(o.ok)

    def test_no_mounts_is_error_without_check(self):
        o = self.run_with_mounts([], source="")
        self.assertIn("마운트 목록", o.error)
        self.checker.check_all.assert_not_called()
        self.writer.write.assert_not_called()

    def test_filter_without_match_is_error(self):
        o = self.run_with_mounts(["M000-RTCM32"], options=lm.Options(filters=["ZZZZ"], save_excel=True))
        self.assertIn("필터", o.error)
        self.checker.check_all.assert_not_called()

    def test_metadata_synced_with_full_list_before_filter(self):
        metadata = {"M000": {"agency": "서울시"}}
        with mock.patch.object(lm, "sync_station_metadata", return_value=metadata) as sync:
            outcome = self.run_with_mounts(
                ["M000-RTCM32", "XXXX-RTCM32"], options=lm.Options(filters=["M000"], save_excel=True)
            )
        self.assertEqual(sync.call_args.args[1], ["M000-RTCM32", "XXXX-RTCM32"])
        self.assertEqual(self.checker.check_all.call_args.args[0], ["M000-RTCM32"])
        self.assertEqual(outcome.available_mounts, ["M000-RTCM32", "XXXX-RTCM32"])
        self.assertEqual(outcome.station_metadata, metadata)

    def test_cache_source_recorded(self):
        o = self.run_with_mounts(["M000-RTCM32"], source=lm.SOURCE_CACHE)
        self.assertEqual(o.mount_source, lm.SOURCE_CACHE)


class ExcelPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_casters_use_separate_files_and_keep_history(self):
        from openpyxl import load_workbook

        with mock.patch.dict(lm.LIVENESS_CONFIG, {"OUTPUT_DIR": self.temp.name}):
            first = lm.build_writer("first", {})
            second = lm.build_writer("second", {})
            first.write(results("양호"), "2026-11-25 10:00")
            second.write(results("오류"), "2026-11-25 10:00")
            first.write(results("무데이터"), "2026-11-25 11:00")
        for writer, expected in [(first, ["무데이터", "양호"]), (second, ["오류"])]:
            wb = load_workbook(writer.output_path)
            try:
                ws = wb["RTCM32"]
                self.assertEqual([ws.cell(2, c).value for c in range(5, 5 + len(expected))], expected)
            finally:
                wb.close()

    def test_save_and_replace_failure_preserve_existing_bytes(self):
        from liveness_excel_writer import LivenessExcelWriter

        writer = LivenessExcelWriter(self.temp.name, "history.xlsx")
        writer.write(results("양호"), "2026-11-25 10:00")
        before = Path(writer.output_path).read_bytes()
        for target in ["openpyxl.workbook.workbook.Workbook.save", "liveness_excel_writer.os.replace"]:
            with self.subTest(target=target), mock.patch(target, side_effect=OSError("disk failure")):
                with self.assertRaises(OSError):
                    writer.write(results("오류"), "2026-11-25 11:00")
            self.assertEqual(Path(writer.output_path).read_bytes(), before)
            self.assertEqual(list(Path(self.temp.name).glob(".liveness-*.xlsx")), [])


class StatusMeaningTests(unittest.TestCase):
    def test_503_is_no_data_and_not_retried(self):
        from ntrip import policy
        status, detail, retryable = policy.decide_response(503, False)
        self.assertEqual(status, "무데이터")
        self.assertIn("503", detail)
        self.assertIn("기준국 데이터 없음", detail)
        self.assertFalse(retryable)
        self.assertNotIn(503, policy.RETRYABLE_HTTP_CODES)


class LoadSettingsTests(unittest.TestCase):
    """캐스터별 max_workers / interval / retry 적용."""

    def test_defaults_when_not_set(self):
        checker = lm.build_checker(caster("gnssdata"))
        self.assertEqual(checker.max_workers, lm.LIVENESS_CONFIG["MAX_WORKERS"])
        self.assertEqual(checker.retry_count, lm.LIVENESS_CONFIG["RETRY_COUNT"])
        self.assertEqual(checker.connect_interval, lm.LIVENESS_CONFIG["CONNECT_INTERVAL"])

    def test_caster_values_override_defaults(self):
        nmpnt = CasterConfig(
            name="nmpnt", host="nmpnt.example", port=2101, user="u", password="p",
            max_workers=1, interval=0.5, retry=0,
        )
        checker = lm.build_checker(nmpnt)
        self.assertEqual((checker.max_workers, checker.connect_interval, checker.retry_count), (1, 0.5, 0))

    def test_interval_spaces_connection_starts(self):
        from ntrip.checker import NtripLivenessChecker
        checker = NtripLivenessChecker("h.example", 2101, connect_interval=0.5)
        with mock.patch("ntrip.checker.time.monotonic", return_value=100.0), \
                mock.patch("ntrip.checker.time.sleep") as sleep:
            for _ in range(3):
                checker._wait_connect_slot()
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.5, 1.0])

    def test_zero_interval_never_sleeps(self):
        from ntrip.checker import NtripLivenessChecker
        checker = NtripLivenessChecker("h.example", 2101)
        with mock.patch("ntrip.checker.time.sleep") as sleep:
            checker._wait_connect_slot()
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
