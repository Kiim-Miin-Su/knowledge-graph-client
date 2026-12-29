"""노트를 검색하기 좋게 나눠 Vault 밖의 SQLite에 둔다. 언제든 지우고 다시 만들 수 있는 사본이다."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Collection
from pathlib import Path

from kgclient import markdown
from kgclient.rules import SECTIONS, Document, read
from kgclient.store import Store, digest
from kgclient.vault import RELATIONS, TEMPLATES, Names, is_note, normalize, relation_at, walk

_VERSION = 3  # 표, 토큰 규칙, AI에 보이는 기준을 바꾸면 올린다. 다른 판의 색인은 버리고 다시 만든다.
_CHUNK = 1200
_SCHEMA = """
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE note (
    path TEXT PRIMARY KEY, stamp TEXT NOT NULL, id TEXT, title TEXT NOT NULL, plain_title TEXT NOT NULL,
    aliases TEXT NOT NULL, reviewed INTEGER NOT NULL, external INTEGER NOT NULL);
CREATE TABLE chunk (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, line INTEGER NOT NULL, section TEXT NOT NULL,
    text TEXT NOT NULL, plain TEXT NOT NULL);
CREATE INDEX chunk_path ON chunk (path);
CREATE VIRTUAL TABLE terms USING fts5 (
    title, names, heading, body, tokenize = "unicode61 remove_diacritics 0 tokenchars '+#_'");
