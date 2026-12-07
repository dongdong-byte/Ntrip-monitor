"""메일 내용(제목·텍스트 본문·HTML 본문)을 만든다. 발송은 liveness_mailer.py가 한다.

이 모듈은 SMTP·파일 첨부를 모른다. 같은 결과를 넣으면 같은 문자열이 나오므로
단위 테스트와 미리보기(mail_preview.py)에 그대로 쓴다.

메일 구성 원칙:
  - 제목과 본문 상단에 한 줄 요약 (수신자가 열자마자 상황 파악)
  - 기관 전체 이상·검사 불가·엑셀 저장 실패·보조 목록 사용은 "확인 필요"에 모은다
  - 본문은 기관별로 검사·양호·이상 건수를 보여준다
  - 소속미확인 마운트는 기관 집계 아래에 이름과 점검 상태를 표시한다
  - 한글명·소속기관 미등록은 메일에 경고하지 않는다

outcomes 항목은 liveness_main.CasterOutcome과 같은 속성을 가진다:
  name, results, check_time, mount_source, excel_path, error, excel_error
  available_mounts, station_metadata
"""

import logging
import re
from collections import defaultdict
from datetime import datetime
from html import escape
from typing import List, Tuple

import mail_style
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


WEEKDAYS_KO = ("월", "화", "수", "목", "금", "토", "일")
MOUNT_FORMATS = (
    ("RTCM 2.3", ("RTCM23",)),
    ("RTCM 3.1 / 3.0", ("RTCM31", "RTCM30")),
    ("RTCM 3.2", ("RTCM32",)),
    ("BINEX", ("BINEX",)),
)


