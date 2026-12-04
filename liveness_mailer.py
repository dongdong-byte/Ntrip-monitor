"""검사 결과를 메일 1통으로 요약해 발송한다.

발송 방식: config.ini [smtp] 계정으로 네이버웍스 SMTP(587, STARTTLS)에 로그인해 보낸다.

메일 구성 원칙:
  - 제목과 본문 상단에 한 줄 요약 (수신자가 열자마자 상황 파악)
  - 기관 전체 이상·검사 불가·엑셀 저장 실패·보조 목록 사용은 "확인 필요"에 모은다
  - 본문은 기관별로 검사·양호·이상 건수를 보여준다
  - 소속미확인 마운트는 기관 집계 아래에 이름과 점검 상태를 표시한다
  - 이번 결과 저장에 성공한 엑셀만 첨부한다 (저장 실패 시 과거 파일을 이번 결과처럼 첨부하지 않음)
  - 한글명·소속기관 미등록은 메일에 경고하지 않는다

outcomes 항목은 liveness_main.CasterOutcome과 같은 속성을 가진다:
  name, results, check_time, mount_source, excel_path, error, excel_error
  available_mounts, station_metadata
"""

import logging
import mimetypes
import smtplib
import ssl
from collections import defaultdict
from email.message import EmailMessage
from html import escape
from pathlib import Path
from typing import List, Tuple

from config_loader import SmtpConfig
from liveness_checker import STATUS_ALIVE
from metadata_store import station_code

logger = logging.getLogger("gnss_crawler")

SUBJECT_PREFIX = "[NTRIP Caster 점검 현황]"
CASTER_DISPLAY_NAMES = {
    "gnssdata": "GNSSdata 데이터 통합 센터",
    "seoul": "서울시",
    "nmpnt": "국립해양측위정보원",
}
CACHE_SOURCE_LABEL = "보조 목록"
UNKNOWN_AGENCY = "소속미확인"
XLSX_MIME = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class LivenessMailer:
    """책임: 실행 결과 목록 → 요약 메일 1통 작성·발송."""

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


# ─────────────────────────────────────────────
# 메일 내용 작성 (발송과 분리 → 단위 테스트 가능)
# ─────────────────────────────────────────────
def _caster_display_name(name: str) -> str:
    return CASTER_DISPLAY_NAMES.get(name.lower(), name)


def _group_mounts_by_agency(mounts, outcome) -> dict:
    grouped = defaultdict(list)
    for mount in mounts:
        code = station_code(mount, caster_name=outcome.name)
        agency = outcome.station_metadata.get(code, {}).get("agency", "")
        grouped[agency.strip() or UNKNOWN_AGENCY].append(mount)
    return grouped


def _agency_summary(results, grouped):
    for agency, mounts in sorted(grouped.items()):
        problem_mounts = sorted(mount for mount in mounts if results[mount].status != STATUS_ALIVE)
        yield agency, len(mounts), len(mounts) - len(problem_mounts), problem_mounts


def _unknown_mount_lines(results, mounts):
    return [f"{mount} · {results[mount].status}" for mount in sorted(mounts)]


def _agency_notices(o) -> List[str]:
    """기관의 마운트를 모두 검사했고 전부 이상일 때 점검을 요청한다."""
    display_name = _caster_display_name(o.name)
    mounts_by_agency = _group_mounts_by_agency(o.available_mounts, o)
    mounts_by_agency.pop(UNKNOWN_AGENCY, None)

    notices = []
    for agency, mounts in sorted(mounts_by_agency.items()):
        if all(
            mount in o.results and o.results[mount].status != STATUS_ALIVE
            for mount in mounts
        ):
            notices.append(
                f"{display_name} : {agency} 검사 대상 {len(mounts)}개 모두 이상. 점검 바랍니다."
            )
    return notices


def collect_notices(outcomes: list) -> List[str]:
    """맨 위 '확인 필요'에 올릴 항목. 없으면 빈 목록."""
    notices = []
    for o in outcomes:
        display_name = _caster_display_name(o.name)
        if o.error:
            notices.append(f"{display_name} 검사 불가: {o.error}")
            continue
        notices.extend(_agency_notices(o))
        if o.excel_error:
            notices.append(
                f"{display_name} 엑셀 저장 실패 → 이번 결과는 첨부하지 않음 ({o.excel_error})"
            )
        if o.mount_source == CACHE_SOURCE_LABEL:
            notices.append(
                f"{display_name} 보조 목록으로 검사함 (자동 대체 또는 --source file 지정)"
            )
    return notices


