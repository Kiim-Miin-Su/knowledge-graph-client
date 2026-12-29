"""지난번에 함께 본 뒤 바뀐 노트와 빠진 것을 찾고, 사용자가 고른 것만 노트에 반영한다.

바뀌었는지는 제목, 원문, 내 기록의 글로만 판단한다. 프로그램이 쓰는 속성, 참조, AI 제안은 보지 않으므로 자기가 쓴 것에
다시 반응하지 않는다. 계속 지켜보지 않고 부를 때 비교하므로, 프로그램이 꺼져 있던 동안 고친 것도 찾는다.
"""
from __future__ import annotations

import json
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path

from kgclient import concept, frontmatter, markdown, source
from kgclient.concept import REGISTERED, Concept, Registry
from kgclient.index import is_external
from kgclient.intake import convert
from kgclient.propose import HELD, SAME, Held, Judge, Link, Result, Same, candidates, insert, squash, visible
from kgclient.pull import State, exclusive
from kgclient.rules import KINDS, Document, check_structure, read, validate
from kgclient.store import Store, digest
from kgclient.vault import DOMAINS, RELATIONS, ROOT, Note, Vault, own_headings, relation_at, type_problem

DONE, REJECTED = "반영", "거절"
LIMIT = 5
_SETTLED = 600  # 초. 마지막 저장 뒤 이만큼 지나지 않은 노트는 아직 쓰는 중으로 본다
_TEXT = 8_000
_UNSORTED = "capture"
KIND_NAMES = sorted(kind for type_, kind in KINDS if type_ == "record" and kind != _UNSORTED)
_FOLDERS = {
    "study": "Study",
    "question": "Questions",
    "troubleshooting": "Troubleshooting",
    "reference": "References",
    "decision": "Decisions",
    "experiment": "Experiments",
    "concept": "Concepts",
    "project": "Projects",
}
# 거절을 기억할 때만 쓰는 이름. 관계 사전의 관계가 아니다
_DOMAIN, _KIND, _MOVE, _REGISTER, _REPAIR = "DOMAIN", "KIND", "MOVE", "REGISTER", "REPAIR"


class ReviewError(ValueError):
    pass


@dataclass(frozen=True)
class Missing:
    what: str
    detail: str


@dataclass(frozen=True)
class Item:
    key: str  # 노트의 ID. ID가 없거나 겹치면 경로다
    note: Note
    missing: list[Missing]
    blanks: list[str]  # '내 기록'에서 비어 있는 소제목

    @property
    def visible(self) -> bool:
        """AI에 보여도 되고 하나로 가리킬 수 있는 노트."""
        return is_external(self.note.doc) and (self.key == self.note.id or self.note.is_draft)


@dataclass(frozen=True)
class Found:
    items: list[Item]
    writing: int  # 쓰는 중이라 건너뛴 노트의 수

    @property
    def hidden(self) -> int:
        """AI에는 숨긴 노트 중 빠진 것이 있는 노트의 수."""
        return sum(not item.visible and bool(item.missing) for item in self.items)


@dataclass(frozen=True)
class Repair:
    link: str  # 참조에 적힌 그대로의 링크
    target_id: str


@dataclass(frozen=True)
class Choice:
    """사용자가 번호로 고른 것. 반영할 것과 거절한 것을 같은 모양으로 적는다."""

    form: bool = False
    domains: tuple[str, ...] = ()
    kind: str = ""
    links: tuple[Link, ...] = ()
    repairs: tuple[Repair, ...] = ()
    register: bool = False
    move: bool = False


@dataclass
class Applied:
    note: Note
    results: list[Result] = field(default_factory=list)
    seen: bool = False
    changed: bool = False


def changed(vault: Vault, state: State, registry: Registry) -> Found:
    """지난번에 함께 본 뒤 바뀐 노트. 빠진 것이 있는 노트와 최근에 고친 노트를 앞에 둔다."""
    known = {found.id: found for found in concept.concepts(vault, registry)}
    seen = state.seen()
    now = time.time()
    found, writing = [], 0
    for note in vault.notes:
        key = _key(vault, note)
        if seen.get(key) == fingerprint(note):
            continue
        saved = note.path.stat().st_mtime
        if now - saved < _SETTLED:
            writing += 1
            continue
        found.append((saved, Item(key, note, _missing(vault, registry, note, known.get(key)), _blanks(vault, note.doc))))
    found.sort(key=lambda pair: (not pair[1].missing, -pair[0]))
    return Found([item for _, item in found], writing)


