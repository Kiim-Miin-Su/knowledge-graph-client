"""Vault 안의 노트를 모아 중복 ID, 끊어진 링크, 잘못된 관계와 분류를 찾는다. 파일은 바꾸지 않는다."""
from __future__ import annotations

import os
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from kgclient import markdown
from kgclient.rules import ERROR, SECTIONS, WARNING, Document, Problem, read, validate

ROOT = "Notes"
INBOX = "Inbox"
PUBLISH = "Publish"
TEMPLATES = "templates"
DOMAINS = f"{TEMPLATES}/domains.md"  # 대분류로 쓸 값을 한 줄에 하나씩 적은 목록
GOALS = f"{TEMPLATES}/goals.md"  # 목표로 정한 개념의 이름을 한 줄에 하나씩 적은 목록
_RELATION = re.compile(r"^\s*[-*+][ \t]+([A-Z][A-Z_]+)[ \t]+\[\[")
_NOTE_NAME = re.compile(r"^n-(.+)\.md$")
_ITEM = re.compile(r"^\s*[-*+][ \t]+(.+?)\s*$")

# 관계: (출발 조건, 도착 조건). 각 조건은 type 또는 kind이며 None은 아직 검사하지 않는다.
RELATIONS: dict[str, tuple[str | None, str | None]] = {
    "RELATED_TO": (None, None),
    "PART_OF": ("knowledge", "knowledge"),
    "PREREQUISITE_OF": ("knowledge", "knowledge"),
    "IN_CONTEXT": ("record", "context"),
    "STUDIES": ("record", "knowledge"),
    "APPLIES": ("record", "knowledge"),
    "IMPLEMENTS": (None, "decision"),
    "EVIDENCES": (None, None),
    "SUPERSEDES": ("decision", "decision"),
    "TARGETS": (None, None),
}


class VaultError(ValueError):
    pass


def relation_at(doc: Document, link: markdown.Link, section: str = "참조") -> str | None:
    """한 구역에 `- STUDIES [[n-id|이름]]`처럼 적은 관계 이름."""
    if not link.wiki or doc.section_at(link.line) != section:
        return None
    found = _RELATION.match(doc.body[link.line])
    return found[1] if found else None


def type_problem(name: str, source: Document, target: Document) -> str | None:
    """관계의 출발과 도착으로 쓸 수 없는 유형이면 그 이유."""
    for label, side, expected in zip(("출발", "도착"), (source, target), RELATIONS[name]):
        actual = (side.props.get("type"), side.props.get("kind"))
        if expected and expected not in actual:
            return f"{name}의 {label}은 {expected}여야 하는데 {actual[0]}/{actual[1]}입니다"
    return None


@dataclass
class Note:
    path: Path
    relative: str
    data: bytes
    doc: Document
    problems: list[Problem] = field(default_factory=list)

    @property
    def in_inbox(self) -> bool:
        parts = self.relative.split("/")
        return len(parts) > 2 and parts[1] == INBOX

    @property
    def is_draft(self) -> bool:
        """수집함에서 아직 ID를 받지 않은 메모. 형식 오류로 세지 않는다."""
        return self.in_inbox and not self.doc.problems and self.doc.props.get("id") in (None, "")

    @property
    def id(self) -> str | None:
        value = self.doc.props.get("id")
        return value if isinstance(value, str) and value else None

    @property
    def is_concept(self) -> bool:
        return not self.doc.problems and self.id is not None and self.doc.props.get("type") == "knowledge"


def normalize(text: str) -> str:
    """macOS는 한글 파일명을 자모로 풀어 저장할 수 있어 NFC로 맞춰 비교한다."""
    return unicodedata.normalize("NFC", text).casefold()


def name_key(text: str) -> str:
    """'사가 패턴'과 '사가패턴'처럼 표기만 다른 이름을 같은 이름으로 본다."""
    return re.sub(r"[\s_-]+", "", normalize(text)) or normalize(text)


