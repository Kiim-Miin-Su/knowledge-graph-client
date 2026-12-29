"""개념의 등록. 등록한 구조와 지금 노트가 같은 개념만 분류와 AI의 선택에 쓴다.

Obsidian에서 개념 노트를 직접 만들거나 고치는 것은 막을 수 없다. 그래서 등록 기록을 Vault 밖에 두고 견준다.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, replace

from kgclient.index import is_external
from kgclient.rules import SECTIONS, read, validate
from kgclient.store import Store
from kgclient.vault import DOMAINS, ROOT, Note, Vault, name_key, reaches

FOLDER = f"{ROOT}/Concepts"
REGISTERED, CHANGED, UNREGISTERED = "등록", "바뀜", "미등록"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS registered (vault TEXT, id TEXT, structure TEXT NOT NULL, PRIMARY KEY (vault, id));
CREATE TABLE IF NOT EXISTS proposed (
    vault TEXT, note_id TEXT, relation TEXT, target TEXT, evidence TEXT, PRIMARY KEY (vault, note_id, relation, target, evidence));
"""


class ConceptError(ValueError):
    pass


@dataclass(frozen=True)
class Structure:
    """개념 노트에서 분류를 정하는 부분. 설명을 고쳐도 등록이 풀리지 않게 본문은 넣지 않는다."""

    title: str
    aliases: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    parents: tuple[str, ...] = ()  # 상위 개념의 ID. 대상을 찾지 못한 줄은 빈 글자다

    def dump(self) -> str:
        return json.dumps([self.title, sorted(self.aliases), sorted(self.domains), sorted(self.parents)], ensure_ascii=False)


@dataclass(frozen=True)
class Concept:
    note: Note
    structure: Structure
    status: str

    @property
    def id(self) -> str:
        return self.note.id or ""


class Registry:
    """등록한 개념과 이미 낸 제안. 읽기만 할 때는 파일을 만들지 않는다."""

    def __init__(self, store: Store, write: bool = False):
        file = store.folder / "concepts.sqlite"
        if write:
            store.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._vault = str(store.vault)
        self._db = sqlite3.connect(file if write or file.exists() else ":memory:", isolation_level=None)
        self._db.executescript(_SCHEMA)

    def __enter__(self) -> Registry:
        return self

    def __exit__(self, *error) -> None:
        self._db.close()

    def status(self, note_id: str, structure: Structure) -> str:
        row = self._db.execute("SELECT structure FROM registered WHERE vault=? AND id=?", (self._vault, note_id)).fetchone()
        return UNREGISTERED if row is None else REGISTERED if row[0] == structure.dump() else CHANGED

    def register(self, note_id: str, structure: Structure) -> None:
        self._db.execute("INSERT OR REPLACE INTO registered VALUES (?, ?, ?)", (self._vault, note_id, structure.dump()))

    def proposed(self, note_id: str, relation: str, target: str) -> list[str]:
        """전에 같은 제안을 낼 때 든 근거."""
        rows = self._db.execute(
            "SELECT evidence FROM proposed WHERE vault=? AND note_id=? AND relation=? AND target=?",
            (self._vault, note_id, relation, target),
        )
        return [evidence for (evidence,) in rows]

    def memory(self, note_id: str) -> list[tuple[str, str, str]]:
        """이 노트에 낸 제안의 (관계, 대상, 근거). 지금 노트에 없는 것은 거절한 것이다."""
        return self._db.execute(
            "SELECT relation, target, evidence FROM proposed WHERE vault=? AND note_id=? ORDER BY rowid", (self._vault, note_id)
        ).fetchall()

    def save_proposed(self, note_id: str, relation: str, target: str, evidence: str) -> None:
        row = (self._vault, note_id, relation, target, evidence)
        self._db.execute("INSERT OR IGNORE INTO proposed VALUES (?, ?, ?, ?, ?)", row)


def structure_of(vault: Vault, note: Note) -> Structure:
    parents = {(target.id or "") if target else "" for name, target in vault.related(note) if name == "PART_OF"}
    return Structure(note.doc.title, tuple(note.doc.texts("aliases")), tuple(note.doc.texts("domains")), tuple(sorted(parents)))


def concepts(vault: Vault, registry: Registry, external: bool = False) -> list[Concept]:
    """external이면 AI에 보여도 되는 개념만 준다."""
    found = []
    for note in vault.concepts:
        if not external or is_external(note.doc):
            structure = structure_of(vault, note)
            found.append(Concept(note, structure, registry.status(note.id or "", structure)))
    return sorted(found, key=lambda concept: name_key(concept.structure.title))


def lookup(known: list[Concept], text: str) -> Concept:
    """ID나 이름으로 개념 하나를 찾는다."""
    same = [c for c in known if c.id == text] or [
        c for c in known if name_key(text) in map(name_key, (c.structure.title, *c.structure.aliases))
    ]
    if len(same) != 1:
        found = ", ".join(f"{c.structure.title} ({c.id})" for c in same)
        raise ConceptError(f"이름이 여러 개념과 맞습니다. ID로 적어 주세요: {found}" if same else f"개념을 찾지 못했습니다: {text}")
    return same[0]


