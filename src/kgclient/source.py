"""서버에서 온 원문을 노트로 만들거나, 기존 노트의 원문 구역만 바꾼다. 파일을 읽거나 쓰지 않는다."""
from __future__ import annotations

import json

from kgclient import markdown
from kgclient.intake import suggest_title
from kgclient.rules import SECTIONS, Document, check_structure, read, validate
from kgclient.server import Incoming
from kgclient.store import digest


class SourceError(ValueError):
    pass


def render(item: Incoming) -> list[str]:
    lines = markdown.split_lines(item.text)
    code, unclosed = markdown.fenced_lines(lines)
    if unclosed:
        raise SourceError("받은 원문에 닫히지 않은 코드 블록이 있습니다")
    lines = ["" if i not in code and line.strip() == "<p />" else line for i, line in enumerate(lines)]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    lines = markdown.demote(lines, top=3)
    if item.source_url:
        lines += ([""] if lines else []) + [f"[원본]({item.source_url})"]
    return lines


def title_of(item: Incoming) -> str:
    title = " ".join(item.title.replace("{{", "").replace("}}", "").split())
    title = title or suggest_title(markdown.split_lines(item.text))
    return markdown.headings([f"# {title}"])[0].text or suggest_title([])


def new_note(item: Incoming) -> bytes:
    source, mine, references, suggestion = (f"## {name}" for name in SECTIONS)
    lines = [
        "---",
        "schema_version: 1",
        f'id: "{item.note_id}"',
        "type: record",
        "kind: capture",
        f"domains: {json.dumps(list(item.domains), ensure_ascii=False)}",
        "context_ids: []",
        "aliases: []",
        f"source_id: {json.dumps(item.source_id, ensure_ascii=False)}",
        'agent_review: "pending"',
        'ai: "external"',  # Notion에 이미 있는 글이다. 숨기려면 노트에서 off로 바꾼다
        "publication_candidate: false",
        "---",
        f"# {title_of(item)}", "",
        source, "", *render(item), "",
        mine, "", references, "", suggestion, "",
    ]  # fmt: skip
    data = "\n".join(lines).encode("utf-8")
    problems = validate(read(data))
    if problems:
        raise SourceError(problems[0].message)
    return data


def fingerprint(lines: list[str]) -> str:
    return digest("\n".join(lines).strip().encode("utf-8"))


def source_lines(doc: Document) -> list[str]:
    start, end = _span(doc)
    return doc.body[start:end]


def _span(doc: Document) -> tuple[int, int]:
    first, second = [h for h in doc.headings if h.level == 2][:2]
    return (first.line if first.underline is None else first.underline) + 1, second.line


def replace_source(data: bytes, lines: list[str], title: str | None) -> bytes:
    """원문 구역과, title을 주면 제목 줄만 바꾼다. 나머지는 바이트까지 그대로다."""
    doc = read(data)
    raw = data.decode("utf-8").split("\n")
    end_of_line = "\r" if raw[0].endswith("\r") else ""
    offset = doc.body_line - 1
    start, end = _span(doc)
    raw[offset + start : offset + end] = [line + end_of_line for line in ["", *lines, ""]]
    heading = next(h for h in doc.headings if h.level == 1)
    if title is not None and heading.underline is None:
        raw[offset + heading.line] = f"# {title}{end_of_line}"
    result = "\n".join(raw).encode("utf-8")
    after = read(result)
    if after.problems or check_structure(after) or source_lines(after) != ["", *lines, ""]:
        raise SourceError("원문을 바꾸면 노트의 구역이 깨집니다")
    return result