def name_pattern(name: str) -> re.Pattern:
    """'사가 패턴'과 '사가패턴'은 같은 이름이고, 'AI'는 'main'에 나온 것이 아니다. 한글 뒤에는 조사가 붙을 수 있다."""
    words = [re.escape(word) for word in re.split(r"[\s_-]+", normalize(name)) if word]
    if not words:
        return re.compile("(?!)")
    before = "(?<![가-힣])" if "가" <= words[0][0] <= "힣" else "(?<![a-z0-9])"
    after = "(?![a-z0-9])" if words[-1][-1].isascii() else ""
    return re.compile(before + r"[\s_-]*".join(words) + after)


def vault_root(folder: Path) -> Path:
    root = folder.expanduser().resolve()
    if not (root / ROOT).is_dir():
        raise VaultError(f"{root} 안에 {ROOT} 폴더가 없습니다")
    return root


def walk(root: Path) -> list[str]:
    """Vault의 파일 경로. 숨김 파일, 심볼릭 링크, 안에 든 코드 저장소는 건너뛴다."""
    found: list[str] = []
    for folder, directories, files in os.walk(root):
        here = Path(folder)
        directories[:] = sorted(
            name
            for name in directories
            if not name.startswith(".") and not (here / name).is_symlink() and not (here / name / ".git").exists()
        )
        for name in sorted(files):
            if not name.startswith(".") and not (here / name).is_symlink():
                found.append((here / name).relative_to(root).as_posix())
    return found


def is_note(relative: str) -> bool:
    return (
        relative.startswith(f"{ROOT}/")
        and not relative.startswith((f"{ROOT}/{PUBLISH}/", f"{ROOT}/Templates/"))
        and relative.endswith(".md")
    )


class Names:
    """링크에 적힌 이름이 어느 파일을 가리키는지 찾는다."""

    def __init__(self, root: Path, files: list[str]):
        self._root = root
        self._by_path: dict[str, list[str]] = defaultdict(list)
        self._by_name: dict[str, set[str]] = defaultdict(set)
        self._by_title: dict[str, set[str]] = defaultdict(set)
        for relative in files:
            name = relative.rsplit("/", 1)[-1]
            self._by_path[normalize(relative)].append(relative)
            self._by_name[normalize(name)].add(relative)
            if name.lower().endswith(".md"):
                self._by_name[normalize(name[:-3])].add(relative)

    def add_titles(self, relative: str, names: list[str]) -> None:
        for name in names:
            if name.strip():
                self._by_title[normalize(name.strip())].add(relative)

    def named(self, name: str) -> list[str]:
        return sorted(self._by_name.get(normalize(name), ()))

    def resolve(self, source: str, target: str, wiki: bool) -> list[str]:
        """링크가 가리킬 수 있는 파일. 하나면 확정, 없으면 끊김, 여럿이면 모호함이다."""
        if not target:
            return [source]
        folder = source.rsplit("/", 1)[0]
        if not wiki or target.startswith(("./", "../")):
            wanted = normalize(os.path.normpath(f"{folder}/{target}"))
            found = self._at(wanted)
            try:
                outside_index = not found and (self._root / folder / target).exists()
            except (OSError, ValueError):  # 너무 길거나 경로로 쓸 수 없는 글자
                outside_index = False
            return [wanted] if outside_index else found
        key = normalize(target.lstrip("/"))
        if "/" in key:
            same_name = self._by_name.get(key.rsplit("/", 1)[-1], ())
            return self._at(key) or sorted(
                f for f in same_name if normalize(f).endswith(("/" + key, "/" + key + ".md"))
            )
        return sorted(self._by_name.get(key) or self._by_title.get(key) or ())

    def _at(self, key: str) -> list[str]:
        return self._by_path.get(key, []) + self._by_path.get(key + ".md", [])