def objections(vault: Vault, known: list[Concept], note_id: str, wanted: Structure) -> list[str]:
    """이 구조로 등록할 수 없는 이유."""
    others = [concept for concept in known if concept.id != note_id]
    titles = {name_key(c.structure.title): c for c in others}
    names = {**{name_key(alias): c for c in others for alias in c.structure.aliases}, **titles}
    found = []
    if not wanted.title.strip():
        found.append("이름이 비어 있습니다")
    elif name_key(wanted.title) in names:
        same = names[name_key(wanted.title)]
        found.append(f"이미 있는 개념입니다: {same.structure.title} ({same.id}, {same.status})")
    for alias in wanted.aliases:
        if name_key(alias) in titles:
            found.append(f"별칭 '{alias}'은(는) 다른 개념의 제목입니다: {titles[name_key(alias)].id}")
    for domain in wanted.domains if vault.domains is not None else ():
        if domain not in vault.domains:
            found.append(f"목록에 없는 대분류입니다: {domain}. {DOMAINS}에 있는 값: {', '.join(vault.domains)}")
    if len(wanted.parents) > 1:
        found.append("상위 개념은 하나만 둡니다")
    for parent in wanted.parents:
        above = next((c for c in others if c.id == parent), None)
        if above is None:
            found.append("상위 개념을 찾지 못했거나 자기 자신입니다")
        elif reaches({**vault.parents(), note_id: set(wanted.parents)}, parent, note_id):
            found.append(f"상위 개념이 서로를 가리켜 돌아옵니다: {above.structure.title}")
        elif above.status != REGISTERED:
            found.append(f"상위 개념을 먼저 등록해 주세요: {above.structure.title} ({above.id}, {above.status})")
    return found


def new_note(note_id: str, wanted: Structure, parent: Concept | None) -> bytes:
    """`내 기록`은 비워 둔다. 설명을 적을 양식은 저장할 때 Vault.with_form이 넣는다."""
    source, mine, references, suggestion = (f"## {name}" for name in SECTIONS)
    above = ["", f"- PART_OF [[{parent.note.path.stem}|{parent.structure.title}]]"] if parent else []
    lines = [
        "---",
        "schema_version: 1",
        f'id: "{note_id}"',
        "type: knowledge",
        "kind: concept",
        f"domains: {json.dumps(list(wanted.domains), ensure_ascii=False)}",
        "context_ids: []",
        f"aliases: {json.dumps(list(wanted.aliases), ensure_ascii=False)}",
        'ai: "external"',  # AI가 이 개념을 고를 수 있어야 한다. 숨기려면 노트에서 off로 바꾼다
        "publication_candidate: false",
        "---",
        f"# {wanted.title}", "",
        source, "", mine, "", references, *above, "", suggestion, "",
    ]  # fmt: skip
    data = "\n".join(lines).encode("utf-8")
    doc = read(data)
    if validate(doc) or doc.title != wanted.title or any(mark in wanted.title for mark in "[]|"):
        raise ConceptError("이름에 [ ] | 기호나 양식 변수를 쓸 수 없습니다")
    return data


def add(
    store: Store, registry: Registry, name: str, aliases: list[str], domains: list[str], parent: str | None, apply: bool
) -> tuple[str, Structure]:
    """새 개념을 만들고 등록한다. apply가 아니면 규칙만 검사한다."""
    vault = Vault(store.vault)
    known = concepts(vault, registry)
    above = lookup(known, parent) if parent else None
    wanted = Structure(
        " ".join(name.split()),
        tuple(dict.fromkeys(aliases)),
        tuple(dict.fromkeys(domains)) or (above.structure.domains if above else ()),
        (above.id,) if above else (),
    )
    note_id = str(uuid.uuid4())
    reasons = objections(vault, known, note_id, wanted)
    if reasons:
        raise ConceptError("\n".join(reasons))
    data = vault.with_form(new_note(note_id, wanted, above))
    if apply:
        store.create(f"{FOLDER}/n-{note_id}.md", data)
        registry.register(note_id, wanted)
    return note_id, wanted


def register(store: Store, registry: Registry, names: list[str], apply: bool) -> list[tuple[Concept, list[str]]]:
    """직접 만들거나 구조를 고친 개념을 검사해 등록한다. names가 비면 등록하지 않은 개념을 모두 본다."""
    vault = Vault(store.vault)
    known = concepts(vault, registry)
    waiting = [lookup(known, name) for name in names] or [c for c in known if c.status != REGISTERED]
    done: list[tuple[Concept, list[str]]] = []
    while True:  # 상위 개념을 함께 등록할 때 적은 순서에 매이지 않게 한다
        ready = [c for c in waiting if not objections(vault, known, c.id, c.structure)]
        if not ready:
            return done + [(c, objections(vault, known, c.id, c.structure)) for c in waiting]
        for concept in ready:
            if apply:
                registry.register(concept.id, concept.structure)
            known[known.index(concept)] = replace(concept, status=REGISTERED)
            waiting.remove(concept)
            done.append((concept, []))


def describe(known: list[Concept]) -> list[dict]:
    """프로그램과 AI가 읽는 개념 목록. 목록에 없는 상위 개념은 숨긴 노트일 수 있어 적지 않는다."""
    listed = {concept.id for concept in known}
    return [
        {
            "id": concept.id,
            "title": concept.structure.title,
            "aliases": list(concept.structure.aliases),
            "domains": list(concept.structure.domains),
            "parent": next((parent for parent in concept.structure.parents if parent in listed), None),
            "status": concept.status,
            "path": concept.note.relative,
        }
        for concept in known
    ]
