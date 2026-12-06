"""이력 DB 대화형 조회 (python liveness_main.py --db).

캐스터 → 기간(시작일 ~ 종료일) → 기관 → 보기(전체 / 이상만) 순으로 묻고,
마운트별 상태와 미수신 시작 시각을 보여준다.
  - 하루를 조회하면 시간별 상태 열
  - 여러 날을 조회하면 날짜별 열 (그날 양호가 아니었던 검사 횟수)
번호나 이름으로 고르고, Enter는 [기본값]을 고른다. q를 입력하면 끝낸다.
시작일이 종료일보다 늦으면 경고하고 조회를 끝낸다.
"""

import unicodedata
from collections import OrderedDict
from datetime import datetime
from typing import Callable, List, Optional, Tuple

from history_store import HistoryStore
from ntrip.models import STATUS_ALIVE

ALL_AGENCIES = "전체"
VIEW_ALL = "전체"
VIEW_PROBLEMS = "이상만"
STATUS_MARKS = OrderedDict([
    ("양호", "O"),
    ("무데이터", "X"),
    ("미등록", "-"),
    ("오류", "E"),
])
HOUR_LEGEND = "  ".join(f"{mark} {status}" for status, mark in STATUS_MARKS.items()) + "  . 미검사"
DAY_LEGEND = "O 모두 양호  숫자 그날 양호가 아니었던 검사 횟수  . 미검사"
HOURS_LABEL = "검사 시각(시)"
DAYS_LABEL = "날짜(월-일)"


class Quit(Exception):
    """사용자가 q를 입력했거나 입력이 끝났다."""


class InvalidPeriod(Exception):
    """시작일이 종료일보다 늦다. 조회를 끝낸다."""


# ─────────────────────────────────────────────
# 화면 폭 (한글은 2칸)
# ─────────────────────────────────────────────
def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def pad(text: str, size: int) -> str:
    return text + " " * max(0, size - width(text))


# ─────────────────────────────────────────────
# 입력
# ─────────────────────────────────────────────
def read_answer(ask: Callable[[str], str], prompt: str) -> str:
    try:
        answer = ask(prompt).strip()
    except EOFError:
        raise Quit
    if answer.lower() == "q":
        raise Quit
    return answer


def choose(
    title: str,
    options: List[str],
    ask: Callable[[str], str],
    show: Callable[[str], None],
    default: Optional[str] = None,
) -> str:
    """번호·이름(대소문자 무시)으로 하나를 고른다."""
    show(f"\n{title}")
    for index, option in enumerate(options, 1):
        show(f"  {index}) {option}")
    hint = f" [{default}]" if default else ""

    while True:
        answer = read_answer(ask, f"선택{hint} (q: 종료) > ")
        if not answer and default:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        for option in options:
            if option.lower() == answer.lower():
                return option
        show("  목록의 번호나 이름을 입력하세요.")


def normalize_date(text: str) -> str:
    """'2026-12-06' 또는 '20261206'을 'YYYY-MM-DD'로. 형식이나 달력에 맞지 않으면 빈 값."""
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        # strptime은 '2026-1-6'도 받으므로 자릿수를 한 번 더 확인한다.
        if len(text) == (10 if "-" in fmt else 8):
            return parsed.strftime("%Y-%m-%d")
    return ""


def ask_one_date(
    label: str, default: str, ask: Callable[[str], str], show: Callable[[str], None]
) -> str:
    while True:
        answer = read_answer(ask, f"{label} (예: {default}, Enter: {default}, q: 종료) > ")
        if not answer:
            return default
        date = normalize_date(answer)
        if date:
            return date
        show("  YYYY-MM-DD 형식으로 입력하세요. (예: 2026-12-06 또는 20261206)")


def ask_period(
    dates: List[str], ask: Callable[[str], str], show: Callable[[str], None]
) -> Tuple[str, str]:
    """조회 기간을 입력받는다. dates는 기록이 있는 날짜, 최신순.

    시작일 Enter는 가장 최근 날짜, 종료일 Enter는 시작일과 같은 날(하루 조회).
    시작일이 종료일보다 늦으면 InvalidPeriod. 기간에 기록이 없으면 다시 묻는다.
    """
    first, latest = dates[-1], dates[0]
    while True:
        show(f"\n조회 기간을 입력하세요. 기록 기간: {first} ~ {latest}")
        start = ask_one_date("시작일", latest, ask, show)
        end = ask_one_date("종료일", start, ask, show)
        if start > end:
            raise InvalidPeriod(f"시작일({start})이 종료일({end})보다 늦습니다.")
        if any(start <= d <= end for d in dates):
            return start, end
        show(f"  {start} ~ {end}에는 검사 기록이 없습니다.")


# ─────────────────────────────────────────────
# 출력
# ─────────────────────────────────────────────
def period_text(start: str, end: str) -> str:
    return start if start == end else f"{start} ~ {end}"