def build_report(outcomes: list, run_time: str, *, attach_excel: bool = True) -> Tuple[str, str]:
    """(제목, 본문)을 만든다."""
    checked = [o for o in outcomes if o.results and not o.error]
    total = sum(len(o.results) for o in checked)
    alive = sum(r.status == STATUS_ALIVE for o in checked for r in o.results.values())
    notices = collect_notices(outcomes)

    caster_label = f"캐스터 {len(outcomes)}개"
    if checked:
        one_liner = (
            f"{caster_label}, 마운트 {total}개 중 양호 {alive}개 / 이상 {total - alive}개"
        )
        subject = f"{SUBJECT_PREFIX} {run_time} — 양호 {alive}/{total}"
    else:
        one_liner = f"{caster_label} 모두 검사하지 못했습니다."
        subject = f"{SUBJECT_PREFIX} {run_time} — 검사 불가"

    if notices:
        subject = f"[확인 필요] {subject}"

    lines = [
        f"■ 요약: {one_liner}",
        f"■ 실행 시각: {run_time}",
        "",
    ]

    if notices:
        lines.append("■ 확인 필요")
        lines.extend(f"  - {n}" for n in notices)
        lines.append("")

    for o in outcomes:
        lines.extend(_caster_section(o))

    if attach_excel:
        lines.append("※ 첨부: 이번 결과가 저장된 캐스터별 누적 엑셀")
    lines.append("※ 본 메일은 NTRIP 생존 검사 프로그램에서 자동 발송되었습니다.")
    return subject, "\n".join(lines)


def _caster_section(o) -> List[str]:
    display_name = _caster_display_name(o.name)
    if o.error or not o.results:
        return [f"=== {display_name} 검사 불가 ===", f"  {o.error or '판별 결과 없음'}", ""]

    grouped = _group_mounts_by_agency(o.results, o)
    unknown = grouped.pop(UNKNOWN_AGENCY, [])
    lines = [
        f"=== {display_name} NTRIP Caster 점검 현황 (요약) ===",
        *(f"  - {agency} · 검사 {total}개 / 양호 {alive}개 / 이상 {len(problem_mounts)}개"
          for agency, total, alive, problem_mounts in _agency_summary(o.results, grouped)),
    ]
    if unknown:
        lines.extend(["", f"■ {UNKNOWN_AGENCY} ({len(unknown)}개)"])
        lines.extend(f"  - {item}" for item in _unknown_mount_lines(o.results, unknown))
    lines.append("")
    return lines


def build_html_report(outcomes: list, run_time: str) -> str:
    """첨부를 열지 않아도 기관별 상태를 확인할 수 있는 본문."""
    header_style = "padding:8px;text-align:left;background:#eaf0f6;color:#172b45;word-break:keep-all"
    cell_style = "padding:8px;border-bottom:1px solid #dce3eb"
    header_cells = "".join(
        f'<th scope="col" style="{header_style}{column_style}">{heading}</th>'
        for heading, column_style in (
            ("기관", ";width:14%"),
            ("마운트 포인트 검사 총수", ";width:16%"),
            ("양호", ";width:5%;white-space:nowrap"),
            ("이상", ";width:5%;white-space:nowrap"),
            ("상세", ""),
        )
    )
    sections = []

    for outcome in outcomes:
        display_name = _caster_display_name(outcome.name)
        sections.append(f"<h2>{escape(display_name)} 기관별 점검 현황</h2>")

        if outcome.error or not outcome.results:
            reason = escape(outcome.error or "판별 결과 없음")
            sections.append(f"<p>검사 불가 · {reason}</p>")
            continue

        grouped = _group_mounts_by_agency(outcome.results, outcome)
        unknown = grouped.pop(UNKNOWN_AGENCY, [])
        if grouped:
            sections.append(
                '<table width="100%" style="border-collapse:collapse;width:100%;font-size:14px">'
                f"<thead><tr>{header_cells}</tr></thead><tbody>"
            )
            for agency, total, alive, problem_mounts in _agency_summary(outcome.results, grouped):
                color = "#9a3412" if problem_mounts else "#166534"
                details = ", ".join(escape(mount) for mount in problem_mounts)
                sections.append(
                    f'<tr><th scope="row" style="{cell_style};text-align:left;word-break:keep-all">'
                    f'{escape(agency)}</th>'
                    f'<td style="{cell_style}">{total}</td><td style="{cell_style}">{alive}</td>'
                    f'<td style="{cell_style};color:{color}"><strong>{len(problem_mounts)}</strong></td>'
                    f'<td style="{cell_style};overflow-wrap:anywhere">{details}</td></tr>'
                )
            sections.append("</tbody></table>")
        if unknown:
            items = "".join(
                f"<li>{escape(item)}</li>" for item in _unknown_mount_lines(outcome.results, unknown)
            )
            sections.append(f"<h3>{UNKNOWN_AGENCY} ({len(unknown)}개)</h3><ul>{items}</ul>")

    notices = collect_notices(outcomes)
    notice_section = ""
    if notices:
        items = "".join(f"<li>{escape(notice)}</li>" for notice in notices)
        notice_section = f'<h2 style="color:#9a3412">확인 필요</h2><ul>{items}</ul>'

    return (
        '<div lang="ko" style="font-family:Arial,sans-serif;color:#172b45;line-height:1.5">'
        '<h1 style="font-size:22px;margin:0">NTRIP 스트림 점검 결과</h1>'
        f"<p>실행 시각 {escape(run_time)}</p>"
        f"{notice_section}{''.join(sections)}</div>"
    )
