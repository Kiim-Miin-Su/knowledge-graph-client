"""검증에 필요한 만큼만 Markdown 구조를 읽는다. 코드 안의 제목과 링크는 무시한다."""
from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from urllib.parse import unquote

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))??(?:[ \t]+#+)?[ \t]*$")
_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_NOT_PARAGRAPH = re.compile(r"^\s*(>|[-*+][ \t]|\d+[.)][ \t]|\||([-*_][ \t]*){3,}$)")
_CODE_SPAN = re.compile(r"(?<![`\\])(`+)(?!`)((?:(?!\n[ \t]*\n).)+?)(?<!`)\1(?!`)", re.S)
_WIKI = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_INLINE = re.compile(r"\[[^\]\n]*\]\(<?([^)\s>]+)>?(?:[ \t]+\"[^\"\n]*\")?\)")
_URL = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*:|//|#)")


@dataclass(frozen=True)
class Heading:
    line: int  # 0부터 센 본문 줄 번호. Setext 제목은 글자가 있는 첫 줄이다.
    level: int
    text: str
    underline: int | None = None  # Setext 제목의 밑줄이 있는 줄


@dataclass(frozen=True)
class Link:
    line: int
    raw: str
    target: str
    wiki: bool


def split_lines(text: str) -> list[str]:
    """줄 끝의 CR만 떼고 나눈다. str.splitlines는 U+2028 등에서도 끊으므로 쓰지 않는다."""
    return [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]


def written(line: str, given: Collection[str] = ()) -> bool:
    """글을 적은 줄인지. 목록이나 인용 기호만 있는 줄과, 템플릿에 처음부터 있던 줄(given)은 적은 글이 아니다."""
    return bool(line.strip(" \t-*+>")) and line.strip() not in given


def fenced_lines(lines: list[str]) -> tuple[set[int], bool]:
    """(코드 블록에 속한 줄 번호, 닫히지 않은 블록이 있는지)를 돌려준다."""
    inside: set[int] = set()
    fence = ""
    for i, line in enumerate(lines):
        match = _FENCE.match(line)
        if fence:
            inside.add(i)
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = ""
        elif match and not (match[1][0] == "`" and "`" in match[2]):
            inside.add(i)
            fence = match[1]
    return inside, bool(fence)


def headings(lines: list[str]) -> list[Heading]:
    code, _ = fenced_lines(lines)
    found: list[Heading] = []
    paragraph: int | None = None  # 지금 이어지는 문단의 첫 줄
    for i, line in enumerate(lines):
        if i in code or not line.strip():
            paragraph = None
            continue
        atx = _ATX.match(line)
        if atx:
            found.append(Heading(i, len(atx[1]), (atx[2] or "").strip()))
            paragraph = None
            continue
        underline = _UNDERLINE.match(line)
        if underline and paragraph is not None:
            text = " ".join(part.strip() for part in lines[paragraph:i])
            found.append(Heading(paragraph, 1 if underline[1][0] == "=" else 2, text, i))
            paragraph = None
            continue
        if paragraph is None:
            previous_is_open = i > 0 and lines[i - 1].strip() and (i - 1) not in code
            in_other_block = previous_is_open and not _ATX.match(lines[i - 1]) and not _UNDERLINE.match(lines[i - 1])
            if not _NOT_PARAGRAPH.match(line) and not in_other_block:
                paragraph = i
        elif _NOT_PARAGRAPH.match(line):
            paragraph = None
    return found


def mask_code(lines: list[str]) -> list[str]:
    """코드 블록과 인라인 코드를 같은 길이의 공백으로 바꾼다."""
    code, _ = fenced_lines(lines)
    text = "\n".join("" if i in code else line for i, line in enumerate(lines))
    text = _CODE_SPAN.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    return text.split("\n")


def links(lines: list[str]) -> list[Link]:
    found: list[Link] = []
    for i, line in enumerate(mask_code(lines)):
        for match in _WIKI.finditer(line):
            target = match[1].replace("\\|", "|").split("|", 1)[0].split("#", 1)[0].strip()
            found.append(Link(i, match[0], target, True))
        for match in _INLINE.finditer(line):
            if not _URL.match(match[1]):
                found.append(Link(i, match[0], unquote(match[1].split("#", 1)[0]), False))
    return found


def demote(lines: list[str], top: int) -> list[str]:
    """가장 높은 제목이 top 단계가 되도록 내린다. 글자는 그대로 두며 6단계에서 멈춘다."""
    found = headings(lines)
    if not found:
        return list(lines)
    shift = max(0, top - min(h.level for h in found))
    if shift == 0 and all(h.underline is None for h in found):
        return list(lines)
    result = list(lines)
    for h in reversed(found):
        marks = "#" * min(6, h.level + shift)
        if h.underline is None:
            result[h.line] = re.sub(r"^ {0,3}#{1,6}", marks, result[h.line], count=1)
        elif h.underline == h.line + 1:
            result[h.line : h.underline + 1] = [f"{marks} {result[h.line].strip()}"]
        else:  # 여러 줄 문단 아래의 선은 제목보다 구분선으로 쓴 경우가 많다.
            result.insert(h.underline, "")
    return result
