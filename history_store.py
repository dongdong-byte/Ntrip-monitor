"""검사 이력 SQLite 저장소.

엑셀(생존현황_<캐스터>.xlsx)과 같은 항목을 담되, 시각을 열로 늘리지 않고
검사 1건을 한 행으로 쌓는다. 엑셀의 칸 하나 = 이 테이블의 행 하나.

    엑셀:  소속기관 | 관측소명 | 관측소코드 | 마운트명 | 2026-12-06 11:00 | 2026-12-06 10:00 | ...
    DB  :  check_time, caster, agency, station_name, station_code, mount, status
           (+ 엑셀에 없던 bytes_received, detail: 엑셀 이관분은 비어 있다)

미수신 시작 시각은 "마지막 양호 이후 처음 양호가 아니었던 검사 시각"이다.
검사하지 못한 시간(캐스터 장애 등)은 행이 없으므로 시작 시각을 바꾸지 않는다.
"""

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from metadata_store import station_code as identify_station_code
from ntrip.models import STATUS_ALIVE

logger = logging.getLogger("gnss_crawler")

SCHEMA = """
CREATE TABLE IF NOT EXISTS check_history (
    check_time     TEXT    NOT NULL,             -- 'YYYY-MM-DD HH:MM' (서버 시각, 엑셀 머리글과 동일)
    caster         TEXT    NOT NULL,
    agency         TEXT    NOT NULL DEFAULT '',
    station_name   TEXT    NOT NULL DEFAULT '',
    station_code   TEXT    NOT NULL DEFAULT '',
    mount          TEXT    NOT NULL,
    status         TEXT    NOT NULL,             -- 양호 / 무데이터 / 미등록 / 오류
    bytes_received INTEGER,
    detail         TEXT,
    PRIMARY KEY (caster, mount, check_time)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_history_status
    ON check_history (caster, status, mount, check_time);
"""

# 마운트별 마지막 양호 시각을 먼저 구하고, 그 이후의 첫 비양호 시각을 찾는다.
MISSING_SINCE_SQL = """
WITH last_ok AS (
    SELECT mount, MAX(check_time) AS t
    FROM check_history
    WHERE caster = ? AND status = ? AND check_time <= ?
    GROUP BY mount
)
SELECT h.mount, MIN(h.check_time)
FROM check_history AS h
LEFT JOIN last_ok AS l ON l.mount = h.mount
WHERE h.caster = ?
  AND h.status != ?
  AND h.check_time <= ?
  AND h.check_time > COALESCE(l.t, '')
GROUP BY h.mount
"""

# 조회 화면에서 소속이 비어 있는 행과 엑셀의 '소속미확인'을 같은 기관으로 본다.
UNKNOWN_AGENCY = "소속미확인"
AGENCY_EXPR = f"CASE WHEN agency = '' THEN '{UNKNOWN_AGENCY}' ELSE agency END"


class HistoryStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.executescript(SCHEMA)
        return conn

    def save(
        self,
        caster: str,
        check_time: str,
        results: dict,
        station_metadata: Optional[dict] = None,
    ) -> int:
        """이번 검사 결과를 저장한다. 같은 시각을 다시 저장하면 덮어쓴다(엑셀과 동일)."""
        metadata = {
            str(code).strip().upper(): value
            for code, value in (station_metadata or {}).items()
        }
        rows = []
        for mount, result in results.items():
            code = identify_station_code(mount, caster_name=caster) or ""
            info = metadata.get(code.upper(), {})
            rows.append((
                check_time, caster,
                (info.get("agency") or "").strip(),
                (info.get("station_name") or "").strip(),
                code, mount, result.status,
                getattr(result, "bytes_received", None),
                getattr(result, "detail", None),
            ))

        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT OR REPLACE INTO check_history VALUES (?,?,?,?,?,?,?,?,?)", rows
            )
        return len(rows)

    def insert_ignore(self, rows: Iterable[tuple]) -> int:
        """엑셀 이관용. 이미 있는 (캐스터, 마운트, 시각)은 건너뛴다."""
        with closing(self._connect()) as conn, conn:
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO check_history VALUES (?,?,?,?,?,?,?,?,?)", rows
            )
            return conn.total_changes - before

    def missing_since(
        self,
        caster: str,
        mounts: Optional[Iterable[str]] = None,
        until: str = "9999",
    ) -> Dict[str, str]:
        """마운트별 미수신 시작 시각. 마지막 검사가 양호인 마운트는 결과에 없다.

        until을 주면 그 시각(포함)까지의 이력만 보고 계산한다. 과거 날짜 조회용.
        """
        params = (caster, STATUS_ALIVE, until, caster, STATUS_ALIVE, until)
        with closing(self._connect()) as conn:
            found = dict(conn.execute(MISSING_SINCE_SQL, params).fetchall())
        if mounts is None:
            return found
        wanted = set(mounts)
        return {m: t for m, t in found.items() if m in wanted}

    # ── 조회 화면용 ──
    def _query(self, sql: str, params: tuple = ()) -> list:
        if not self.db_path.exists():
            return []
        with closing(self._connect()) as conn:
            return conn.execute(sql, params).fetchall()

    def casters(self) -> List[str]:
        return [r[0] for r in self._query(
            "SELECT DISTINCT caster FROM check_history ORDER BY caster")]

    def dates(self, caster: str) -> List[str]:
        """검사 기록이 있는 날짜, 최신순."""
        return [r[0] for r in self._query(
            "SELECT DISTINCT substr(check_time, 1, 10) AS d FROM check_history "
            "WHERE caster = ? ORDER BY d DESC", (caster,))]

    def agencies(self, caster: str, start: str, end: str) -> List[str]:
        """start~end 날짜(YYYY-MM-DD, 양끝 포함)에 기록이 있는 기관."""
        return [r[0] for r in self._query(
            f"SELECT DISTINCT {AGENCY_EXPR} AS a FROM check_history "
            "WHERE caster = ? AND check_time >= ? AND check_time <= ? ORDER BY a",
            (caster, start, f"{end} 23:59"))]

    def period_rows(
        self, caster: str, start: str, end: str, agency: Optional[str] = None
    ) -> List[tuple]:
        """start~end 날짜(양끝 포함)의 (check_time, agency, station_name, station_code, mount, status)."""
        sql = (
            f"SELECT check_time, {AGENCY_EXPR}, station_name, station_code, mount, status "
            "FROM check_history WHERE caster = ? AND check_time >= ? AND check_time <= ?"
        )
        params = [caster, start, f"{end} 23:59"]
        if agency:
            sql += f" AND {AGENCY_EXPR} = ?"
            params.append(agency)
        sql += " ORDER BY 2, mount, check_time"
        return self._query(sql, tuple(params))


def record_and_fill_missing_since(store: HistoryStore, caster: str, check_time: str,
                                  results: dict, station_metadata: Optional[dict]) -> None:
    """결과를 저장하고, 양호가 아닌 마운트의 missing_since를 채운다."""
    saved = store.save(caster, check_time, results, station_metadata)
    missing = [m for m, r in results.items() if r.status != STATUS_ALIVE]
    since_by_mount = store.missing_since(caster, missing) if missing else {}
    for mount, since in since_by_mount.items():
        results[mount].missing_since = since
    logger.info(
        f"[{caster}] 이력 DB 저장 완료: {store.db_path} "
        f"(마운트 {saved}개, 미수신 {len(missing)}개, 시각 {check_time})"
    )