class Vault:
    def __init__(self, root: Path):
        self.root = vault_root(root)
        self._files = files = walk(self.root)
        self._names = Names(self.root, files)
        self.notes: list[Note] = []
        for relative in files:
            if is_note(relative):
                path = self.root / relative
                data = path.read_bytes()
                self.notes.append(Note(path, relative, data, read(data)))
        self._note_at = {note.relative: note for note in self.notes}
        self.by_id: dict[str, list[Note]] = defaultdict(list)
        for note in self.notes:
            if note.id:
                self.by_id[note.id].append(note)
            self._names.add_titles(note.relative, [note.doc.title, *note.doc.texts("aliases")])

    def named(self, name: str) -> list[str]:
        return self._names.named(name)

    @property
    def concepts(self) -> list[Note]:
        return [note for note in self.notes if note.is_concept]

    @cached_property
    def domains(self) -> list[str] | None:
        """사용자가 정한 대분류. 목록 파일이 없으면 None이며 검사하지 않는다."""
        return self._items(DOMAINS)

    @cached_property
    def goals(self) -> list[str]:
        """사용자가 목표로 정한 개념의 이름."""
        return self._items(GOALS) or []

    def _items(self, relative: str) -> list[str] | None:
        if relative not in self._files:
            return None
        doc = read((self.root / relative).read_bytes())
        return [item[1] for item in map(_ITEM.match, markdown.mask_code(doc.body)) if item]

    @cached_property
    def _templates(self) -> dict[tuple, list[Document]]:
        """type/kind마다 쓰는 템플릿."""
        found: dict[tuple, list[Document]] = defaultdict(list)
        for relative in self._files:
            if relative.startswith(f"{TEMPLATES}/") and relative.endswith(".md") and relative != DOMAINS:
                doc = read((self.root / relative).read_bytes())
                kind = _kind(doc)
                if all(isinstance(part, str) for part in kind):
                    found[kind].append(doc)
        return dict(found)

    @cached_property
    def _template_headings(self) -> dict[tuple, set[str]]:
        """type/kind마다 템플릿의 '내 기록'에 있는 소제목. 템플릿 파일이 목록의 원본이다."""
        return {kind: {h.text for doc in docs for h in own_headings(doc)} for kind, docs in self._templates.items()}

    def template_lines(self, doc: Document) -> set[str]:
        """이 노트의 템플릿에 처음부터 있던 줄. 노트에 남아 있어도 내가 적은 글이 아니다."""
        return {line.strip() for template in self._templates.get(_kind(doc), ()) for line in template.body}

    def with_form(self, data: bytes) -> bytes:
        """`내 기록`에 적은 글도 이 종류의 소제목도 없으면 템플릿의 양식을 넣는다. 그 밖에는 받은 그대로 돌려준다.

        종류를 바꾼 노트에 남은 예전 종류의 빈 양식도 이때 새 종류의 양식으로 바뀐다.
        """
        doc = read(data)
        templates = [] if validate(doc) else self._templates.get(_kind(doc), [])
        if len(templates) != 1 or [h.text for h in templates[0].headings if h.level == 2] != SECTIONS:
            return data
        first, last = _mine(templates[0])
        form = templates[0].body[first:last]
        known = {h.text for h in own_headings(templates[0])}
        if not any(line.strip() for line in form) or any(h.text in known for h in own_headings(doc)):
            return data
        return self._rewritten(data, doc, form)

    def without_form(self, data: bytes) -> bytes:
        """`내 기록`에 템플릿의 양식만 남아 있고 적은 글이 없으면 비운다. 그 밖에는 받은 그대로 돌려준다."""
        doc = read(data)
        if validate(doc) or not any(line.strip() for line in doc.body[slice(*_mine(doc))]):
            return data
        return self._rewritten(data, doc, [""])

    def _rewritten(self, data: bytes, doc: Document, mine: list[str]) -> bytes:
        """`내 기록`을 mine으로 바꾼다. 어느 템플릿에도 없는 줄이 하나라도 있으면 내가 적은 글이므로 바꾸지 않는다."""
        start, end = _mine(doc)
        given = {line.strip() for found in self._templates.values() for template in found for line in template.body}
        if any(markdown.written(line, given) for line in doc.body[start:end]):
            return data
        lines = data.decode("utf-8").split("\n")
        end_of_line = "\r" if lines[0].endswith("\r") else ""
        at = doc.body_line - 1
        lines[at + start : at + end] = [line + end_of_line for line in mine]
        result = "\n".join(lines).encode("utf-8")
        return data if validate(read(result)) else result

    def related(self, note: Note, section: str = "참조") -> list[tuple[str, Note | None]]:
        """한 구역에 적은 (관계, 대상). 대상을 하나로 정할 수 없으면 None이다."""
        found = []
        for link in markdown.links(note.doc.body):
            name = relation_at(note.doc, link, section)
            if name:
                found.append((name, self.target(note, link.target)))
        return found

    def target(self, note: Note, name: str) -> Note | None:
        """노트에서 [[name]]으로 걸었을 때 가리키는 노트."""
        files = self._names.resolve(note.relative, name, True)
        return self._note_at.get(files[0]) if len(files) == 1 else None

    def unclear(self, note: Note) -> list[markdown.Link]:
        """대상이 없거나 여럿인 링크. AI 제안은 보지 않는다."""
        return [
            link
            for link in markdown.links(note.doc.body)
            if note.doc.section_at(link.line) != "AI 제안"
            and len(self._names.resolve(note.relative, link.target, link.wiki)) != 1
        ]

    def broken_by_move(self, note: Note, to: str) -> int:
        """노트를 옮기면 대상이 달라지는 링크의 수. 다른 문서에서 이 노트로 건 링크와 이 노트의 링크를 모두 본다."""

        def moved(relative: str) -> str:
            return to if relative == note.relative else relative

        after = Names(self.root, [moved(relative) for relative in self._files])
        for other in self.notes:
            after.add_titles(moved(other.relative), [other.doc.title, *other.doc.texts("aliases")])
        broken = 0
        for relative in self._files:
            if relative.endswith(".md"):
                known = self._note_at.get(relative)
                doc = known.doc if known else read((self.root / relative).read_bytes())
                for link in markdown.links(doc.body):
                    before = self._names.resolve(relative, link.target, link.wiki)
                    now = after.resolve(moved(relative), link.target, link.wiki)
                    broken += len(before) == 1 and now != [moved(before[0])]
        return broken

    def parents(self) -> dict[str, set[str]]:
        """개념 ID마다 PART_OF로 적은 상위 개념의 ID."""
        return {
            note.id: {target.id for name, target in self.related(note) if name == "PART_OF" and target and target.id}
            for note in self.concepts
        }

    def check(self) -> None:
        parents: dict[str, set[str]] = defaultdict(set)
        for note in self.notes:
            note.problems = [] if note.is_draft else validate(note.doc)
            if note.doc.problems:
                continue
            self._check_identity(note)
            self._check_links(note, parents)
            if not note.is_draft:
                self._check_vocabulary(note)
        self._check_concept_names()
        for note in self.notes:
            if note.id and reaches(parents, note.id, note.id):
                note.problems.append(Problem("CYCLE", "PART_OF 관계가 자기 자신으로 돌아옵니다"))
            if note.id and len(parents.get(note.id, ())) > 1:
                message = "상위 개념(PART_OF)은 하나만 둡니다. 다른 묶음과의 관련은 RELATED_TO로 적습니다"
                note.problems.append(Problem("PARENTS", message, level=WARNING))

    def _check_identity(self, note: Note) -> None:
        if not note.id:
            return
        others = [other.relative for other in self.by_id[note.id] if other is not note]
        if others:
            note.problems.append(Problem("DUPLICATE_ID", f"같은 id가 다른 파일에도 있습니다: {', '.join(others)}"))
        name = _NOTE_NAME.match(note.path.name)
        if name and name[1] != note.id:
            note.problems.append(Problem("FILE_NAME", f"파일명은 n-{note.id}.md여야 합니다"))

    def _check_vocabulary(self, note: Note) -> None:
        """소제목과 대분류가 사용자가 정한 목록에 있는지 본다. 글을 쓰는 일은 막지 않으므로 주의로만 알린다."""
        allowed = self._template_headings.get(_kind(note.doc))
        for heading in own_headings(note.doc) if allowed else ():
            if heading.text not in allowed:
                message = f"템플릿에 없는 소제목입니다: {heading.text}"
                note.problems.append(Problem("HEADING", message, note.doc.body_line + heading.line, WARNING))
        for domain in note.doc.texts("domains") if self.domains is not None else ():
            if domain not in self.domains:
                message = f"목록에 없는 대분류입니다: {domain}. {DOMAINS}에 있는 값: {', '.join(self.domains)}"
                note.problems.append(Problem("DOMAIN", message, level=WARNING))

    def _check_concept_names(self) -> None:
        titles: dict[str, list[Note]] = defaultdict(list)
        names: dict[str, list[Note]] = defaultdict(list)
        for note in self.concepts:
            titles[name_key(note.doc.title)].append(note)
            for key in {name_key(name) for name in (note.doc.title, *note.doc.texts("aliases"))}:
                names[key].append(note)
        for key, same in names.items():
            for note in same if len(same) > 1 else ():
                others = ", ".join(other.relative for other in same if other is not note)
                if name_key(note.doc.title) == key and len(titles[key]) > 1:
                    message = f"제목이 같은 개념이 있습니다: {others}. 뜻이 다르면 제목에 맥락을 덧붙입니다"
                    note.problems.append(Problem("CONCEPT_NAME", message))
                else:
                    message = f"제목이나 별칭이 다른 개념과 겹칩니다: {others}"
                    note.problems.append(Problem("CONCEPT_NAME", message, level=WARNING))

    def _check_links(self, note: Note, parents: dict[str, set[str]]) -> None:
        for link in markdown.links(note.doc.body):
            section = note.doc.section_at(link.line)
            if section == "AI 제안":
                continue
            line = note.doc.body_line + link.line
            formal_reference = section == "참조" and not note.in_inbox
            level = ERROR if formal_reference else WARNING
            found = self._names.resolve(note.relative, link.target, link.wiki)
            if not found:
                note.problems.append(Problem("UNRESOLVED", f"링크 대상을 찾지 못했습니다: {link.raw}", line, level))
            elif len(found) > 1:
                note.problems.append(
                    Problem("AMBIGUOUS", f"링크 대상이 여럿입니다: {link.raw} → {', '.join(found)}", line, level)
                )
            relation = relation_at(note.doc, link)
            if relation:
                target = self._note_at.get(found[0]) if len(found) == 1 else None
                self._check_relation(note, relation, target, line, parents)

    def _check_relation(
        self, note: Note, name: str, target: Note | None, line: int, parents: dict[str, set[str]]
    ) -> None:
        if name not in RELATIONS:
            note.problems.append(Problem("RELATION", f"관계 사전에 없는 이름이라 제안으로만 둡니다: {name}", line, WARNING))
            return
        if target is None:
            return
        if target is note:
            note.problems.append(Problem("RELATION", f"{name}이(가) 자기 자신을 가리킵니다", line))
            return
        wrong_type = type_problem(name, note.doc, target.doc)
        if wrong_type:
            note.problems.append(Problem("RELATION", wrong_type, line))
            return
        if name == "PART_OF" and note.id and target.id:
            parents[note.id].add(target.id)


def _kind(doc: Document) -> tuple:
    return doc.props.get("type"), doc.props.get("kind")


def _mine(doc: Document) -> tuple[int, int]:
    """'내 기록'의 제목 다음 줄부터 '참조' 앞까지. 구역 네 개가 순서대로 있는 글에만 쓴다."""
    mine, references = [h for h in doc.headings if h.level == 2][1:3]
    return (mine.line if mine.underline is None else mine.underline) + 1, references.line


def own_headings(doc: Document) -> list[markdown.Heading]:
    """'내 기록'의 ### 소제목. 원문은 받은 글 그대로이므로 보지 않는다."""
    return [h for h in doc.headings if h.level == 3 and doc.section_at(h.line) == "내 기록"]


def reaches(parents: dict[str, set[str]], start: str, goal: str) -> bool:
    seen: set[str] = set()
    stack = list(parents.get(start, ()))
    while stack:
        current = stack.pop()
        if current == goal:
            return True
        if current not in seen:
            seen.add(current)
            stack.extend(parents.get(current, ()))
    return False
