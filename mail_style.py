"""mail_style.css 규칙을 HTML 각 태그의 style="" 속성으로 옮겨 넣는다 (CSS 인라인).

메일 앱(Gmail, Outlook, 네이버 등)은 바깥 CSS 파일과 <style> 블록을 제대로 읽지 않는다.
그래서 HTML은 class로 작성하고, 발송 직전에 이 모듈이 스타일을 태그마다 써 넣는다.

일부러 단순하게 만들었다. 지원 범위는 mail_style.css 머리말 참고.
입력 HTML은 mail_report.py가 만든 것만 가정한다 (속성값은 큰따옴표, escape 처리됨).
"""

import re
from html import escape
from pathlib import Path
from typing import Dict, List, Tuple

CSS_PATH = Path(__file__).resolve().parent / "mail_style.css"

_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_SIMPLE_SELECTOR_RE = re.compile(r"^(\.?)([A-Za-z][A-Za-z0-9_-]*)$")
_TAG_RE = re.compile(r"<([A-Za-z][A-Za-z0-9]*)((?:\s+[A-Za-z-]+=\"[^\"]*\")*)\s*(/?)>")
_ATTR_RE = re.compile(r"\s+([A-Za-z-]+)=\"([^\"]*)\"")

Declarations = Dict[str, str]


class StyleSheet:
    """태그 규칙과 클래스 규칙(파일 순서 유지)을 담는다."""

    def __init__(self, tags: Dict[str, Declarations], classes: List[Tuple[str, Declarations]]):
        self.tags = tags
        self.classes = classes

    def style_for(self, tag: str, class_names: List[str]) -> Declarations:
        merged: Declarations = {}
        merged.update(self.tags.get(tag.lower(), {}))
        wanted = set(class_names)
        for name, declarations in self.classes:
            if name in wanted:
                merged.update(declarations)
        return merged


def _parse_declarations(text: str) -> Declarations:
    result: Declarations = {}
    for item in text.split(";"):
        if not item.strip():
            continue
        if ":" not in item:
            raise ValueError(f"CSS 선언 형식 오류: {item.strip()!r}")
        prop, value = item.split(":", 1)
        result[prop.strip().lower()] = " ".join(value.split())
    return result


def parse_css(text: str) -> StyleSheet:
    """단순 CSS(태그·클래스 선택자만)를 읽는다. 지원하지 않는 문법이면 ValueError."""
    text = _COMMENT_RE.sub("", text)
    tags: Dict[str, Declarations] = {}
    classes: List[Tuple[str, Declarations]] = []

    position = 0
    for match in _RULE_RE.finditer(text):
        if text[position:match.start()].strip():
            raise ValueError(f"CSS 해석 불가: {text[position:match.start()].strip()[:40]!r}")
        position = match.end()
        declarations = _parse_declarations(match.group(2))
        for selector in match.group(1).split(","):
            selector = selector.strip()
            found = _SIMPLE_SELECTOR_RE.match(selector)
            if not found:
                raise ValueError(
                    f"지원하지 않는 CSS 선택자: {selector!r} (태그 또는 .클래스만 가능)"
                )
            if found.group(1):
                classes.append((found.group(2), declarations))
            else:
                tags.setdefault(found.group(2).lower(), {}).update(declarations)
    if text[position:].strip():
        raise ValueError(f"CSS 해석 불가: {text[position:].strip()[:40]!r}")
    return StyleSheet(tags, classes)


def load_stylesheet(path: Path = CSS_PATH) -> StyleSheet:
    return parse_css(Path(path).read_text(encoding="utf-8"))


def _style_text(declarations: Declarations) -> str:
    text = ";".join(f"{prop}:{value}" for prop, value in declarations.items())
    return escape(text, quote=False).replace('"', "&quot;")


def inline_css(html: str, sheet: StyleSheet) -> str:
    """class를 지우고 해당 규칙을 style=""로 넣는다. 태그에 이미 있던 style이 가장 우선한다."""

    def replace(match: "re.Match[str]") -> str:
        tag, raw_attrs, self_closing = match.group(1), match.group(2), match.group(3)
        attrs = _ATTR_RE.findall(raw_attrs)
        class_names = [
            name for key, value in attrs if key.lower() == "class" for name in value.split()
        ]
        declarations = sheet.style_for(tag, class_names)
        for key, value in attrs:
            if key.lower() == "style":
                declarations.update(_parse_declarations(value))
        kept = "".join(
            f' {key}="{value}"' for key, value in attrs if key.lower() not in {"class", "style"}
        )
        style = f' style="{_style_text(declarations)}"' if declarations else ""
        return f"<{tag}{kept}{style}{' /' if self_closing else ''}>"

    return _TAG_RE.sub(replace, html)
