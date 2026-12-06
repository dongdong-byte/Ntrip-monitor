"""기존 누적 엑셀(output/생존현황_<캐스터>.xlsx)을 이력 DB로 한 번 옮긴다.

사용법:
  python import_excel_history.py            → output/의 모든 생존현황 엑셀을 이관
  python import_excel_history.py 파일.xlsx   → 지정한 파일만 이관 (캐스터명은 파일명에서)

여러 번 실행해도 안전하다. 이미 DB에 있는 (캐스터, 마운트, 시각)은 건너뛴다.
기관별 시트와 형식별 시트에 같은 칸이 중복돼 있어도 한 번만 들어간다.
엑셀에는 상태만 있으므로 bytes_received, detail은 비워 둔다.
"""

import logging
import re
import sys
from pathlib import Path

from openpyxl import load_workbook

from history_store import HistoryStore
from liveness_excel_writer import (
    COL_AGENCY, COL_MOUNT, COL_STATION_CODE, COL_STATION_NAME, COL_TIME_START,
    LEGACY_BACKUP_NAME, STATUS_FILLS,
)
from liveness_main import LIVENESS_CONFIG

logger = logging.getLogger("gnss_crawler")

FILE_PATTERN = re.compile(r"생존현황_(.+)\.xlsx$")
TIME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
STATUSES = set(STATUS_FILLS)


def text(value) -> str:
    return "" if value is None else str(value).strip()


def rows_from_workbook(path: Path, caster: str):
    wb = load_workbook(path, read_only=True)
    try:
        for ws in wb.worksheets:
            if ws.title == LEGACY_BACKUP_NAME:
                continue
            rows = ws.iter_rows(values_only=True)
            header = next(rows, None)
            if not header:
                continue
            times = {
                i: text(h) for i, h in enumerate(header)
                if i >= COL_TIME_START - 1 and TIME_PATTERN.match(text(h))
            }
            for row in rows:
                mount = text(row[COL_MOUNT - 1]) if len(row) >= COL_MOUNT else ""
                if not mount:
                    continue
                for i, check_time in times.items():
                    status = text(row[i]) if i < len(row) else ""
                    if status not in STATUSES:
                        continue
                    yield (
                        check_time, caster,
                        text(row[COL_AGENCY - 1]), text(row[COL_STATION_NAME - 1]),
                        text(row[COL_STATION_CODE - 1]), mount, status, None, None,
                    )
    finally:
        wb.close()


def main(argv) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    files = [Path(a) for a in argv] or sorted(
        Path(LIVENESS_CONFIG["OUTPUT_DIR"]).glob("생존현황_*.xlsx")
    )
    if not files:
        logger.error("이관할 엑셀이 없습니다.")
        return 1

    store = HistoryStore(LIVENESS_CONFIG["HISTORY_DB"])
    for path in files:
        match = FILE_PATTERN.search(path.name)
        if not match:
            logger.warning(f"파일명에서 캐스터를 알 수 없어 건너뜀: {path}")
            continue
        caster = match.group(1)
        added = store.insert_ignore(rows_from_workbook(path, caster))
        logger.info(f"[{caster}] {path.name} → 새 행 {added}개 이관")

    logger.info(f"이력 DB: {store.db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
