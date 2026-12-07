"""요약 메일 1통을 발송한다. 내용(제목·본문·HTML)은 mail_report.py가 만든다.

발송 방식: config.ini [smtp] 계정으로 네이버웍스 SMTP(587, STARTTLS)에 로그인해 보낸다.

발송 원칙:
  - 이번 결과 저장에 성공한 엑셀만 첨부한다 (저장 실패 시 과거 파일을 이번 결과처럼 첨부하지 않음)
  - 첨부에 실패하면 제목과 본문 맨 위에 실패 사실을 표시한다
"""

import logging
import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from html import escape
from pathlib import Path
from typing import List

from config_loader import SmtpConfig
# build_report / build_html_report는 기존 호출부 호환을 위해 이 모듈에서도 노출한다.
from mail_report import SUBJECT_PREFIX, build_html_report, build_report  # noqa: F401

logger = logging.getLogger("gnss_crawler")

XLSX_MIME = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class LivenessMailer:
    """책임: 실행 결과 목록 → 요약 메일 1통 발송. 내용은 mail_report가 만든다."""

    def __init__(self, smtp: SmtpConfig, timeout: float = 30.0):
        self.smtp = smtp
        self.timeout = timeout

    # ─────────────────────────────────────────────
    # 발송
    # ─────────────────────────────────────────────
    def send_report(self, outcomes: list, run_time: str, *, attach_excel: bool = True) -> bool:
        """검사 요약 메일을 보낸다. 반환: 발송 성공 여부."""
        subject, body = build_report(outcomes, run_time, attach_excel=attach_excel)
        attachments = []
        if attach_excel:
            attachments = [
                o.excel_path for o in outcomes
                if o.excel_path and not o.error and not o.excel_error
            ]
        return self._send(subject, body, attachments, html_body=build_html_report(outcomes, run_time))

    def send_test(self, run_time: str) -> bool:
        """SMTP 설정 확인용 짧은 메일. 검사·엑셀 없이 발송만 확인한다."""
        subject = f"{SUBJECT_PREFIX} 메일 발송 테스트 {run_time}"
        body = (
            "NTRIP 생존 감시 프로그램의 메일 설정 확인용 테스트 메일입니다.\n"
            f"■ 발송 시각: {run_time}\n"
            f"■ SMTP: {self.smtp.host}:{self.smtp.port} (STARTTLS)\n"
            f"■ 발신: {self.smtp.user}\n"
            "\n※ 이 메일이 보이면 config.ini [smtp] 설정이 정상입니다."
        )
        return self._send(subject, body, [])

    def _send(
        self, subject: str, body: str, attachments: List[str], *, html_body: str = ""
    ) -> bool:
        msg = EmailMessage()
        msg["From"] = self.smtp.user
        msg["To"] = ", ".join(self.smtp.mail_to)
        msg.set_content(body, charset="utf-8")
        if html_body:
            msg.add_alternative(html_body, subtype="html", charset="utf-8")

        failed_attachments = []
        attached_count = 0
        for path in attachments:
            if self._attach(msg, path):
                attached_count += 1
            else:
                failed_attachments.append(Path(path).name)

        if failed_attachments:
            subject = f"[첨부 실패] {subject}"
            notice = "■ 첨부 실패: " + ", ".join(failed_attachments)
            # multipart 전체를 재설정하면 성공한 첨부까지 사라진다.
            text_part = msg.get_body(preferencelist=("plain",))
            text_part.set_content(notice + "\n\n" + body, charset="utf-8")
            if html_body:
                html_part = msg.get_body(preferencelist=("html",))
                html_part.set_content(
                    f'<p style="color:#9a3412"><strong>{escape(notice)}</strong></p>{html_body}',
                    subtype="html", charset="utf-8",
                )
        msg["Subject"] = subject

        try:
            # with 블록: STARTTLS나 로그인 중 실패해도 연결을 닫는다.
            with smtplib.SMTP(
                self.smtp.host, self.smtp.port, timeout=self.timeout
            ) as server:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
                server.login(self.smtp.user, self.smtp.password)
                refused = server.send_message(msg)
                if refused:
                    logger.error(
                        "일부 수신자에게 메일 발송 실패: %s (나머지 수신자는 SMTP 서버가 접수)",
                        ", ".join(refused),
                    )
                    return False
        except smtplib.SMTPAuthenticationError as exc:
            logger.error(
                f"메일 인증 실패: {exc} "
                "(config.ini [smtp] user / password 확인. "
                "네이버웍스 외부 앱 비밀번호를 써야 합니다)"
            )
            return False
        except (smtplib.SMTPException, OSError) as exc:
            logger.error(f"메일 발송 실패: {type(exc).__name__}: {exc}")
            return False

        logger.info(
            f"메일 발송 완료 → {', '.join(self.smtp.mail_to)} "
            f"(첨부 {attached_count}개)"
        )
        return not failed_attachments

    @staticmethod
    def _attach(msg: EmailMessage, path: str) -> bool:
        file_path = Path(path)
        try:
            data = file_path.read_bytes()
        except OSError as exc:
            logger.warning(f"첨부 파일을 읽지 못해 생략: {file_path} ({exc})")
            return False

        if file_path.suffix.lower() == ".xlsx":
            maintype, subtype = XLSX_MIME
        else:
            guessed, _ = mimetypes.guess_type(file_path.name)
            maintype, subtype = (guessed or "application/octet-stream").split("/", 1)

        # add_attachment는 한글 파일명을 RFC 2231 방식으로 인코딩한다.
        msg.add_attachment(
            data, maintype=maintype, subtype=subtype, filename=file_path.name
        )
        return True