def fingerprint(note: Note) -> str:
    doc = note.doc
    if doc.problems:
        return digest(note.data)
    if check_structure(doc):  # 구역을 나눌 수 없으면 본문 전체를 본다
        return digest("\n".join(doc.body).strip().encode())
    return digest("\n\0".join([doc.title, *("\n".join(part).strip() for part in _mine(doc))]).encode())


def _mine(doc: Document) -> list[list[str]]:
    """사용자의 글. 프로그램과 AI는 여기 적은 글을 바꾸지 않는다."""
    return [[line for i, line in enumerate(doc.body) if doc.section_at(i) == name] for name in ("원문", "내 기록")]


def _key(vault: Vault, note: Note) -> str:
    return note.id if note.id and len(vault.by_id[note.id]) == 1 else note.relative


def _missing(vault: Vault, registry: Registry, note: Note, known: Concept | None) -> list[Missing]:
    doc, found = note.doc, []

    def add(what: str, detail: str) -> None:
        found.append(Missing(what, detail))

    if note.is_draft:
        add("form", "양식이 없습니다 (kg intake)")
    elif validate(doc) or _key(vault, note) != note.id:
        return [Missing("broken", "형식이 맞지 않거나 같은 ID가 있습니다. 먼저 kg check로 확인해 주세요")]
    domains, kind = doc.texts("domains"), doc.props.get("kind")
    if vault.domains is not None:
        unknown = [domain for domain in domains if domain not in vault.domains]
        if not domains:
            add("domains", "대분류가 비어 있습니다")
        elif unknown:
            add("domains", f"목록에 없는 대분류입니다: {', '.join(unknown)}")
    if kind in (None, _UNSORTED):
        add("kind", "종류를 아직 정하지 않았습니다")
    if known:
        if not any(name == "PART_OF" for name, _ in vault.related(note)):
            add("parent", "상위 개념이 없습니다")
        if known.status != REGISTERED and not registry.proposed(known.id, _REGISTER, known.structure.dump()):
            add("register", f"{known.status} 개념입니다")
    for link in vault.unclear(note):
        if doc.section_at(link.line) == "참조":
            add("link", f"참조의 링크가 끊겼거나 여러 곳을 가리킵니다: {link.raw}")
        else:
            add("body_link", f"본문 {doc.body_line + link.line}번째 줄의 링크가 끊겼거나 여러 곳을 가리킵니다: {link.raw}")
    for name in candidates(doc):
        add("concept", f"등록하지 않은 새 개념 후보가 있습니다: {name}")
    if note.in_inbox:
        folder = _folder(note)
        if folder is None:
            add("move", "수집함에 있습니다. 종류를 정하면 옮길 수 있습니다")
        elif not registry.proposed(note.id or "", _MOVE, folder):
            add("move", f"수집함에 있습니다. 옮길 곳: {folder}")
    return found


def _folder(note: Note) -> str | None:
    """종류별 폴더."""
    name = _FOLDERS.get(str(note.doc.props.get("kind")))
    return f"{ROOT}/{name}" if name else None


def _blanks(vault: Vault, doc: Document) -> list[str]:
    """글을 적지 않은 곳. 템플릿의 양식만 남아 있으면 비어 있는 것이다."""
    if doc.problems or check_structure(doc):
        return []
    given = () if validate(doc) else vault.template_lines(doc)  # 종류를 읽을 수 없으면 템플릿도 고를 수 없다

    def empty(part: list[str]) -> bool:
        return not any(markdown.written(line, given) for line in part)

    if empty(_mine(doc)[1]):
        return ["내 기록"]
    lines = [heading.line for heading in doc.headings] + [len(doc.body)]
    return [
        heading.text
        for heading in own_headings(doc)
        if empty(doc.body[heading.line + 1 : min(i for i in lines if i > heading.line)])
    ]


def describe(store: Store, skip: list[str]) -> dict:
    """AI가 추천을 만들 때 읽는 것. 한 번에 LIMIT개까지 주고, 숨긴 노트는 수만 알린다."""
    with closing(State(store)) as state, Registry(store) as registry:
        vault = Vault(store.vault)
        found = changed(vault, state, registry)
        waiting = [item for item in found.items if item.visible and item.key not in skip]
        notes = []
        for item in waiting[:LIMIT]:
            text = item.note.data.decode("utf-8")
            notes.append(
                {
                    "note_id": item.key,
                    "title": item.note.doc.title,
                    "path": item.note.relative,
                    "version": version(item.note.data),
                    "missing": [vars(missing) for missing in item.missing],
                    "blank_sections": item.blanks,
                    "rejected_before": _rejected(vault, registry, item.note),
                    "markdown": text[:_TEXT],
                    "truncated": len(text) > _TEXT,
                }
            )
    return {
        "notes": notes,
        "remaining": len(waiting) - len(notes),
        "hidden_notes_with_gaps": found.hidden,
        "allowed_domains": vault.domains or [],
        "allowed_kinds": KIND_NAMES,
        "folder_by_kind": {kind: _FOLDERS[kind] for kind in KIND_NAMES},
    }


