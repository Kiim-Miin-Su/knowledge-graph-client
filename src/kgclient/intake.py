"""수집함의 자유 메모를 capture 노트로 바꾼다. 파일을 읽거나 쓰지 않는 순수 변환이다."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from kgclient import frontmatter, markdown
from kgclient.rules import SECTIONS, Document, Problem, check_structure, decode, read, validate

UNTITLED = "제목 미정"
_MARKERS = re.compile(r"^\s*(?:>\s*|[-*+]\s+(?:\[.\]\s+)?|\d+[.)]\s+)+")
_WIKI = re.compile(r"!?\[\[([^\[\]|]+)(?:\|([^\[\]]+))?\]\]")


@dataclass
class Conversion:
    data: bytes | None = None  # 저장할 내용. 바꿀 것이 없거나 보류면 None
    problems: list[Problem] = field(default_factory=list)


def convert(data: bytes, note_id: str) -> Conversion:
    doc = read(data)
    if doc.problems:
        return Conversion(problems=doc.problems)
    if doc.props.get("id") not in (None, ""):
        return Conversion(problems=validate(doc))
    if "schema_version" in doc.props and "id" not in doc.props:
        return Conversion(problems=[Problem("LOST_ID", "정리된 노트에서 id가 사라졌습니다. 새로 발급하지 않고 보류합니다")])
    if not any(line.strip() for line in doc.body):
        return Conversion(problems=[Problem("EMPTY", "본문이 비어 있습니다")])
    if markdown.fenced_lines(doc.body)[1]:
        return Conversion(problems=[Problem("CODE_FENCE", "닫히지 않은 코드 블록이 있습니다. ```로 닫아 주세요", doc.body_line)])

    text = decode(data)
    newline = "\r\n" if "\r\n" in text else "\n"
    body = doc.body
    if check_structure(doc):
        reserved = [h.text for h in doc.headings if h.level == 2 and h.text in SECTIONS]
        if reserved:
            return Conversion(problems=check_structure(doc))
        body = _wrap(body)
    raw = frontmatter.split(text)[0] or []
    properties = frontmatter.fill(raw, doc.props, _defaults(note_id))
    result = newline.join(["---", *properties, "---", *body])
    if not result.endswith("\n"):
        result += newline

    converted = read(result.encode("utf-8"))
    problems = validate(converted) or _changed_properties(doc, converted, note_id)
    return Conversion(problems=problems) if problems else Conversion(result.encode("utf-8"))


def _defaults(note_id: str) -> list[tuple[str, str]]:
    return [
        ("schema_version", "1"),
        ("id", f'"{note_id}"'),
        ("type", "record"),
        ("kind", "capture"),
        ("domains", "[]"),
        ("context_ids", "[]"),
        ("aliases", "[]"),
        ("agent_review", '"pending"'),
        ("ai", '"external"'),  # 숨길 메모에는 미리 off를 적어 둔다. 적혀 있는 값은 바꾸지 않는다
        ("publication_candidate", "false"),
    ]


def _changed_properties(before: Document, after: Document, note_id: str) -> list[Problem]:
    kept = {**before.props, "id": note_id}
    if all(after.props.get(name) == value for name, value in kept.items()):
        return []
    return [Problem("PROPERTY", "기존 속성을 그대로 유지할 수 없어 보류합니다. 속성을 한 줄에 하나씩 적어 주세요")]


def _wrap(body: list[str]) -> list[str]:
    start = next(i for i, line in enumerate(body) if line.strip())
    end = next(i for i in range(len(body), 0, -1) if body[i - 1].strip())
    original = markdown.demote(body[start:end], top=3)
    source, mine, references, suggestion = (f"## {name}" for name in SECTIONS)
    return [
        f"# {suggest_title(body)}", "",
        source, "", *original, "",
        mine, "", references, "", suggestion, "",
    ]  # fmt: skip


def suggest_title(body: list[str]) -> str:
    """첫 문장을 제목 후보로 쓴다. 문장 자체는 원문에도 그대로 남는다."""
    code, _ = markdown.fenced_lines(body)
    for i, line in enumerate(body):
        text = re.sub(r"^ {0,3}#{1,6}[ \t]+|[ \t]+#+[ \t]*$", "", line) if i not in code else ""
        text = _WIKI.sub(lambda m: m[2] or m[1], _MARKERS.sub("", text)).strip()
        if not re.search(r"\w", text):
            continue
        text = re.split(r"(?<=[.!?。])\s", text, maxsplit=1)[0].lstrip("# ")
        text = text if len(text) <= 80 else text[:79].rstrip() + "…"
        return re.sub(r"\{\{|\}\}", "", text).strip() or UNTITLED
    return UNTITLED
