"""서버의 변경을 Vault에 반영한다. 확실하지 않으면 노트를 건드리지 않고 보류함에 둔다."""
from __future__ import annotations

import fcntl
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass

from kgclient import source
from kgclient.rules import check_structure, read
from kgclient.server import CursorExpired, Incoming, Server
from kgclient.store import Store, StoreError
from kgclient.vault import INBOX, ROOT, Note, Vault

_SCHEMA = """
CREATE TABLE IF NOT EXISTS checkpoint (vault TEXT, server TEXT, cursor TEXT NOT NULL, PRIMARY KEY (vault, server));
CREATE TABLE IF NOT EXISTS applied (
    vault TEXT, note_id TEXT, source TEXT NOT NULL, title TEXT NOT NULL, PRIMARY KEY (vault, note_id));
CREATE TABLE IF NOT EXISTS held (
    vault TEXT, note_id TEXT, reason TEXT NOT NULL, item TEXT NOT NULL, PRIMARY KEY (vault, note_id));
CREATE TABLE IF NOT EXISTS seen (vault TEXT, note TEXT, fingerprint TEXT NOT NULL, PRIMARY KEY (vault, note));
CREATE TABLE IF NOT EXISTS asked (vault TEXT PRIMARY KEY, day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS learning (vault TEXT, name TEXT, value TEXT NOT NULL, PRIMARY KEY (vault, name));
"""


class Hold(Exception):
    """자동으로 반영하면 안 되는 이유."""


@dataclass(frozen=True)
class Outcome:
    action: str  # 새 노트, 갱신, 그대로, 보류
    note_id: str
    detail: str