def _display_time(run_time: str, *, subject: bool = False) -> str:
    """기존 실행 시각을 대표 요청 형식으로 표시한다."""
    try:
        value = datetime.strptime(run_time, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(run_time)
    weekday = WEEKDAYS_KO[value.weekday()]
    if subject:
        return f"{value.year}년 {value.month}월 {value.day}일 ({weekday}) {value:%H:%M}"
    return f"{value:%Y-%m-%d} ({weekday}) {value:%H:%M}"


def _source_totals(outcomes: list) -> Tuple[int, int]:
    checked = [o for o in outcomes if o.results and not o.error]
    total = sum(len(o.results) for o in checked)
    alive = sum(
        result.status == STATUS_ALIVE
        for outcome in checked
        for result in outcome.results.values()
    )
    return alive, total


def _client_value(outcome, field: str) -> str:
    """Client 수집 로직이 붙기 전에는 대시를 표시한다."""
    value = getattr(outcome, field, None)
    return "-" if value in (None, "") else str(value)


def _missing_since(outcome) -> str:
    """미수신 시작 이력이 아직 없으면 대시를 표시한다."""
    values = [
        getattr(result, "missing_since", "")
        for result in outcome.results.values()
        if result.status != STATUS_ALIVE and getattr(result, "missing_since", "")
    ]
    return min(values) if values else "-"


def _subject(outcomes: list, run_time: str) -> str:
    alive, total = _source_totals(outcomes)
    client_values = [
        getattr(outcome, "client_count", None) for outcome in outcomes
    ]
    client_values = [
        value for value in client_values
        if value not in (None, "")
        and (isinstance(value, (int, float)) or str(value).isdigit())
    ]
    client_text = str(sum(int(value) for value in client_values)) if client_values else "-"
    subject = (
        f"NTRIP Caster 현황) Source {alive} / {total} || Client {client_text} "
        f"@ {_display_time(run_time, subject=True)}"
    )
    if total and alive == 0:
        subject = f"장애 : Source 수신 불량 -- {subject}"
    return subject


def build_report(outcomes: list, run_time: str, *, attach_excel: bool = True) -> Tuple[str, str]:
    """대표 요청안과 같은 순서의 (제목, 텍스트 본문)을 만든다."""
    lines = [
        f"O 점검 실행시각 : {_display_time(run_time)}",
        "O 요약",
        "Caster | Source 미수신 | 미수신 시작 | Source 전체 | Client 현재 접속수 | 어제 동시간 접속수",
    ]
    for outcome in outcomes:
        total = len(outcome.results) if not outcome.error else 0
        alive = sum(r.status == STATUS_ALIVE for r in outcome.results.values())
        lines.append(
            f"{_caster_display_name(outcome.name)} | {total - alive} | "
            f"{_missing_since(outcome)} | {total or '-'} | "
            f"{_client_value(outcome, 'client_count')} | "
            f"{_client_value(outcome, 'previous_client_count')}"
        )

    notices = collect_notices(outcomes)
    if notices:
        lines.extend(["", "O 확인 필요", *(f"  - {notice}" for notice in notices)])

    lines.extend(["", "O Caster별 Source 미수신 현황"])
    for index, outcome in enumerate(outcomes, 1):
        lines.extend(_caster_detail_text(outcome, index))

    if attach_excel:
        lines.extend(["", "※ 첨부: 이번 결과가 저장된 캐스터별 누적 엑셀"])
    lines.append("※ 본 메일은 NTRIP 생존 검사 프로그램에서 자동 발송되었습니다.")
    return _subject(outcomes, run_time), "\n".join(lines)


def _station_groups(outcome, mounts) -> dict:
    grouped = defaultdict(list)
    for mount in mounts:
        code = station_code(mount, caster_name=outcome.name) or mount
        grouped[code].append(mount)
    return dict(grouped)


def _agency_rows(outcome):
    grouped = _group_mounts_by_agency(outcome.results, outcome)
    grouped.pop(UNKNOWN_AGENCY, None)
    for agency, mounts in sorted(grouped.items()):
        stations = _station_groups(outcome, mounts)
        bad_mounts = [m for m in mounts if outcome.results[m].status != STATUS_ALIVE]
        # 요약 표의 관측소 목록은 영문 관측소 코드로 표시한다.
        bad_stations = [
            code for code, station_mounts in sorted(stations.items())
            if any(outcome.results[m].status != STATUS_ALIVE for m in station_mounts)
        ]
        all_stations = sorted(stations)
        yield agency, len(bad_mounts), len(mounts), bad_stations, all_stations


def _station_list_text(labels: List[str]) -> str:
    return ", ".join(labels) if labels else "-"


def _mount_format(mount: str) -> str:
    compact = re.sub(r"[^A-Z0-9]", "", mount.upper())
    for heading, tokens in MOUNT_FORMATS:
        if any(token in compact for token in tokens):
            return heading
    return ""


def _format_mark(outcome, mounts, heading: str) -> str:
    selected = [m for m in mounts if _mount_format(m) == heading]
    if not selected:
        return "-"
    return "O" if all(outcome.results[m].status == STATUS_ALIVE for m in selected) else "X"


def _problem_station_rows(outcome):
    known_mounts = [
        mount for mount in outcome.results
        if (outcome.station_metadata.get(station_code(mount, caster_name=outcome.name) or "", {})
            .get("agency", "").strip())
    ]
    for code, mounts in sorted(_station_groups(outcome, known_mounts).items()):
        if all(outcome.results[m].status == STATUS_ALIVE for m in mounts):
            continue
        metadata = outcome.station_metadata.get(code, {})
        missing_times = [
            getattr(outcome.results[m], "missing_since", "")
            for m in mounts
            if outcome.results[m].status != STATUS_ALIVE
            and getattr(outcome.results[m], "missing_since", "")
        ]
        yield {
            "station_name": metadata.get("station_name") or code,
            "code": code,
            "marks": [_format_mark(outcome, mounts, heading) for heading, _ in MOUNT_FORMATS],
            "missing_since": min(missing_times) if missing_times else "-",
            "agency": metadata.get("agency") or UNKNOWN_AGENCY,
        }


def _unknown_mounts(outcome):
    return [
        mount for mount in sorted(outcome.results)
        if not (outcome.station_metadata.get(
            station_code(mount, caster_name=outcome.name) or "", {}
        ).get("agency", "").strip())
    ]


def _caster_detail_text(outcome, index: int) -> List[str]:
    display_name = _caster_display_name(outcome.name)
    lines = ["", f"{index}. {display_name}"]
    if outcome.error or not outcome.results:
        lines.append(f"검사 불가 : {outcome.error or '판별 결과 없음'}")
        return lines
    lines.extend([
        "요약",
        "기관 | MountPoint 미수신/전체 | 미수신 관측소 | 전체 관측소",
    ])
    for agency, bad_mounts, total_mounts, bad_stations, all_stations in _agency_rows(outcome):
        lines.append(
            f"{agency} | {bad_mounts}/{total_mounts} | "
            f"{_station_list_text(bad_stations)} | {_station_list_text(all_stations)}"
        )
    lines.extend([
        "상세",
        "관측소 | 관측소 코드 | RTCM 2.3 | RTCM 3.1/3.0 | RTCM 3.2 | BINEX | 미수신 시작시간 | 수신기관",
    ])
    rows = list(_problem_station_rows(outcome))
    if rows:
        for row in rows:
            lines.append(" | ".join([
                row["station_name"], row["code"], *row["marks"],
                row["missing_since"], row["agency"],
            ]))
    else:
        lines.append("미수신 관측소 없음")
    unknown = _unknown_mounts(outcome)
    if unknown:
        lines.append(
            f"소속 미확인 : {', '.join(_unknown_mount_lines(outcome.results, unknown))}"
        )
    return lines


def _cell(text, *classes, tag: str = "td", attrs: str = "") -> str:
    """표 칸 1개. text는 이미 escape된 HTML이어야 한다."""
    return f'<{tag}{attrs} class="{" ".join(classes)}">{text}</{tag}>'


def _head(text: str, attrs: str = "") -> str:
    return f'<th{attrs} class="head">{text}</th>'


def _status_class(is_bad) -> str:
    return "bad" if is_bad else "good"


def build_html_report(outcomes: list, run_time: str) -> str:
    """대표 요청안의 요약/캐스터별 상세 표를 HTML 메일로 만든다.

    HTML은 class로 작성하고, 마지막에 mail_style.css 규칙을 style=""로 옮겨 넣는다.
    """
    overview_rows = []
    for outcome in outcomes:
        total = len(outcome.results) if not outcome.error else 0
        alive = sum(r.status == STATUS_ALIVE for r in outcome.results.values())
        missing = total - alive
        overview_rows.append(
            "<tr>"
            + _cell(escape(_caster_display_name(outcome.name)), "cell", "left",
                    tag="th", attrs=' scope="row"')
            + _cell(f"<strong>{missing}</strong>", "cell", _status_class(missing))
            + _cell(escape(_missing_since(outcome)), "cell")
            + _cell(str(total or "-"), "cell")
            + _cell(escape(_client_value(outcome, "client_count")), "cell")
            + _cell(escape(_client_value(outcome, "previous_client_count")), "cell")
            + "</tr>"
        )

    overview = (
        '<table width="100%"><thead><tr>'
        + _head("Caster", ' rowspan="2"')
        + _head("Source (Mount Point)", ' colspan="3"')
        + _head("Client", ' colspan="2"')
        + "</tr><tr>"
        + _head("미수신") + _head("미수신 시작") + _head("전체")
        + _head("현재 접속수") + _head("어제 동시간 접속수")
        + f"</tr></thead><tbody>{''.join(overview_rows)}</tbody></table>"
    )

    sections = []
    for index, outcome in enumerate(outcomes, 1):
        display_name = escape(_caster_display_name(outcome.name))
        sections.append(f"<h3>{index}. {display_name}</h3>")
        if outcome.error or not outcome.results:
            reason = escape(outcome.error or "판별 결과 없음")
            sections.append(f'<p class="bad">검사 불가 · {reason}</p>')
            continue

        agency_rows = []
        for agency, bad_mounts, total_mounts, bad_stations, all_stations in _agency_rows(outcome):
            agency_rows.append(
                "<tr>"
                + _cell(escape(agency), "cell", "left", tag="th", attrs=' scope="row"')
                + _cell(f"<strong>{bad_mounts}</strong>", "cell", _status_class(bad_mounts))
                + _cell(str(total_mounts), "cell")
                + _cell(escape(_station_list_text(bad_stations)),
                        "cell", "left", _status_class(bad_stations))
                + _cell(escape(_station_list_text(all_stations)), "cell", "left")
                + "</tr>"
            )
        sections.append(
            "<h4>요약</h4>"
            '<table width="100%"><thead><tr>'
            + _head("기관", ' rowspan="2"')
            + _head("MountPoint", ' colspan="2"')
            + _head("관측소", ' colspan="2"')
            + "</tr><tr>"
            + _head("미수신") + _head("전체") + _head("미수신") + _head("전체")
            + f"</tr></thead><tbody>{''.join(agency_rows)}</tbody></table>"
        )

        detail_rows = []
        for row in _problem_station_rows(outcome):
            marks = "".join(
                _cell(f"<strong>{mark}</strong>", "cell",
                      {"O": "good", "X": "bad"}.get(mark, "muted"))
                for mark in row["marks"]
            )
            detail_rows.append(
                "<tr>"
                + _cell(escape(row["station_name"]), "cell", "left", tag="th", attrs=' scope="row"')
                + _cell(escape(row["code"]), "cell")
                + marks
                + _cell(escape(row["missing_since"]), "cell", "nowrap")
                + _cell(escape(row["agency"]), "cell", "left")
                + "</tr>"
            )
        if not detail_rows:
            detail_rows.append(
                "<tr>" + _cell("미수신 관측소 없음", "cell", "good", attrs=' colspan="8"') + "</tr>"
            )
        sections.append(
            "<h4>상세</h4>"
            '<table width="100%"><thead><tr>'
            + _head("관측소") + _head("관측소 코드")
            + _head("RTCM<br>2.3") + _head("RTCM<br>3.1 / 3.0")
            + _head("RTCM<br>3.2") + _head("BINEX")
            + _head("미수신 시작시간") + _head("수신기관")
            + f"</tr></thead><tbody>{''.join(detail_rows)}</tbody></table>"
        )

        unknown = _unknown_mounts(outcome)
        if unknown:
            items = ", ".join(
                escape(item) for item in _unknown_mount_lines(outcome.results, unknown)
            )
            sections.append(f"<p><strong>소속 미확인 :</strong> {items}</p>")

    notices = collect_notices(outcomes)
    notice_section = ""
    if notices:
        items = "".join(f"<li>{escape(notice)}</li>" for notice in notices)
        notice_section = (
            '<h2 class="notice-title">※ 확인 필요</h2>'
            f"<ul>{items}</ul>"
        )

    html = (
        '<div lang="ko" class="mail">'
        "<h1>NTRIP Caster 점검 현황</h1>"
        '<p class="run-time"><strong>※ 점검 실행시각 :</strong> '
        f"{escape(_display_time(run_time))}</p>"
        '<h2 class="first">※ 요약</h2>'
        f"{overview}{notice_section}"
        "<h2>※ Caster별 Source 미수신 현황</h2>"
        f"{''.join(sections)}"
        '<p class="footer">※ 본 메일은 NTRIP 생존 검사 프로그램에서 자동 발송되었습니다.</p></div>'
    )
    return _apply_style(html)


def _apply_style(html: str) -> str:
    """mail_style.css를 인라인한다. CSS를 못 읽어도 메일은 (스타일 없이) 보낸다."""
    try:
        sheet = mail_style.load_stylesheet()
    except (OSError, UnicodeError, ValueError) as exc:
        logger.error(f"메일 스타일(mail_style.css) 적용 실패, 스타일 없이 작성: {exc}")
        sheet = mail_style.StyleSheet({}, [])
    return mail_style.inline_css(html, sheet)
