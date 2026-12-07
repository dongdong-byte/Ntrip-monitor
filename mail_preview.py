"""메일을 보내지 않고, 보낼 HTML을 파일로 저장해 브라우저로 미리 본다.

사용법:
  python mail_preview.py
    → 샘플 결과(네트워크·검사 없음)로 메일을 그려 output/mail_preview.html에 저장하고
      기본 브라우저로 연다. CSS·문구를 고친 뒤 다시 실행하고 새로고침하면 된다.

  python mail_preview.py --no-open
    → 저장만 하고 브라우저는 열지 않는다.

  python liveness_main.py --preview
    → 실제로 검사한 결과로 같은 파일을 만든다 (메일은 보내지 않음).

미리보기 파일의 회색 띠(제목 표시)는 미리보기 전용이다. 그 아래가 실제 메일 본문과 같다.
브라우저와 메일 앱(특히 Outlook PC)은 표 여백 등이 조금 다를 수 있으니
마무리 확인은 실제 메일로 한다.
"""

import sys
import webbrowser
from html import escape
from pathlib import Path

from mail_report import build_html_report, build_report

BASE_DIR = Path(__file__).resolve().parent
PREVIEW_PATH = BASE_DIR / "output" / "mail_preview.html"
SAMPLE_RUN_TIME = "2026-12-07 09:00"


def render_preview_page(subject: str, html_body: str) -> str:
    """메일 본문을 브라우저에서 열 수 있는 HTML 문서로 감싼다."""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(subject)}</title></head>"
        '<body style="margin:0;background:#ffffff">'
        # ── 미리보기 전용 띠: 실제 메일에는 없다 ──
        '<div style="background:#e5e7eb;color:#374151;padding:10px 16px;'
        "font-family:Arial,'Malgun Gothic',sans-serif;font-size:13px;"
        'border-bottom:1px solid #9ca3af">'
        '<div style="color:#6b7280">메일 미리보기 · 이 회색 띠는 실제 메일에 포함되지 않습니다</div>'
        f"<div><strong>제목 :</strong> {escape(subject)}</div></div>"
        # ── 여기부터 실제 메일 본문 ──
        f'<div style="padding:16px">{html_body}</div>'
        "</body></html>\n"
    )


def write_preview(outcomes: list, run_time: str, path: Path = PREVIEW_PATH) -> Path:
    """send_report가 보낼 것과 같은 제목·HTML 본문으로 미리보기 파일을 만든다."""
    subject, _ = build_report(outcomes, run_time)
    page = render_preview_page(subject, build_html_report(outcomes, run_time))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path


def sample_outcomes() -> list:
    """메일의 모든 구역이 보이도록 만든 가상 결과.

    정상·미수신 섞인 캐스터, 기관 전체 이상, 소속 미확인, 보조 목록 사용, 검사 불가를 포함한다.
    """
    # 순환 import를 피하려고 함수 안에서 불러온다 (liveness_main도 이 모듈을 쓴다).
    from liveness_main import CasterOutcome
    from ntrip.models import MountResult

    def results(rows):
        return {
            mount: MountResult(mountpoint=mount, status=status, missing_since=since)
            for mount, status, since in rows
        }

    gnssdata_rows = [
        ("ANSG-RTCM23", "무데이터", "2026-12-06 21:00"),
        ("ANSG-RTCM30", "양호", ""),
        ("ANSG-RTCM32", "양호", ""),
        ("BOEN-RTCM32", "양호", ""),
        ("BOEN-BINEX", "오류", "2026-12-07 03:00"),
        ("CHJU-RTCM31", "양호", ""),
        ("CHJU-RTCM32", "양호", ""),
        ("SEOS-RTCM32", "미등록", "2026-12-05 14:00"),
        ("SEOS-RTCM30", "무데이터", "2026-12-05 14:00"),
        ("YANP-RTCM32", "양호", ""),
        ("TEST-MOUNT", "오류", "2026-12-07 08:00"),
    ]
    gnssdata = CasterOutcome(
        name="gnssdata",
        results=results(gnssdata_rows),
        check_time=SAMPLE_RUN_TIME,
        mount_source="Sourcetable",
        available_mounts=[m for m, _, _ in gnssdata_rows],
        station_metadata={
            "ANSG": {"station_name": "안성", "agency": "국토지리정보원"},
            "BOEN": {"station_name": "보은", "agency": "국토지리정보원"},
            "CHJU": {"station_name": "제주", "agency": "국토지리정보원"},
            "YANP": {"station_name": "양평", "agency": "국토지리정보원"},
            "SEOS": {"station_name": "서산", "agency": "한국천문연구원"},
        },
    )

    seoul_rows = [
        ("SEOU-RTCM32", "양호", ""),
        ("GURO-RTCM32", "양호", ""),
        ("GANS-RTCM32", "양호", ""),
    ]
    seoul = CasterOutcome(
        name="seoul",
        results=results(seoul_rows),
        check_time=SAMPLE_RUN_TIME,
        mount_source="보조 목록",
        available_mounts=[m for m, _, _ in seoul_rows],
        station_metadata={
            "SEOU": {"station_name": "서울", "agency": "서울시"},
            "GURO": {"station_name": "구로", "agency": "서울시"},
            "GANS": {"station_name": "강서", "agency": "서울시"},
        },
    )

    nmpnt = CasterOutcome(
        name="nmpnt",
        check_time=SAMPLE_RUN_TIME,
        error="Sourcetable 조회 실패: ConnectionRefusedError (샘플)",
    )
    return [gnssdata, seoul, nmpnt]


def main(args: list) -> int:
    path = write_preview(sample_outcomes(), SAMPLE_RUN_TIME)
    print(f"미리보기 저장: {path}")
    if "--no-open" not in args:
        webbrowser.open(path.as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
