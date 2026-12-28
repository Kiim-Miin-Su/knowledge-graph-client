"""저장 규칙 v1: 노트 한 장만 보고 판단할 수 있는 검사."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property

from kgclient import frontmatter, markdown

SCHEMA_VERSION = 1
SECTIONS = ["원문", "내 기록", "참조", "AI 제안"]
KINDS = {
    ("record", "capture"),
    ("record", "study"),
    ("record", "decision"),
    ("record", "experiment"),
    ("record", "question"),
    ("record", "troubleshooting"),
    ("record", "reference"),
    ("knowledge", "concept"),
    ("context", "project"),
}
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
_PLACEHOLDER = re.compile(r"\{\{\s*(title|date|time)\b[^}]*\}\}")

ERROR, WARNING = "오류", "주의"


@dataclass(frozen=True)
class Problem:
    code: str
    message: str
    line: int = 1  # 파일에서 1부터 센 줄 번호
    level: str = ERROR


@dataclass
class Document:
    props: dict = field(default_factory=dict)
    has_frontmatter: bool = False
    body: list[str] = field(default_factory=list)
    body_line: int = 1  # 본문 첫 줄의 파일 줄 번호
    problems: list[Problem] = field(default_factory=list)

    @cached_property
    def headings(self) -> list[markdown.Heading]:
        return markdown.headings(self.body)

    @property
    def title(self) -> str:
        return next((h.text for h in self.headings if h.level == 1), "")

    def texts(self, name: str) -> list[str]:
        """문자열 목록 속성. 형식이 틀린 값은 뺀다."""
        value = self.props.get(name)
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    def section_at(self, line: int) -> str:
        name = ""
        for h in self.headings:
            if h.line > line:
                break
            if h.level <= 2:
                name = h.text if h.level == 2 else ""
        return name


def decode(data: bytes) -> str:
    text = data.decode("utf-8")
    if text.startswith("\ufeff") or "\x00" in text:
        raise ValueError
    return text


def read(data: bytes) -> Document:
    """원문을 구조로 읽는다. 읽을 수 없으면 이유만 담아 돌려준다."""
    try:
        text = decode(data)
    except ValueError:  # UnicodeDecodeError 포함
        return Document(problems=[Problem("ENCODING", "BOM 없는 UTF-8로 다시 저장해 주세요")])
    try:
        raw, body = frontmatter.split(text)
        props = frontmatter.parse(raw) if raw is not None else {}
    except frontmatter.FrontmatterError as error:
        return Document(has_frontmatter=True, problems=[Problem("YAML", str(error), error.line)])
    return Document(props, raw is not None, body, 1 if raw is None else len(raw) + 3)


def validate(doc: Document) -> list[Problem]:
    if doc.problems:
        return list(doc.problems)
    if not doc.has_frontmatter:
        return [Problem("NO_PROPERTIES", "맨 위에 속성(---)이 없습니다")]
    return check_props(doc.props) + check_structure(doc)


def check_props(props: dict) -> list[Problem]:
    found: list[Problem] = []

    def bad(name: str, expected: str) -> None:
        state = "없습니다" if name not in props else f"잘못됐습니다: {props[name]!r}"
        found.append(Problem("PROPERTY", f"속성 '{name}'이(가) {state}. {expected}"))

    version = props.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        bad("schema_version", f"정수 {SCHEMA_VERSION}이어야 합니다")
    if not isinstance(props.get("id"), str) or not ID.match(props["id"]):
        bad("id", "영문, 숫자, -로 된 문자열이어야 합니다")
    kind = (props.get("type"), props.get("kind"))
    if not all(isinstance(part, str) for part in kind) or kind not in KINDS:
        allowed = ", ".join(sorted("/".join(pair) for pair in KINDS))
        found.append(Problem("KIND", f"type/kind 조합 {kind[0]}/{kind[1]}은(는) 등록되지 않았습니다. 가능한 값: {allowed}"))
    for name in ("domains", "context_ids", "aliases", "keywords"):
        if name == "keywords" and name not in props:
            continue
        value = props.get(name)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            bad(name, "문자열 목록이어야 합니다. 비우려면 []로 적습니다")
    for name in ("publication_candidate", "sync"):
        if name == "sync" and name not in props:
            continue
        if not isinstance(props.get(name), bool):
            bad(name, "따옴표 없는 true 또는 false여야 합니다")
    if props.get("ai") not in ("off", "local", "external"):
        bad("ai", '"off", "local", "external" 중 하나여야 합니다')
    if "source_id" in props and not isinstance(props["source_id"], str):
        bad("source_id", "문자열이어야 합니다")
    for name in ("created_on", "class_date"):
        if name in props and not _is_date(props[name]):
            bad(name, "YYYY-MM-DD 날짜여야 합니다")
    return found


def _is_date(value: object) -> bool:
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def check_structure(doc: Document) -> list[Problem]:
    found: list[Problem] = []

    def add(code: str, message: str, line: int = 0) -> None:
        found.append(Problem(code, message, doc.body_line + line))

    if markdown.fenced_lines(doc.body)[1]:
        add("CODE_FENCE", "닫히지 않은 코드 블록이 있어 뒤의 구역을 구분할 수 없습니다")
    titles = [h for h in doc.headings if h.level == 1]
    if len(titles) != 1:
        add("TITLE", f"제목(#)은 하나여야 합니다. 지금은 {len(titles)}개입니다", titles[1].line if titles else 0)
    elif not titles[0].text:
        add("TITLE", "제목(#)이 비어 있습니다", titles[0].line)
    elif _PLACEHOLDER.search(titles[0].text):
        add("PLACEHOLDER", f"양식 변수가 남아 있습니다: {titles[0].text}", titles[0].line)
    sections = [h for h in doc.headings if h.level == 2]
    if [h.text for h in sections] != SECTIONS:
        now = ", ".join(h.text for h in sections) or "없음"
        wrong = next((h.line for i, h in enumerate(sections) if h.text not in SECTIONS[i : i + 1]), 0)
        add("SECTIONS", f"## 구역은 {', '.join(SECTIONS)} 순서로 하나씩 있어야 합니다. 지금: {now}", wrong)
    elif titles and titles[0].line > sections[0].line:
        add("SECTIONS", "제목(#)은 첫 구역보다 앞에 있어야 합니다", titles[0].line)
    return found
