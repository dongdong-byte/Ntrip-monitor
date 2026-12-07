"""메일 미리보기 파일 생성 테스트. 메일을 보내지 않는다."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import liveness_main as lm
import mail_preview
from mail_report import build_html_report, build_report


class MailPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sub" / "mail_preview.html"

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_contains_same_subject_and_body_as_mail(self):
        outcomes = mail_preview.sample_outcomes()
        run_time = mail_preview.SAMPLE_RUN_TIME
        path = mail_preview.write_preview(outcomes, run_time, self.path)

        page = path.read_text(encoding="utf-8")
        subject, _ = build_report(outcomes, run_time)
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertIn('<meta charset="utf-8">', page)
        self.assertIn(build_html_report(outcomes, run_time), page)
        self.assertIn(f"<title>{subject}</title>", page)

    def test_sample_covers_every_mail_section(self):
        page = mail_preview.write_preview(
            mail_preview.sample_outcomes(), mail_preview.SAMPLE_RUN_TIME, self.path
        ).read_text(encoding="utf-8")
        for text in ("확인 필요", "모두 이상", "보조 목록", "검사 불가",
                     "소속 미확인", "미수신 관측소 없음", "안성"):
            self.assertIn(text, page)

    def test_subject_is_escaped(self):
        page = mail_preview.render_preview_page("<a&b>", "<p>본문</p>")
        self.assertIn("&lt;a&amp;b&gt;", page)
        self.assertIn("<p>본문</p>", page)

    def test_main_no_open_does_not_launch_browser(self):
        with mock.patch.object(mail_preview, "write_preview", return_value=self.path) as writer, \
             mock.patch.object(mail_preview.webbrowser, "open") as opener, \
             mock.patch("builtins.print"):
            self.assertEqual(mail_preview.main(["--no-open"]), 0)
        writer.assert_called_once()
        opener.assert_not_called()


class PreviewOptionTests(unittest.TestCase):
    def test_parse_preview_flag(self):
        self.assertTrue(lm.parse_arguments(["--preview"]).preview)
        self.assertFalse(lm.parse_arguments([]).preview)


if __name__ == "__main__":
    unittest.main()