CREATE TABLE link (path TEXT NOT NULL, target TEXT NOT NULL, wiki INTEGER NOT NULL, relation TEXT NOT NULL);
CREATE INDEX link_path ON link (path);
CREATE TABLE edge (source TEXT, target TEXT, relation TEXT, PRIMARY KEY (source, target, relation)) WITHOUT ROWID;
CREATE INDEX edge_target ON edge (target);
"""
_WORD = re.compile(r"[가-힣]+|[A-Za-z0-9_]+[+#]*|[^\W\d_A-Za-z가-힣]+")
_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def tokens(text: str) -> list[str]:
    """한글은 두 글자씩 겹쳐 자르고, 코드 이름은 전체와 낱말로 나눈다.

    형태소 분석 없이도 '결제를'과 '결제', paymentService와 service가 서로 만난다.
    """
    found: list[str] = []
    for word in _WORD.findall(unicodedata.normalize("NFC", text)):
        if "가" <= word[0] <= "힣":
            found += [word[i : i + 2] for i in range(len(word) - 1)] or [word]
        elif word[0].isascii():
            found.append(word.casefold())
            parts = _PART.findall(word)
            if len(parts) > 1:
                found += [part.casefold() for part in parts]
        else:
            found += list(word.casefold())
    return found


def is_external(doc: Document) -> bool:
    """AI 앱에 보여도 되는 노트. 폴더와 상관없이 노트의 ai 속성으로만 정하고, 읽을 수 없는 속성은 허락으로 보지 않는다."""
    return not doc.problems and doc.props.get("ai") == "external"


class Index:
    def __init__(self, store: Store):
        self.root = store.vault
        store.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._file = store.folder / "index.sqlite"
        try:
            self._open()
        except sqlite3.DatabaseError as error:
            self.db.close()
            if isinstance(error, sqlite3.OperationalError):  # 잠김처럼 파일은 멀쩡한 경우
                raise
            self._file.unlink()  # 깨진 색인은 노트에서 다시 만든다
            self._open()

    def _open(self) -> None:
        self.db = sqlite3.connect(self._file, timeout=30, isolation_level=None)
        os.chmod(self._file, 0o600)
        self.db.execute("BEGIN IMMEDIATE")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version != _VERSION or self._meta("root") != str(self.root):
            for (name,) in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('meta','note','chunk','terms','link','edge')"
            ).fetchall():
                self.db.execute(f"DROP TABLE {name}")
            for statement in _SCHEMA.split(";\n"):
                self.db.execute(statement)
            self._set_meta("root", str(self.root))
            self.db.execute(f"PRAGMA user_version = {_VERSION}")
        self.db.execute("COMMIT")

    def __enter__(self) -> "Index":
        return self

    def __exit__(self, *error) -> None:
        self.db.close()

    def refresh(self) -> int:
        """바뀐 파일만 다시 읽는다. 바뀐 노트 수를 돌려준다."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            changed = self._refresh()
            self.db.execute("COMMIT")
            return changed
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def text(self, relative: str) -> str:
        """방금 색인한 판과 파일이 같을 때만 원문을 준다. 그사이 바뀌었으면 보여도 되는지 다시 판단해야 한다."""
        path = self.root / relative
        data = path.read_bytes()
        stamp = self.db.execute("SELECT stamp FROM note WHERE path = ?", (relative,)).fetchone()[0]
        if stamp != _stamp(path):
            raise OSError("읽는 사이에 노트가 바뀌었습니다. 다시 시도해 주세요")
        return data.decode("utf-8")

    def _refresh(self) -> int:
        files = walk(self.root)
        known = dict(self.db.execute("SELECT path, stamp FROM note"))
        given = _given(self.root, files)
        forms = digest(json.dumps(sorted((kind, sorted(lines)) for kind, lines in given.items())).encode())
        same_forms = self._meta("forms") == forms  # 템플릿을 고치면 빈 양식으로 볼 줄이 달라진다
        changed = 0
        for relative in filter(is_note, files):
            path = self.root / relative
            try:
                stamp = _stamp(path)
                if known.pop(relative, None) == stamp and same_forms:
                    continue
                data = path.read_bytes()
            except FileNotFoundError:  # 훑는 사이에 지워졌다. 다음 검색 때 반영한다.
                continue
            self._remove(relative)
            self._add(relative, stamp, data, given)
            changed += 1
        self._set_meta("forms", forms)
        for relative in known:
            self._remove(relative)
            changed += 1
        listing = "\n".join(files)
        if changed or self._meta("files") != listing:  # 이름이 바뀌면 다른 노트의 링크도 달라진다
            self._connect(files)
            self._set_meta("files", listing)
        return changed

    def _add(self, relative: str, stamp: str, data: bytes, given: dict[str, set[str]]) -> None:
        doc = read(data)
        body = doc.body
        if doc.problems:  # 속성을 읽을 수 없어도 내용은 찾을 수 있게 한다
            body = markdown.split_lines(data.decode("utf-8", "replace"))
        title = next((h.text for h in markdown.headings(body) if h.level == 1 and h.text), Path(relative).stem)
        names = " ".join(doc.texts("aliases") + doc.texts("keywords") + doc.texts("domains"))
        note_id = doc.props.get("id")
        reviewed = bool(note_id) and doc.props.get("agent_review") != "pending"
        self.db.execute(
            "INSERT INTO note VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                relative, stamp, note_id if isinstance(note_id, str) else None, title, normalize(title),
                "\n".join(doc.texts("aliases")), reviewed, is_external(doc),
            ),
        )  # fmt: skip
        for line, section, heading, text in _chunks(body, title, given.get(_kind(doc), ())):
            plain = normalize("\n".join((title, names, heading, text)))
            row = self.db.execute(
                "INSERT INTO chunk (path, line, section, text, plain) VALUES (?, ?, ?, ?, ?)",
                (relative, doc.body_line + line, section, text, plain),
            )
            columns = [" ".join(tokens(value)) for value in (title, names, heading, text)]
            self.db.execute("INSERT INTO terms (rowid, title, names, heading, body) VALUES (?, ?, ?, ?, ?)", (row.lastrowid, *columns))
        if not doc.problems:
            for link in markdown.links(body):
                if doc.section_at(link.line) != "AI 제안":  # 제안은 사용자가 확인하기 전까지 연결로 보지 않는다
                    relation = relation_at(doc, link)
                    self.db.execute(
                        "INSERT INTO link VALUES (?, ?, ?, ?)",
                        (relative, link.target, link.wiki, relation if relation in RELATIONS else ""),
                    )

    def _remove(self, relative: str) -> None:
        self.db.execute("DELETE FROM terms WHERE rowid IN (SELECT id FROM chunk WHERE path = ?)", (relative,))
        for table in ("chunk", "link", "note"):
            self.db.execute(f"DELETE FROM {table} WHERE path = ?", (relative,))

    def _connect(self, files: list[str]) -> None:
        """링크를 노트 사이의 연결로 바꾼다. 끊겼거나 여러 곳을 가리키면 잇지 않는다."""
        names = Names(self.root, files)
        notes = set()
        for path, title, aliases in self.db.execute("SELECT path, title, aliases FROM note"):
            notes.add(path)
            names.add_titles(path, [title, *aliases.split("\n")])
        self.db.execute("DELETE FROM edge")
        for source, target, wiki, relation in self.db.execute("SELECT path, target, wiki, relation FROM link").fetchall():
            found = names.resolve(source, target, bool(wiki))
            if len(found) == 1 and found[0] in notes and found[0] != source:
                self.db.execute("INSERT OR IGNORE INTO edge VALUES (?, ?, ?)", (source, found[0], relation))

    def _meta(self, name: str) -> str | None:
        try:
            row = self.db.execute("SELECT value FROM meta WHERE name = ?", (name,)).fetchone()
        except sqlite3.OperationalError:  # 아직 표가 없다
            return None
        return row[0] if row else None

    def _set_meta(self, name: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, value))