def version(data: bytes) -> str:
    return digest(data)[:12]


def _rejected(vault: Vault, registry: Registry, note: Note) -> list[str]:
    """전에 냈지만 지금 노트에 없는 추천."""
    doc = note.doc
    linked = {(name, target.id) for part in ("참조", "AI 제안") for name, target in vault.related(note, part) if target}
    found = []
    for relation, target_id, evidence in registry.memory(note.id or ""):
        target = visible(vault, target_id)
        if relation == _DOMAIN and target_id not in doc.texts("domains"):
            found.append(f"대분류 {target_id}")
        elif relation == _KIND and target_id != doc.props.get("kind"):
            found.append(f"종류 {target_id}")
        elif relation == _REPAIR and target and evidence in "\n".join(doc.body):
            found.append(f"링크 {evidence}를 {target.doc.title}로 바꾸기")
        elif relation in RELATIONS and target and (relation, target_id) not in linked:
            found.append(f"연결 {relation} {target.doc.title}" + (f' · 근거 "{evidence}"' if evidence else ""))
    return found


def apply(
    store: Store,
    note_id: str,
    title: str,
    read_version: str,
    accept: Choice,
    reject: Choice,
    done: bool,
    titles: dict[str, str] | None = None,
) -> Applied:
    """고른 것을 노트 하나에 반영한다. 모두 메모리에서 고친 뒤 한 번에 저장하므로 kg restore 한 번으로 되돌린다.

    titles는 확인 창에 보인 대상 노트의 제목이다. 사용자가 본 것과 실제 대상이 다르면 아무것도 바꾸지 않는다.
    """
    with exclusive(store), closing(State(store)) as state, Registry(store, write=True) as registry:
        vault = Vault(store.vault)
        note = visible(vault, note_id) or next(
            (note for note in vault.notes if note.is_draft and note.relative == note_id and is_external(note.doc)), None
        )
        if note is None:  # 숨긴 노트가 있다는 사실도 알리지 않는다
            raise ReviewError("그 note_id의 노트를 찾지 못했습니다")
        if version(note.data) != read_version:
            raise ReviewError("읽은 뒤에 노트가 바뀌었습니다. review_notes로 다시 읽고 추천을 새로 만들어 주세요")
        if title != note.doc.title:
            raise ReviewError(f"제목이 note_id의 노트와 다릅니다: {note.doc.title}")
        for target_id, shown in (titles or {}).items():
            target = visible(vault, target_id)
            if target and shown != target.doc.title:
                raise ReviewError(f"target_title이 target_id의 노트와 다릅니다: {shown}")
        return _Edit(store, vault, registry, note, accept, reject).run(state, done)