class State:
    """어디까지 받았고 마지막으로 어떤 원문을 넣었는지, 어떤 글까지 함께 봤는지 기억한다."""

    def __init__(self, store: Store):
        store.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.vault = str(store.vault)
        self.db = sqlite3.connect(store.folder / "sync.sqlite", isolation_level=None)
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    def cursor(self, server: str) -> str | None:
        row = self.db.execute("SELECT cursor FROM checkpoint WHERE vault=? AND server=?", (self.vault, server)).fetchone()
        return row[0] if row else None

    def save_cursor(self, server: str, cursor: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO checkpoint VALUES (?, ?, ?)", (self.vault, server, cursor))

    def applied(self, note_id: str) -> tuple[str, str] | None:
        return self.db.execute(
            "SELECT source, title FROM applied WHERE vault=? AND note_id=?", (self.vault, note_id)
        ).fetchone()

    def save_applied(self, note_id: str, fingerprint: str, title: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO applied VALUES (?, ?, ?, ?)", (self.vault, note_id, fingerprint, title))
        self.release(note_id)

    def hold(self, item: Incoming, reason: str) -> None:
        value = json.dumps(asdict(item), ensure_ascii=False)
        self.db.execute("INSERT OR REPLACE INTO held VALUES (?, ?, ?, ?)", (self.vault, item.note_id, reason, value))

    def held(self) -> list[tuple[Incoming, str]]:
        rows = self.db.execute("SELECT item, reason FROM held WHERE vault=? ORDER BY note_id", (self.vault,)).fetchall()
        return [(Incoming(**{**json.loads(item), "domains": tuple(json.loads(item)["domains"])}), why) for item, why in rows]

    def release(self, note_id: str) -> None:
        self.db.execute("DELETE FROM held WHERE vault=? AND note_id=?", (self.vault, note_id))

    def seen(self) -> dict[str, str]:
        """노트마다 마지막으로 함께 본 글의 지문."""
        return dict(self.db.execute("SELECT note, fingerprint FROM seen WHERE vault=?", (self.vault,)))

    def save_seen(self, note: str, fingerprint: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO seen VALUES (?, ?, ?)", (self.vault, note, fingerprint))

    def first_time_on(self, day: str) -> bool:
        """그날 처음 부른 한 번만 참이다. 대화 두 개가 동시에 시작해도 한쪽만 참이다."""
        saved = self.db.execute(
            "INSERT INTO asked VALUES (?, ?) ON CONFLICT (vault) DO UPDATE SET day=excluded.day WHERE day <> excluded.day",
            (self.vault, day),
        )
        return saved.rowcount == 1

    def learning(self, name: str) -> dict:
        """학습 현황을 마지막으로 보낸 것과 추천을 고르려고 한 것의 기록."""
        row = self.db.execute("SELECT value FROM learning WHERE vault=? AND name=?", (self.vault, name)).fetchone()
        return json.loads(row[0]) if row else {}

    def save_learning(self, name: str, value: dict) -> None:
        row = (self.vault, name, json.dumps(value, ensure_ascii=False))
        self.db.execute("INSERT OR REPLACE INTO learning VALUES (?, ?, ?)", row)


@contextmanager
def exclusive(store: Store, name: str = "sync.lock"):
    """자동 실행과 수동 실행이 같은 노트를 동시에 쓰지 않게 한다."""
    store.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(store.folder / name, "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise StoreError("다른 kg 명령이 같은 일을 하고 있습니다. 끝난 뒤 다시 실행해 주세요") from error
        yield


def pull(store: Store, state: State, server: Server) -> list[Outcome]:
    outcomes: list[Outcome] = []
    cursor = state.cursor(server.url)
    while True:
        try:
            page = server.changes(cursor)
        except CursorExpired:
            if cursor is None:
                raise
            cursor = None  # 노트 ID는 그대로이므로 처음부터 다시 받아도 늘지 않는다.
            continue
        vault = Vault(store.vault)
        for item in page.items:
            try:
                outcomes.append(apply(vault, store, state, item))
            except (Hold, source.SourceError, StoreError) as reason:
                state.hold(item, str(reason))
                outcomes.append(Outcome("보류", item.note_id, str(reason)))
        state.save_cursor(server.url, page.next_cursor)  # 반영하거나 보류함에 남긴 뒤에만 옮긴다.
        cursor = page.next_cursor
        if not page.has_more:
            return outcomes


def apply(vault: Vault, store: Store, state: State, item: Incoming, force: bool = False) -> Outcome:
    """force는 사용자가 보류함에서 받은 원문을 고른 경우다."""
    title = source.title_of(item)
    lines = source.render(item)
    received = source.fingerprint(lines)
    previous = state.applied(item.note_id)
    if previous == (received, title) and not force:  # 이미 넣은 내용이다. 그 뒤에 고치거나 지웠어도 그대로 둔다.
        state.release(item.note_id)
        return Outcome("그대로", item.note_id, "")
    note = _find(vault, item.note_id)
    if note is None:
        if previous and not force:
            raise Hold("Mac에서 지웠거나 Vault 밖으로 옮긴 노트입니다")
        relative = f"{ROOT}/{INBOX}/n-{item.note_id}.md"
        data = source.new_note(item)
        # Notion 템플릿으로 쓴 메모는 답이 이미 원문에 양식대로 있다. 빈 양식은 자유롭게 쓴 메모에만 넣는다
        store.create(relative, data if source.follows_template(read(data)) else vault.with_form(data))
        state.save_applied(item.note_id, received, title)
        return Outcome("새 노트", item.note_id, relative)

    if check_structure(note.doc):
        raise Hold(f"노트의 구역이 깨져 있습니다. kg check로 확인해 주세요: {note.relative}")
    if not force and note.doc.props.get("sync") is False:
        raise Hold(f"동기화에서 제외한 노트입니다: {note.relative}")
    current = source.fingerprint(source.source_lines(note.doc))
    if not force and current != received and (previous is None or current != previous[0]):
        raise Hold(f"원문 구역을 직접 고친 노트입니다: {note.relative}")
    new_title = title if previous and note.doc.title == previous[1] and title != previous[1] else None
    if current == received and new_title is None:
        state.save_applied(item.note_id, received, title)
        return Outcome("그대로", item.note_id, note.relative)
    after = source.replace_source(note.data, lines, new_title)
    if source.follows_template(read(after)):  # 폰에서 템플릿에 답을 적어 왔다. 먼저 넣어 둔 빈 양식은 걷는다
        after = vault.without_form(after)
    store.replace(note.relative, note.data, after, item.note_id)
    state.save_applied(item.note_id, received, title)
    return Outcome("갱신", item.note_id, note.relative)


def _find(vault: Vault, note_id: str) -> Note | None:
    found = vault.by_id.get(note_id, [])
    if len(found) > 1:
        raise Hold(f"같은 id의 파일이 여러 개입니다: {', '.join(note.relative for note in found)}")
    if not found:
        unreadable = vault.named(f"n-{note_id}.md")
        if unreadable:
            raise Hold(f"노트의 속성을 읽을 수 없습니다. kg check로 확인해 주세요: {unreadable[0]}")
        return None
    return found[0]
