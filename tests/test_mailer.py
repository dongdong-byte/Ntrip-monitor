"""요약 메일 작성·발송 테스트. 실제 SMTP 서버에 접속하지 않는다."""

import smtplib
import ssl
import tempfile
import unittest
from email import message_from_bytes
from email.policy import default
from pathlib import Path
from unittest import mock

import liveness_main as lm
from config_loader import CasterConfig, SmtpConfig
from liveness_checker import MountResult
import mail_report
from liveness_mailer import LivenessMailer
from mail_report import build_report

SMTP = SmtpConfig(user="sender@example.com", password="pw", mail_to=["to@example.com"])


def res(**statuses):
    return {
        m: MountResult(mountpoint=m, status=s, detail=f"d-{m}")
        for m, s in statuses.items()
    }


def outcome(name="gnssdata", results=None, **kw):
    base = dict(name=name, results=results or {}, check_time="2026-11-25 17:03",
                mount_source="Sourcetable")
    base.update(kw)
    return lm.CasterOutcome(**base)


class BuildReportTests(unittest.TestCase):
    def test_normal_single_caster(self):
        o = outcome(results={
            "ANHN-RTCM32": MountResult("ANHN-RTCM32", "양호"),
            "GGEO-RTCM32": MountResult("GGEO-RTCM32", "무데이터", detail="HTTP 503 (기준국 데이터 없음)"),
            "MKPO-RTCM32": MountResult("MKPO-RTCM32", "미등록", detail="HTTP 404"),
            "A-RTCM32": MountResult("A-RTCM32", "오류", detail="연결 실패"),
        }, excel_path="x.xlsx")
        subject, body = build_report([o], "2026-11-25 17:00")
        self.assertEqual(
            subject,
            "NTRIP Caster 현황) Source 1 / 4 || Client - @ 2026년 11월 25일 (수) 17:00",
        )
        self.assertTrue(body.startswith("O 점검 실행시각 : 2026-11-25 (수) 17:00"))
        self.assertIn("GNSSdata 데이터 통합 센터 | 3 | - | 4 | - | -", body)
        self.assertIn("O Caster별 Source 미수신 현황", body)
        self.assertIn("소속 미확인 :", body)
        for mount, result in o.results.items():
            self.assertIn(f"{mount} · {result.status}", body)
        self.assertNotIn("확인 필요", body)

    def test_all_alive(self):
        o = outcome(results={"ANHN-RTCM32": MountResult("ANHN-RTCM32", "양호")}, excel_path="x")
        _, body = build_report([o], "t")
        self.assertIn("GNSSdata 데이터 통합 센터 | 0 | - | 1 | - | -", body)

    def test_no_data_only_does_not_report_all_alive(self):
        o = outcome(results=res(**{"GGEO-RTCM32": "무데이터"}))
        subject, body = build_report([o], "t")
        self.assertTrue(subject.startswith("장애 : Source 수신 불량 --"))
        self.assertIn("GNSSdata 데이터 통합 센터 | 1 | - | 1 | - | -", body)

    def test_problem_station_detail_uses_o_x_and_dash(self):
        o = outcome(
            results=res(**{
                "ANSG-RTCM23": "오류",
                "ANSG-RTCM30": "양호",
                "ANSG-RTCM32": "양호",
            }),
            station_metadata={
                "ANSG": {"station_name": "안성", "agency": "국토지리정보원"},
            },
        )
        _, body = build_report([o], "t")
        self.assertIn(
            "안성 | ANSG | X | O | O | - | - | 국토지리정보원",
            body,
        )

    def test_agency_summary_lists_station_names(self):
        o = outcome(
            results=res(**{
                "ANSG-RTCM23": "무데이터", "ANSG-RTCM32": "양호",
                "BOEN-RTCM32": "양호", "CHJU-RTCM32": "양호",
            }),
            station_metadata={
                "ANSG": {"station_name": "안성", "agency": "국토지리정보원"},
                "BOEN": {"station_name": "보은", "agency": "국토지리정보원"},
                "CHJU": {"agency": "국토지리정보원"},
            },
        )
        _, body = build_report([o], "t")
        self.assertIn("국토지리정보원 | 1/4 | ANSG | ANSG, BOEN, CHJU", body)
        html = mail_report.build_html_report([o], "t")
        self.assertIn("ANSG, BOEN, CHJU", html)

    def test_agency_notice_when_all_mounts_are_unhealthy(self):
        statuses = {
            "AA-RTCM30": "오류", "AA-RTCM32": "무데이터", "BB-RTCM32": "미등록",
            "AA-BINEX": "무데이터", "CC-RTCM32": "양호", "DD-RTCM32": "오류",
        }
        o = outcome(
            results=res(**statuses), available_mounts=list(statuses),
            station_metadata={
                "AA": {"agency": "서울시"}, "BB": {"agency": "서울시"},
                "CC": {"agency": "다른 기관"},
            },
        )
        subject, body = build_report([o], "t")
        self.assertTrue(subject.startswith("NTRIP Caster 현황)"))
        top = body.split("O Caster별 Source")[0]
        self.assertIn(
            "GNSSdata 데이터 통합 센터 : 서울시 검사 대상 4개 모두 이상. 점검 바랍니다.", top,
        )
        self.assertEqual(top.count("점검 바랍니다."), 1)

    def test_agency_notice_requires_every_mount_to_have_a_problem(self):
        for statuses in (
            {"AA-RTCM30": "오류", "AA-RTCM32": "오류", "BB-BINEX": "양호"},
            {"AA-RTCM30": "오류", "AA-RTCM32": "오류"},
        ):
            with self.subTest(statuses=statuses):
                o = outcome(
                    results=res(**statuses),
                    available_mounts=["AA-RTCM30", "AA-RTCM32", "BB-BINEX"],
                    station_metadata={"AA": {"agency": "서울시"}, "BB": {"agency": "서울시"}},
                )
                subject, body = build_report([o], "t")
                self.assertNotIn("확인 필요", subject)
                self.assertNotIn("점검 바랍니다.", body)

    def test_notices_put_on_top_and_subject_flagged(self):
        outcomes = [
            outcome("gnssdata", results={"A-RTCM32": MountResult("A-RTCM32", "양호")},
                    excel_error="PermissionError: 열려 있음", mount_source="보조 목록"),
            outcome("seoul", error="검사할 마운트 목록을 확보하지 못함"),
        ]
        subject, body = build_report(outcomes, "t")
        self.assertTrue(subject.startswith("NTRIP Caster 현황)"))
        top = body.split("O Caster별 Source")[0]
        self.assertIn("GNSSdata 데이터 통합 센터 엑셀 저장 실패 → 이번 결과는 첨부하지 않음", top)
        self.assertIn("GNSSdata 데이터 통합 센터 보조 목록으로 검사함", top)
        self.assertIn("서울시 검사 불가: 검사할 마운트 목록을 확보하지 못함", top)
        self.assertIn("1. GNSSdata 데이터 통합 센터", body)
        self.assertIn("2. 서울시\n검사 불가", body)
        # 검사 결과는 엑셀 저장 실패와 무관하게 집계
        self.assertIn("GNSSdata 데이터 통합 센터 | 0 | - | 1 | - | -", body)

    def test_all_casters_failed(self):
        subject, body = build_report([outcome("gnssdata", error="예외")], "t")
        self.assertIn("Source 0 / 0", subject)
        self.assertIn("검사 불가 : 예외", body)


class SendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.xlsx = Path(self.temp.name) / "생존현황_gnssdata.xlsx"
        self.xlsx.write_bytes(b"PK fake xlsx")

    def send(self, outcomes, *, attach_excel=True, **smtp_side_effect):
        with mock.patch("liveness_mailer.smtplib.SMTP") as smtp_cls:
            server = smtp_cls.return_value.__enter__.return_value
            server.send_message.return_value = {}
            for name, effect in smtp_side_effect.items():
                getattr(server, name).side_effect = effect
            ok = LivenessMailer(SMTP).send_report(
                outcomes, "2026-11-25 17:00", attach_excel=attach_excel
            )
        return ok, smtp_cls, server

    def test_naverworks_starttls_login_and_attachment(self):
        outcomes = [
            outcome("gnssdata", res(**{"A-RTCM32": "양호"}), excel_path=str(self.xlsx)),
            outcome("seoul", res(**{"B-RTCM32": "양호"}), excel_error="x"),  # 첨부 제외
        ]
        ok, smtp_cls, server = self.send(outcomes)
        self.assertTrue(ok)
        smtp_cls.assert_called_once_with("smtp.worksmobile.com", 587, timeout=30.0)
        server.starttls.assert_called_once()
        context = server.starttls.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        server.login.assert_called_once_with("sender@example.com", "pw")

        msg = server.send_message.call_args.args[0]
        parsed = message_from_bytes(msg.as_bytes(), policy=default)
        self.assertEqual(parsed["To"], "to@example.com")
        names = [p.get_filename() for p in parsed.iter_attachments()]
        self.assertEqual(names, ["생존현황_gnssdata.xlsx"])  # 한글 파일명 보존
        self.assertIn("Source 2 / 2", parsed["Subject"])
        self.assertEqual(parsed.get_content_type(), "multipart/mixed")
        self.assertEqual(parsed.get_payload(0).get_content_type(), "multipart/alternative")
        self.assertIn("요약", parsed.get_body(preferencelist=("plain",)).get_content())
        html = parsed.get_body(preferencelist=("html",)).get_content()
        self.assertIn("소속 미확인", html)
        self.assertIn("A-RTCM32 · 양호", html)
        self.assertIn("<table", html)

    def test_mail_bodies_group_all_formats_by_agency_without_attachment(self):
        ok, _, server = self.send([
            outcome("caster<&>", results=res(**{
                "OK-RTCM32": "양호", "OK-BINEX": "무데이터",
                "ER-RTCM32": "오류", "ER-BINEX": "무데이터",
                "GOOD-RTCM32": "양호", "YNJU_RTCM30": "미등록",
            }), station_metadata={
                "OK": {"agency": "기관 <A>"}, "ER": {"agency": "기관 B"},
                "GOOD": {"agency": "기관 C"},
            }),
            outcome("seoul", error="연결 실패 <timeout>"),
            outcome("nmpnt", error="연결 실패"),
        ])
        self.assertTrue(ok)
        msg = server.send_message.call_args.args[0]
        self.assertEqual(msg.get_content_type(), "multipart/alternative")
        self.assertEqual(list(msg.iter_attachments()), [])
        html = msg.get_body(preferencelist=("html",)).get_content()
        for value in (
            "caster&lt;&amp;&gt;", "검사 불가", "연결 실패 &lt;timeout&gt;",
        ):
            self.assertIn(value, html)
        self.assertIn("Source (Mount Point)", html)
        self.assertIn('colspan="2"', html)
        self.assertRegex(html, r"기관 &lt;A&gt;</th><td[^>]*><strong>1</strong></td><td[^>]*>2</td><td[^>]*>OK</td><td[^>]*>OK</td></tr>")
        self.assertRegex(html, r"<h3[^>]*>1\. caster&lt;&amp;&gt;</h3>")
        self.assertNotIn("max-width", html)
        self.assertIn("2. 서울시</h3>", html)
        self.assertIn("3. 국립해양측위정보원</h3>", html)
        self.assertRegex(html, r"<li[^>]*>국립해양측위정보원 검사 불가: 연결 실패</li>")
        self.assertRegex(html, r"기관 B</th><td[^>]*><strong>2</strong></td><td[^>]*>2</td><td[^>]*>ER</td><td[^>]*>ER</td></tr>")
        self.assertRegex(html, r"기관 C</th><td[^>]*><strong>0</strong></td><td[^>]*>1</td><td[^>]*>-</td><td[^>]*>GOOD</td></tr>")
        self.assertIn("<strong>소속 미확인 :</strong> YNJU_RTCM30 · 미등록", html)
        self.assertNotIn("소속미확인</th>", html)
        plain = msg.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("기관 <A> | 1/2 | OK | OK", plain)
        self.assertIn("소속 미확인 : YNJU_RTCM30 · 미등록", plain)
        self.assertNotIn("GOOD-RTCM32", html)
        self.assertNotIn("GOOD-RTCM32", plain)
        self.assertNotIn("<timeout>", html)

    def test_attachment_can_be_disabled_for_saved_excel(self):
        o = outcome(results=res(**{"ANHN-RTCM32": "양호"}), excel_path=str(self.xlsx))
        with mock.patch.object(LivenessMailer, "_attach") as attach:
            ok, _, server = self.send([o], attach_excel=False)

        self.assertTrue(ok)
        attach.assert_not_called()
        msg = server.send_message.call_args.args[0]
        self.assertEqual(list(msg.iter_attachments()), [])
        self.assertIsNotNone(msg.get_body(preferencelist=("html",)))
        plain = msg.get_body(preferencelist=("plain",)).get_content()
        self.assertNotIn("※ 첨부", plain)
        self.assertEqual(self.xlsx.read_bytes(), b"PK fake xlsx")

    def test_auth_failure_returns_false(self):
        ok, _, _ = self.send(
            [outcome(results=res(**{"A-RTCM32": "양호"}))],
            login=smtplib.SMTPAuthenticationError(535, b"auth failed"),
        )
        self.assertFalse(ok)

    def test_network_failure_returns_false(self):
        with mock.patch("liveness_mailer.smtplib.SMTP", side_effect=OSError("no route")):
            ok = LivenessMailer(SMTP).send_report([outcome(error="x")], "t")
        self.assertFalse(ok)

    def test_missing_attachment_sends_notice_and_returns_failure(self):
        ok, _, server = self.send(
            [outcome(results=res(**{"A-RTCM32": "양호"}), excel_path=str(self.xlsx) + ".gone")]
        )
        self.assertFalse(ok)
        msg = server.send_message.call_args.args[0]
        self.assertEqual(list(msg.iter_attachments()), [])
        self.assertIn("첨부 실패", msg["Subject"])
        self.assertIn(".gone", msg.get_body(preferencelist=("plain",)).get_content())

    def test_missing_attachment_keeps_other_attachment(self):
        ok, _, server = self.send([
            outcome("first", res(**{"A": "양호"}), excel_path=str(self.xlsx)),
            outcome("second", res(**{"B": "양호"}), excel_path=str(self.xlsx) + ".gone"),
        ])
        self.assertFalse(ok)
        msg = server.send_message.call_args.args[0]
        self.assertEqual(len(list(msg.iter_attachments())), 1)
        self.assertIn("첨부 실패", msg.get_body(preferencelist=("plain",)).get_content())
        html = msg.get_body(preferencelist=("html",)).get_content()
        self.assertIn("첨부 실패", html)
        self.assertIn("Caster별 Source 미수신 현황", html)

    def test_partial_recipient_refusal_returns_failure(self):
        ok, _, server = self.send(
            [outcome(error="검사 실패")],
            send_message=lambda msg: {"blocked@example.com": (550, b"denied")},
        )
        self.assertFalse(ok)
        server.send_message.assert_called_once()

    def test_save_failure_never_attaches_stale_path(self):
        ok, _, server = self.send([
            outcome(results=res(**{"A": "양호"}), excel_path=str(self.xlsx), excel_error="disk")
        ])
        self.assertTrue(ok)
        self.assertEqual(list(server.send_message.call_args.args[0].iter_attachments()), [])

    def test_certificate_failure_returns_false_before_login(self):
        ok, _, server = self.send(
            [outcome(error="x")], starttls=ssl.SSLCertVerificationError("invalid certificate")
        )
        self.assertFalse(ok)
        server.login.assert_not_called()
        server.send_message.assert_not_called()

    def test_send_test_mail(self):
        with mock.patch("liveness_mailer.smtplib.SMTP") as smtp_cls:
            server = smtp_cls.return_value.__enter__.return_value
            server.send_message.return_value = {}
            self.assertTrue(LivenessMailer(SMTP).send_test("t"))
        self.assertIn("테스트", server.send_message.call_args.args[0]["Subject"])