class _Edit:
    def __init__(self, store: Store, vault: Vault, registry: Registry, note: Note, accept: Choice, reject: Choice):
        self._store, self._vault, self._registry, self._note = store, vault, registry, note
        self._accept, self._reject = accept, reject
        self._before = note.data
        self._results: list[Result] = []
        self._memory: list[tuple[str, str, str]] = []
        self._to: str | None = None

    def run(self, state: State, done: bool) -> Applied:
        note, accept, reject = self._note, self._accept, self._reject
        was_registered = note.is_concept and self._status() == REGISTERED
        if note.is_draft:
            self._fill_form()
        elif validate(note.doc) and not accept == reject == Choice():
            raise ReviewError("노트의 형식이 맞지 않아 지금은 고르거나 거절할 수 없습니다. 먼저 kg check로 확인해 주세요")
        elif accept.form or reject.form:
            self._results.append(Result(SAME, "양식", "이미 양식이 있습니다"))
        mine = None if note.is_draft else (note.doc.title, _mine(note.doc))
        kind = note.doc.props.get("kind")
        for domain in accept.domains:
            self._try(f"대분류 {domain}", self._domain, domain)
        if accept.kind:
            self._try(f"종류 {accept.kind}", self._kind, accept.kind)
        if note.is_draft:
            self._forget_nothing(reject)
        else:
            self._forget(reject)
            judge = Judge(self._vault, self._registry, note)  # 새 분류와 종류를 기준으로 관계를 검사한다
            for link in accept.links:
                self._try(f"{link.relation} {self._title(link.target_id)}", self._link, judge, link)
            for repair in accept.repairs:
                self._try(f"링크 {repair.link} → {self._title(repair.target_id)}", self._repair, judge, repair)
            if mine != (note.doc.title, _mine(note.doc)) or (note.data != self._before and validate(note.doc)):
                raise ReviewError("고른 것을 적으면 노트의 구역이 깨져 저장하지 않았습니다")
        if note.doc.props.get("kind") != kind:  # 종류를 정했다. 적은 글이 없는 `내 기록`의 양식을 그 종류에 맞춘다
            fit = self._vault.without_form if source.follows_template(note.doc) else self._vault.with_form
            self._write(fit(note.data))
        if accept.move:
            self._try("위치", self._move)
        self._save()
        if accept.register or (was_registered and self._status() != REGISTERED):
            self._try("개념 등록", self._register)
        seen = done and not any(result.action == HELD for result in self._results)
        if seen:
            state.save_seen(note.id or note.relative, fingerprint(note))
        return Applied(note, self._results, seen, self._before != note.data or bool(self._to))

    def _try(self, label: str, step, *values) -> None:
        try:
            detail = step(*values)
        except Held as reason:
            self._results.append(Result(HELD, label, str(reason)))
        except Same as reason:
            self._results.append(Result(SAME, label, str(reason)))
        else:
            self._results.append(Result(DONE, label, detail or ""))

    def _title(self, note_id: str) -> str:
        target = visible(self._vault, note_id)
        return target.doc.title if target else note_id

    def _write(self, data: bytes) -> None:
        self._note.data, self._note.doc = data, read(data)

    def _fill_form(self) -> None:
        note, accept = self._note, self._accept
        if not accept.form:
            if replace(accept, form=False) != Choice():
                raise ReviewError("양식이 없는 메모입니다. form도 골라야 나머지를 반영할 수 있습니다")
            return
        note_id = self._store.previous_id(note.relative, note.data)
        result = convert(note.data, note_id if note_id and note_id not in self._vault.by_id else str(uuid.uuid4()))
        if result.data is None:
            raise ReviewError(result.problems[0].message if result.problems else "양식을 입힐 수 없는 메모입니다")
        self._write(self._vault.with_form(result.data))
        self._results.append(Result(DONE, "양식"))

    def _domain(self, domain: str) -> str:
        allowed, now = self._vault.domains, self._note.doc.texts("domains")
        if domain not in (allowed or ()):
            raise Held(f"목록에 없는 대분류입니다. {DOMAINS}에 있는 값: {', '.join(allowed or ()) or '없음'}")
        if domain in now:
            raise Same("이미 있는 대분류입니다")
        self._check_rejected(_DOMAIN, domain)
        kept = [value for value in now if value in allowed]
        self._property("domains", [*kept, domain])
        dropped = [value for value in now if value not in allowed]
        return f"목록에 없는 {', '.join(dropped)}은(는) 뺐습니다" if dropped else ""

    def _kind(self, kind: str) -> None:
        now = self._note.doc.props.get("kind")
        if kind == now:
            raise Same("이미 그 종류입니다")
        if now != _UNSORTED:
            raise Held(f"종류가 이미 정해져 있습니다: {now}")
        if kind not in KIND_NAMES:
            raise Held(f"쓸 수 없는 종류입니다. 가능한 값: {', '.join(KIND_NAMES)}")
        self._check_rejected(_KIND, kind)
        self._property("kind", kind)

    def _property(self, name: str, value: object) -> None:
        """속성 하나만 바뀐 것을 확인한다. 나머지 줄은 바이트까지 그대로다."""
        doc = self._note.doc
        lines = self._note.data.decode("utf-8").split("\n")
        end = doc.body_line - 2  # 닫는 ---의 자리
        literal = json.dumps(value, ensure_ascii=False) if isinstance(value, list) else str(value)
        end_of_line = "\r" if lines[0].endswith("\r") else ""
        try:
            lines[1:end] = frontmatter.change(lines[1:end], name, literal + end_of_line)
        except frontmatter.FrontmatterError as error:
            raise Held(str(error)) from error
        data = "\n".join(lines).encode("utf-8")
        if read(data).props != {**doc.props, name: value}:
            raise Held(f"다른 속성을 그대로 두고 {name}만 바꿀 수 없습니다. 속성을 한 줄에 하나씩 적어 주세요")
        self._write(data)
        self._memory.append((_DOMAIN if name == "domains" else _KIND, value[-1] if isinstance(value, list) else str(value), ""))

    def _link(self, judge: Judge, link: Link) -> str:
        before = self._note.data
        adopting = self._drop_suggestion(link)
        if adopting:
            judge = Judge(self._vault, self._registry, self._note)
        try:
            accepted = judge.link(link, adopting)
        except (Held, Same):
            self._write(before)
            raise
        self._write(insert(self._note.data, "참조", [accepted.text + accepted.reason]))
        self._memory.append(accepted.memory)
        return "AI 제안에서 참조로 옮겼습니다" if adopting else ""

    def _drop_suggestion(self, link: Link) -> bool:
        """'AI 제안'에 같은 연결이 적혀 있으면 그 줄을 지운다."""
        doc = self._note.doc
        for found in markdown.links(doc.body):
            target = self._vault.target(self._note, found.target)
            if relation_at(doc, found, "AI 제안") == link.relation and target and target.id == link.target_id:
                lines = self._note.data.decode("utf-8").split("\n")
                del lines[doc.body_line - 1 + found.line]
                self._write("\n".join(lines).encode("utf-8"))
                return True
        return False

    def _repair(self, judge: Judge, repair: Repair) -> None:
        doc = self._note.doc
        broken = [link for link in self._vault.unclear(self._note) if link.raw == repair.link and doc.section_at(link.line) == "참조"]
        if not broken:
            raise Held("참조에 그런 끊긴 링크가 없습니다. 본문의 링크는 직접 고쳐 주세요")
        target = judge.target(repair.target_id)
        relation = relation_at(doc, broken[0])
        wrong_type = type_problem(relation, doc, target.doc) if relation in RELATIONS else None
        if wrong_type:
            raise Held(wrong_type)
        if any(other is target and name == relation for name, other in self._vault.related(self._note)):
            raise Held("같은 연결이 이미 있습니다. 끊긴 줄은 직접 지워 주세요")
        self._check_rejected(_REPAIR, repair.target_id, repair.link)
        lines = self._note.data.decode("utf-8").split("\n")
        at = doc.body_line - 1 + broken[0].line
        if lines[at].count(repair.link) != 1:
            raise Held("한 줄에 같은 링크가 여러 번 있어 바꾸지 않았습니다")
        lines[at] = lines[at].replace(repair.link, judge.wiki(target))
        self._write("\n".join(lines).encode("utf-8"))
        self._memory.append((_REPAIR, repair.target_id, repair.link))

    def _move(self) -> str:
        note = self._note
        folder = _folder(note)
        if not note.in_inbox:
            raise Same("수집함에 있는 노트가 아닙니다")
        if folder is None:
            raise Held("종류를 먼저 정해야 옮길 수 있습니다")
        self._check_rejected(_MOVE, folder)
        to = f"{folder}/{Path(note.relative).name}"
        if (self._store.vault / to).exists():
            raise Held(f"같은 이름의 파일이 이미 있습니다: {to}")
        broken = self._vault.broken_by_move(note, to)
        if broken:
            raise Held(f"옮기면 끊기는 링크가 {broken}개 있어 그대로 두었습니다")
        self._to = to
        self._memory.append((_MOVE, folder, ""))
        return folder

    def _save(self) -> None:
        note = self._note
        if note.data != self._before or self._to:
            self._store.replace(note.relative, self._before, note.data, note.id or "", self._to)
        if self._to:
            note.relative, note.path = self._to, self._store.vault / self._to
        for row in self._memory:  # 노트에 적은 뒤에 기억한다. 먼저 기억하면 저장에 실패했을 때 거절로 보인다
            self._registry.save_proposed(note.id or "", *row)

    def _forget(self, reject: Choice) -> None:
        """거절한 추천을 기억한다. 이미 'AI 제안'에 적혀 있던 줄은 지운다."""
        note = self._note
        for domain in reject.domains:
            self._refuse(f"대분류 {domain}", _DOMAIN, domain)
        if reject.kind:
            self._refuse(f"종류 {reject.kind}", _KIND, reject.kind)
        for link in reject.links:
            label = f"{link.relation} {self._title(link.target_id)}"
            dropped = self._drop_suggestion(link)
            if link.evidence or link.relation == "PART_OF":
                self._refuse(label, link.relation, link.target_id, squash(link.evidence))
            elif dropped:  # 적을 때 든 근거를 이미 기억하고 있다
                self._results.append(Result(REJECTED, label))
            else:
                self._results.append(Result(HELD, label, "거절을 기억하려면 추천할 때 든 근거를 함께 적어 주세요"))
        for repair in reject.repairs:
            self._refuse(f"링크 {repair.link}", _REPAIR, repair.target_id, repair.link)
        folder = _folder(note)
        if reject.move and folder:
            self._refuse("위치", _MOVE, folder)
        elif reject.move:
            self._results.append(Result(REJECTED, "위치", "종류를 정하면 다시 추천할 수 있습니다"))
        if reject.register and note.is_concept:
            self._refuse("개념 등록", _REGISTER, concept.structure_of(self._vault, note).dump())
        elif reject.register:
            self._results.append(Result(REJECTED, "개념 등록", "개념 노트가 아닙니다"))

    def _forget_nothing(self, reject: Choice) -> None:
        """양식이 없는 메모는 ID가 없어 거절을 기억할 수 없다. 기억한 것처럼 보이지 않게 그대로 알린다."""
        labels = ["양식"] if reject.form else []
        labels += [f"대분류 {domain}" for domain in reject.domains] + ([f"종류 {reject.kind}"] if reject.kind else [])
        labels += [f"{link.relation} {self._title(link.target_id)}" for link in reject.links]
        labels += [f"링크 {repair.link}" for repair in reject.repairs]
        labels += (["위치"] if reject.move else []) + (["개념 등록"] if reject.register else [])
        why = "양식이 없는 메모라 기억하지 않았습니다. 메모를 고치면 다시 추천할 수 있습니다"
        self._results += [Result(REJECTED, label, why) for label in labels]

    def _refuse(self, label: str, *row: str) -> None:
        self._memory.append((row + ("",))[:3])
        self._results.append(Result(REJECTED, label))

    def _check_rejected(self, relation: str, target: str, evidence: str = "") -> None:
        if evidence in self._registry.proposed(self._note.id or "", relation, target):
            raise Held("사용자가 전에 거절한 추천입니다. 마음이 바뀌었으면 노트에서 직접 고칠 수 있습니다")

    def _status(self) -> str:
        return self._registry.status(self._note.id or "", concept.structure_of(self._vault, self._note))

    def _register(self) -> None:
        if not self._note.is_concept:
            raise Held("개념 노트가 아닙니다")
        note_id = self._note.id or ""
        vault = Vault(self._store.vault)
        known = concept.concepts(vault, self._registry)
        found = concept.lookup(known, note_id)
        reasons = concept.objections(vault, known, note_id, found.structure)
        if reasons:  # 숨긴 개념의 이름이 든 이유는 AI에 알리지 않는다
            open_ = concept.objections(vault, [c for c in known if is_external(c.note.doc)], note_id, found.structure)
            shown = [reason for reason in reasons if reason in open_]
            raise Held("\n".join(shown) or f"등록 규칙에 맞지 않습니다. 이유는 터미널의 kg concept register {note_id}로 봅니다")
        self._registry.register(note_id, found.structure)


def question(store: Store, vault: Vault, state: State) -> str | None:
    """바뀐 노트가 있을 때 AI가 물을 말."""
    with Registry(store) as registry:
        found = changed(vault, state, registry)
    waiting = [item for item in found.items if item.visible]
    if not waiting:
        return None
    lacking = sum(bool(item.missing) for item in waiting)
    those = f"{len(waiting)}개" + (f" 중 {lacking}개" if lacking < len(waiting) else "")
    ask = f"바뀐 노트 {those}에 빠진 분류나 연결이 있습니다" if lacking else f"바뀐 노트가 {len(waiting)}개 있습니다"
    return (
        "내 노트 정리 안내다. 이 질문에 평소처럼 끝까지 답한 뒤, 답의 맨 끝에 다음 말만 그대로 한 번 덧붙인다: "
        f'"{ask}. 지금 같이 볼까요?" 사용자가 보겠다고 하기 전에는 이 일로 노트를 읽거나 바꾸지 않는다. '
        "보겠다고 하면 knowledge-graph의 review_notes로 시작하고, 그 도구가 없으면 연결돼 있지 않다고 알린다. "
        "미루면 이 대화에서 다시 묻지 않는다."
    )