def render_period(
    store: HistoryStore,
    caster: str,
    start: str,
    end: str,
    agency: Optional[str],
    problems_only: bool = False,
) -> List[str]:
    """problems_only면 기간 중 한 번이라도 양호가 아니었던 마운트만 보여준다."""
    rows = store.period_rows(caster, start, end, agency)
    if not rows:
        return [f"\n[{caster}] {period_text(start, end)} 기록이 없습니다."]

    one_day = start == end
    # 하루: 시(HH)별 열, 같은 시에 여러 번 검사했으면 마지막 결과
    # 여러 날: 날짜(MM-DD)별 열, 그날 양호가 아니었던 검사 횟수
    column_of = (lambda t: t[11:13]) if one_day else (lambda t: t[5:10])

    columns = sorted({column_of(check_time) for check_time, *_ in rows})
    mounts = OrderedDict()  # (기관, 마운트) → {name, cells{열: [상태...]}, last}
    for check_time, row_agency, station_name, code, mount, status in rows:
        entry = mounts.setdefault((row_agency, mount), {
            "name": station_name or code or "", "cells": {}, "last": "",
        })
        entry["cells"].setdefault(column_of(check_time), []).append(status)
        entry["last"] = status

    # 기관별 집계는 필터와 관계없이 전체 마운트 기준으로 낸다.
    group_counts = {}
    for (row_agency, _), entry in mounts.items():
        alive, total = group_counts.get(row_agency, (0, 0))
        group_counts[row_agency] = (alive + (entry["last"] == STATUS_ALIVE), total + 1)

    total_mounts = len(mounts)
    if problems_only:
        mounts = OrderedDict(
            (key, entry) for key, entry in mounts.items()
            if any(s != STATUS_ALIVE for statuses in entry["cells"].values() for s in statuses)
        )

    view = " · 이상만" if problems_only else ""
    lines = [
        "",
        f"[{caster}] {period_text(start, end)} · {agency or ALL_AGENCIES}{view} · "
        + (f"마운트 {len(mounts)}/{total_mounts}개" if problems_only else f"마운트 {total_mounts}개"),
    ]
    if not mounts:
        lines.append("기간 중 양호가 아니었던 마운트가 없습니다.")
        return lines
    lines.append(f"표시: {HOUR_LEGEND if one_day else DAY_LEGEND}")

    def cell(statuses: Optional[list]) -> str:
        if not statuses:
            return "."
        if one_day:
            return STATUS_MARKS.get(statuses[-1], "?")
        bad = sum(s != STATUS_ALIVE for s in statuses)
        return "O" if bad == 0 else str(bad)

    missing = store.missing_since(caster, until=f"{end} 23:59")
    name_width = max(width("관측소"), *(width(e["name"]) for e in mounts.values()))
    mount_width = max(width("마운트"), *(width(m) for _, m in mounts))
    column_width = max(len(c) for c in columns)
    columns_at = 2 + name_width + 2 + mount_width + 2  # 상태 열이 시작하는 칸
    header = (
        " " * columns_at + (HOURS_LABEL if one_day else DAYS_LABEL) + "\n"
        + f"  {pad('관측소', name_width)}  {pad('마운트', mount_width)}  "
        + " ".join(pad(c, column_width) for c in columns).rstrip()
    )

    current = None
    for (row_agency, mount), entry in mounts.items():
        if row_agency != current:
            current = row_agency
            alive, total = group_counts[row_agency]
            lines += [
                "",
                f"== {row_agency} (마지막 검사 기준 양호 {alive} / 이상 {total - alive}) ==",
                header,
            ]
        marks = " ".join(
            pad(cell(entry["cells"].get(c)), column_width) for c in columns
        ).rstrip()
        since = missing.get(mount, "") if entry["last"] != STATUS_ALIVE else ""
        line = f"  {pad(entry['name'], name_width)}  {pad(mount, mount_width)}  {marks}"
        if since:
            line += f"   미수신 시작 {since}"
        lines.append(line)
    return lines


# ─────────────────────────────────────────────
# 대화 흐름
# ─────────────────────────────────────────────
def run_interactive(
    store: HistoryStore,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> int:
    casters = store.casters()
    if not casters:
        show(f"이력 DB에 기록이 없습니다: {store.db_path}")
        return 1

    show(f"이력 DB 조회: {store.db_path}")
    try:
        while True:
            caster = choose("캐스터를 고르세요.", casters, ask, show)
            start, end = ask_period(store.dates(caster), ask, show)

            agencies = store.agencies(caster, start, end)
            agency = choose("기관을 고르세요.", [ALL_AGENCIES] + agencies, ask, show,
                            default=ALL_AGENCIES)

            view = choose(
                "보기를 고르세요. (이상만: 기간 중 한 번이라도 양호가 아니었던 마운트)",
                [VIEW_ALL, VIEW_PROBLEMS], ask, show, default=VIEW_ALL,
            )

            for line in render_period(store, caster, start, end,
                                      None if agency == ALL_AGENCIES else agency,
                                      problems_only=view == VIEW_PROBLEMS):
                show(line)
            show("\n처음으로 돌아갑니다. 끝내려면 q를 입력하세요.")
    except InvalidPeriod as exc:
        show(f"\n[경고] {exc} 조회를 끝냅니다.")
        return 1
    except (Quit, KeyboardInterrupt):
        show("\n조회를 끝냅니다.")
    return 0