def _stamp(path: Path) -> str:
    now = path.stat()
    return f"{now.st_mtime_ns}-{now.st_ctime_ns}-{now.st_size}-{now.st_ino}"


def _kind(doc: Document) -> str:
    """템플릿을 고르는 이름. 종류를 읽을 수 없으면 빈 글자다."""
    parts = doc.props.get("type"), doc.props.get("kind")
    return "/".join(parts) if all(isinstance(part, str) for part in parts) else ""


def _given(root: Path, files: list[str]) -> dict[str, set[str]]:
    """type/kind마다 템플릿에 처음부터 있던 줄."""
    found: dict[str, set[str]] = {}
    for relative in files:
        if relative.startswith(f"{TEMPLATES}/") and relative.endswith(".md"):
            try:
                doc = read((root / relative).read_bytes())
            except FileNotFoundError:
                continue
            if _kind(doc):
                found.setdefault(_kind(doc), set()).update(line.strip() for line in doc.body)
    return found


def _chunks(body: list[str], title: str, given: Collection[str] = ()) -> list[tuple[int, str, str, str]]:
    """제목마다 나누고, 길면 코드 밖의 빈 줄에서 다시 나눈다. (본문 줄 번호, 구역, 소제목, 글)

    템플릿의 소제목 아래에 적은 글이 없으면 넣지 않는다. 빈 양식이 검색에 걸리지 않게 한다.
    """
    marks = {h.line: h for h in markdown.headings(body)}
    code, _ = markdown.fenced_lines(body)
    found: list[tuple[int, str, str, str]] = []
    section = heading = ""
    start, lines, size = 0, [], 0
    form = False  # 지금 조각의 소제목이 템플릿에서 온 것인지

    def close() -> None:
        text = "\n".join(lines).strip("\n")
        if form and not any(markdown.written(line, given) for line in lines):
            return
        if text.strip() or heading:
            skipped = next((i for i, line in enumerate(lines) if line.strip()), 0)
            found.append((start + skipped, section, heading, text))

    for i, line in enumerate(body):
        mark = marks.get(i)
        if mark:
            close()
            start, lines, size = i + 1, [], 0
            if mark.level <= 2:
                section = mark.text if mark.level == 2 else ""
            heading = "" if mark.text in (title, *SECTIONS) else mark.text
            form = line.strip() in given
            continue
        if size > _CHUNK and not line.strip() and i not in code:
            close()
            start, lines, size = i, [], 0
        lines.append(line)
        size += len(line)
    close()
    return found or [(0, "", "", "")]  # 본문이 비어도 제목으로 찾을 수 있게 한 조각은 둔다
