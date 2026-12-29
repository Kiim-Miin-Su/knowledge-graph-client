"""서버에서 온 원문을 노트로 만들거나, 기존 노트의 원문 구역만 바꾼다. 파일을 읽거나 쓰지 않는다."""
from __future__ import annotations

import json
import re

from kgclient import markdown
from kgclient.intake import suggest_title
from kgclient.rules import SECTIONS, Document, check_structure, read, validate
from kgclient.server import Incoming
from kgclient.store import digest

# Notion 수집함 템플릿의 소제목. 템플릿을 고치면 여기도 고친다. 이름이 다르면 빼지 않을 뿐 내용은 잃지 않는다.
TEMPLATE_HEADINGS = frozenset({
    # 지금 템플릿. Vault의 templates/에 있는 이름과 같다.
    "핵심 질문이나 떠오른 생각", "나중에 확인할 것",
    "오늘의 질문", "내가 이해한 내용", "직접 해 본 것과 결과", "아직 설명하기 어려운 부분", "다음에 확인할 문제",
    "해결할 문제와 적용 범위", "비교한 대안과 AI 제안", "내가 선택한 방법과 이유", "감수한 트레이드오프", "다시 판단할 조건",
    "무엇이 궁금한가", "지금 짐작하는 답은", "알아낸 답은", "아직 남은 것은",
    "무슨 일이 있었나", "왜 그랬나", "어떻게 풀었고 무엇으로 확인했나", "다시 안 생기게 하려면",
    "무엇을 기억하고 싶나", "나는 어떻게 생각하나", "어디에 써 볼까",
    # 2026-12-29 전의 템플릿. 그때 만든 페이지를 고치면 다시 온다.
    "무엇인가", "왜 남기나", "직접 확인한 것은", "다음에 볼 것은",
    "내 말로 설명하면", "왜 나왔나", "직접 해 본 것은", "아직 모르겠는 것은",
    "무엇을 정해야 했나", "무엇을 골랐고 왜 그랬나", "대신 할 수 있었던 것은", "감수한 점은", "언제 다시 볼까",
})  # fmt: skip
# Notion의 기록 유형과 노트의 kind. 고르지 않았거나 모르는 유형은 capture로 둔다.
KIND_OF = {
    "학습": "study",
    "설계 결정": "decision",
    "질문": "question",
    "문제 해결": "troubleshooting",
    "참고 자료": "reference",
}
_URL_ONLY = re.compile(r"^https?://\S+$")
_EMPTY = re.compile(r"^\s*(?:[-*+]\s*\[ ?\])?\s*$")  # 빈 줄이나 글이 없는 체크박스


class SourceError(ValueError):
    pass


def _lines(item: Incoming) -> list[str]:
    """Notion이 빈 문단에 넣는 표시를 지운 원문."""
    lines = markdown.split_lines(item.text)
    code, _ = markdown.fenced_lines(lines)
    return ["" if i not in code and line.strip() == "<p />" else line for i, line in enumerate(lines)]


def _drop_empty_headings(lines: list[str]) -> list[str]:
    """답을 적지 않은 템플릿 소제목과 그 아래의 빈 줄, 빈 체크박스를 뺀다. 직접 쓴 소제목은 비어 있어도 남긴다."""
    found = markdown.headings(lines)
    result = list(lines)
    for here, following in reversed(list(zip(found, [*found[1:], None]))):
        if here.text not in TEMPLATE_HEADINGS or (following and following.level > here.level):
            continue
        part = range(here.line + 1, following.line if following else len(lines))
        answer = [lines[i].strip() for i in part if not _EMPTY.match(lines[i])]
        # 서버가 출처 링크를 본문 끝에 붙이므로 마지막 칸은 비어 있어도 주소가 따라온다.
        if not answer or (following is None and len(answer) == 1 and _URL_ONLY.match(answer[0])):
            for i in reversed([here.line, *(i for i in part if _EMPTY.match(lines[i]))]):
                del result[i]
    return result


def render(item: Incoming) -> list[str]:
    lines = _lines(item)
    if markdown.fenced_lines(lines)[1]:
        raise SourceError("받은 원문에 닫히지 않은 코드 블록이 있습니다")
    lines = _drop_empty_headings(lines)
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
    if not title:
        lines = _lines(item)
        for heading in markdown.headings(lines):
            if heading.text in TEMPLATE_HEADINGS:
                lines[heading.line] = ""  # 질문이 아니라 답을 제목으로 쓴다
        title = suggest_title(lines)
    return markdown.headings([f"# {title}"])[0].text or suggest_title([])


def new_note(item: Incoming) -> bytes:
    source, mine, references, suggestion = (f"## {name}" for name in SECTIONS)
    lines = [
        "---",
        "schema_version: 1",
        f'id: "{item.note_id}"',
        "type: record",
        f"kind: {KIND_OF.get(item.record_type, 'capture')}",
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


def follows_template(doc: Document) -> bool:
    """Notion 템플릿의 소제목 아래에 답을 적은 폰 메모인지. 답이 이미 `원문`에 양식대로 있어 `내 기록`에 같은 양식을 또 두지 않는다."""
    if not str(doc.props.get("source_id", "")).startswith("notion:") or check_structure(doc):
        return False
    start, end = _span(doc)
    return any(start <= heading.line < end and heading.text in TEMPLATE_HEADINGS for heading in doc.headings)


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