class MainExitCodeTests(unittest.TestCase):
    """cron이 실패를 알 수 있도록 종료 코드를 확인한다."""

    def run_main(self, argv, outcomes, mail_ok=True):
        config = mock.Mock(
            casters=[CasterConfig("gnssdata", "h.example", 2101, "u", "p")], smtp=SMTP
        )
        with mock.patch.object(lm, "setup_logging"), \
             mock.patch.object(lm, "load_config", return_value=config), \
             mock.patch.object(lm, "run_all", return_value=outcomes), \
             mock.patch.object(lm, "send_mail", return_value=mail_ok) as send, \
             mock.patch("sys.argv", ["liveness_main.py", *argv]):
            try:
                lm.main()
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, send

    def good(self):
        return [outcome(results=res(**{"A-RTCM32": "양호"}), excel_path="x.xlsx")]

    def test_success_with_mail_has_no_attachment_by_default(self):
        code, send = self.run_main(["--mail"], self.good())
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertFalse(send.call_args.kwargs["attach_excel"])

    def test_excel_flag_attaches(self):
        code, send = self.run_main(["--mail", "--excel"], self.good())
        self.assertEqual(code, 0)
        self.assertTrue(send.call_args.kwargs["attach_excel"])

    def test_no_attachment_flag_is_forwarded_to_mailer(self):
        code, send = self.run_main(["--mail", "--excel", "--no-attachment"], self.good())
        self.assertEqual(code, 0)
        self.assertFalse(send.call_args.kwargs["attach_excel"])

    def test_mail_failure_exits_1(self):
        code, _ = self.run_main(["--mail"], self.good(), mail_ok=False)
        self.assertEqual(code, 1)

    def test_caster_failure_still_mails_and_exits_1(self):
        code, send = self.run_main(["--mail"], [outcome(error="검사 불가")])
        self.assertEqual(code, 1)
        send.assert_called_once()

    def test_no_mail_flag_no_mail(self):
        code, send = self.run_main([], self.good())
        self.assertEqual(code, 0)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
