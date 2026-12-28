"""Vault 안의 노트를 모아 중복 ID, 끊어진 링크, 잘못된 관계를 찾는다. 파일은 바꾸지 않는다."""
from __future__ import annotations

import os
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from kgclient import markdown
from kgclient.rules import ERROR, WARNING, Document, Problem, read, validate

ROOTS = ("Local", "Sync")
INBOX = "Inbox"
_RELATION = re.compile(r"^\s*[-*+][ \t]+([A-Z][A-Z_]+)[ \t]+\[\[")
_NOTE_NAME = re.compile(r"^n-(.+)\.md$")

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


def _key(text: str) -> str:
    """macOS는 한글 파일명을 자모로 풀어 저장할 수 있어 NFC로 맞춰 비교한다."""
    return unicodedata.normalize("NFC", text).casefold()


class Vault:
    def __init__(self, root: Path):
        self.root = root.expanduser().resolve()
        if not any((self.root / name).is_dir() for name in ROOTS):
            raise VaultError(f"{self.root} 안에 Local 또는 Sync 폴더가 없습니다")
        self._files: list[str] = list(self._walk())
        self._by_name: dict[str, set[str]] = defaultdict(set)
        for relative in self._files:
            name = relative.rsplit("/", 1)[-1]
            self._by_name[_key(name)].add(relative)
            if name.lower().endswith(".md"):
                self._by_name[_key(name[:-3])].add(relative)
        self.notes: list[Note] = []
        for relative in self._files:
            if relative.split("/", 1)[0] in ROOTS and "/" in relative and relative.endswith(".md"):
                path = self.root / relative
                data = path.read_bytes()
                self.notes.append(Note(path, relative, data, read(data)))
        self._note_at = {note.relative: note for note in self.notes}
        self.by_id: dict[str, list[Note]] = defaultdict(list)
        self._by_title: dict[str, set[str]] = defaultdict(set)
        for note in self.notes:
            if note.id:
                self.by_id[note.id].append(note)
            aliases = note.doc.props.get("aliases")
            names = [note.doc.title] + (aliases if isinstance(aliases, list) else [])
            for name in names:
                if isinstance(name, str) and name.strip():
                    self._by_title[_key(name.strip())].add(note.relative)

    def _walk(self):
        """숨김 파일, 심볼릭 링크, 안에 든 코드 저장소는 건너뛴다."""
        for folder, directories, files in os.walk(self.root):
            here = Path(folder)
            directories[:] = sorted(
                name
                for name in directories
                if not name.startswith(".")
                and not (here / name).is_symlink()
                and not (here / name / ".git").exists()
            )
            for name in sorted(files):
                if not name.startswith(".") and not (here / name).is_symlink():
                    yield (here / name).relative_to(self.root).as_posix()

    def named(self, name: str) -> list[str]:
        return sorted(self._by_name.get(_key(name), ()))

    def resolve(self, note: Note, link: markdown.Link) -> list[str]:
        """링크가 가리킬 수 있는 파일. 하나면 확정, 없으면 끊김, 여럿이면 모호함이다."""
        if not link.target:
            return [note.relative]
        folder = note.relative.rsplit("/", 1)[0]
        if not link.wiki or link.target.startswith(("./", "../")):
            wanted = _key(os.path.normpath(f"{folder}/{link.target}"))
            found = [f for f in self._files if _key(f) in (wanted, wanted + ".md")]
            try:
                outside_index = not found and (self.root / folder / link.target).exists()
            except (OSError, ValueError):  # 너무 길거나 경로로 쓸 수 없는 글자
                outside_index = False
            return [wanted] if outside_index else found
        target = _key(link.target.lstrip("/"))
        if "/" in target:
            exact = [f for f in self._files if _key(f) in (target, target + ".md")]
            return exact or [f for f in self._files if _key(f).endswith(("/" + target, "/" + target + ".md"))]
        return sorted(self._by_name.get(target) or self._by_title.get(target) or ())

    def check(self) -> None:
        parents: dict[str, set[str]] = defaultdict(set)
        for note in self.notes:
            note.problems = [] if note.is_draft else validate(note.doc)
            if note.doc.problems:
                continue
            self._check_identity(note)
            self._check_links(note, parents)
        for note in self.notes:
            if note.id and _reaches(parents, note.id, note.id):
                note.problems.append(Problem("CYCLE", "PART_OF 관계가 자기 자신으로 돌아옵니다"))

    def _check_identity(self, note: Note) -> None:
        if not note.id:
            return
        others = [other.relative for other in self.by_id[note.id] if other is not note]
        if others:
            note.problems.append(Problem("DUPLICATE_ID", f"같은 id가 다른 파일에도 있습니다: {', '.join(others)}"))
        name = _NOTE_NAME.match(note.path.name)
        if name and name[1] != note.id:
            note.problems.append(Problem("FILE_NAME", f"파일명은 n-{note.id}.md여야 합니다"))
        elif not name and not note.in_inbox:
            note.problems.append(Problem("FILE_NAME", f"정식 노트의 파일명은 n-{note.id}.md를 권장합니다", level=WARNING))

    def _check_links(self, note: Note, parents: dict[str, set[str]]) -> None:
        for link in markdown.links(note.doc.body):
            section = note.doc.section_at(link.line)
            if section == "AI 제안":
                continue
            line = note.doc.body_line + link.line
            formal_reference = section == "참조" and not note.in_inbox
            level = ERROR if formal_reference else WARNING
            found = self.resolve(note, link)
            if not found:
                note.problems.append(Problem("UNRESOLVED", f"링크 대상을 찾지 못했습니다: {link.raw}", line, level))
            elif len(found) > 1:
                note.problems.append(
                    Problem("AMBIGUOUS", f"링크 대상이 여럿입니다: {link.raw} → {', '.join(found)}", line, level)
                )
            relation = _RELATION.match(note.doc.body[link.line]) if section == "참조" and link.wiki else None
            if relation:
                target = self._note_at.get(found[0]) if len(found) == 1 else None
                self._check_relation(note, relation[1], target, line, parents)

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
        for label, side, expected in zip(("출발", "도착"), (note, target), RELATIONS[name]):
            actual = (side.doc.props.get("type"), side.doc.props.get("kind"))
            if expected and expected not in actual:
                note.problems.append(
                    Problem("RELATION", f"{name}의 {label}은 {expected}여야 하는데 {actual[0]}/{actual[1]}입니다", line)
                )
                return
        if name == "PART_OF" and note.id and target.id:
            parents[note.id].add(target.id)


def _reaches(parents: dict[str, set[str]], start: str, goal: str) -> bool:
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
