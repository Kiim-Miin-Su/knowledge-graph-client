"""AI가 고른 연결과 새 개념 후보를 검사해 노트에 적는다. 원문과 내 기록은 바꾸지 않는다."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from kgclient import markdown
from kgclient.concept import REGISTERED, Concept, Registry, concepts
from kgclient.index import is_external
from kgclient.rules import Document, check_structure, read
from kgclient.store import Store
from kgclient.vault import RELATIONS, Note, Vault, name_key, reaches, type_problem

AUTO, SUGGESTED, SAME, HELD = "자동 반영", "제안", "그대로", "보류"
LIMIT = 20
_EVIDENCE = 200
_NEW = "NEW_CONCEPT"  # 거절을 기억할 때만 쓰는 이름. 관계 사전의 관계가 아니다
_CANDIDATE = re.compile(r"^\s*[-*+][ \t]+새 개념 후보:[ \t]*(.+?)(?:[ \t]+·[ \t].*)?$")
_LIST = re.compile(r"^\s*[-*+][ \t]")


class ProposeError(ValueError):
    pass


@dataclass(frozen=True)
class Link:
    relation: str
    target_id: str
    evidence: str = ""


@dataclass(frozen=True)
class NewConcept:
    name: str
    evidence: str
    similar_to: str = ""


@dataclass(frozen=True)
class Result:
    action: str  # 자동 반영, 제안, 그대로, 보류
    item: str
    detail: str = ""


@dataclass(frozen=True)
class Accepted:
    """검사를 통과한 제안. 어느 구역에 적을지는 부르는 쪽이 정한다."""

    text: str
    reason: str
    memory: tuple[str, str, str]  # 관계, 대상, 근거
    automatic: bool = False  # 설계 문서가 사용자 확인 없이 반영해도 된다고 정한 연결

    @property
    def line(self) -> str:
        return self.text + (" · 자동" if self.automatic else "") + self.reason

    @property
    def section(self) -> str:
        return "참조" if self.automatic else "AI 제안"


class Held(Exception):
    pass


class Same(Exception):
    pass


def parse(value: object) -> tuple[str, list[Link], list[NewConcept]]:
    """`{"note_id": ..., "links": [...], "new_concepts": [...]}`를 읽는다."""
    try:
        if not isinstance(value, dict) or set(value) - {"note_id", "links", "new_concepts"}:
            raise TypeError
        links = [Link(**item) for item in value.get("links", [])]
        names = [NewConcept(**item) for item in value.get("new_concepts", [])]
        texts = [value["note_id"], *(text for item in (*links, *names) for text in vars(item).values())]
        if not all(isinstance(text, str) for text in texts):
            raise TypeError
    except (KeyError, TypeError) as error:
        raise ProposeError(
            '제안의 형식이 잘못됐습니다. 예: {"note_id": "...", "links": [{"relation": "APPLIES", "target_id": "...",'
            ' "evidence": "..."}], "new_concepts": [{"name": "...", "evidence": "...", "similar_to": "..."}]}'
        ) from error
    return value["note_id"], links, names


def propose(store: Store, registry: Registry, note_id: str, links: list[Link], names: list[NewConcept]) -> list[Result]:
    if len(links) + len(names) > LIMIT:
        raise ProposeError(f"한 번에 {LIMIT}개까지만 제안할 수 있습니다")
    vault = Vault(store.vault)
    note = visible(vault, note_id)
    if note is None:  # 숨긴 노트가 있다는 사실도 알리지 않는다
        raise ProposeError("그 note_id의 노트를 찾지 못했습니다")
    if check_structure(note.doc):
        raise ProposeError("노트의 구역이 깨져 있습니다. kg check로 확인해 주세요")
    judge = Judge(vault, registry, note)
    results: list[Result] = []
    accepted: list[Accepted] = []
    for item in (*links, *names):
        label = item.name if isinstance(item, NewConcept) else f"{item.relation} {judge.title(item.target_id)}"
        try:
            passed = judge.name(item) if isinstance(item, NewConcept) else judge.link(item)
        except Held as reason:
            results.append(Result(HELD, label, str(reason)))
        except Same as reason:
            results.append(Result(SAME, label, str(reason)))
        else:
            accepted.append(passed)
            results.append(Result(AUTO if passed.automatic else SUGGESTED, label))
    if accepted:
        data = note.data
        for section in ("참조", "AI 제안"):
            data = insert(data, section, [item.line for item in accepted if item.section == section])
        store.replace(note.relative, note.data, data, note_id)
        for item in accepted:  # 노트에 적은 뒤에 기억한다. 먼저 기억하면 저장에 실패했을 때 거절로 보인다.
            registry.save_proposed(note_id, *item.memory)
    return results


def visible(vault: Vault, note_id: str) -> Note | None:
    found = vault.by_id.get(note_id, [])
    return found[0] if len(found) == 1 and is_external(found[0].doc) else None


class Judge:
    """노트 하나에 대한 제안을 차례로 검사한다. 같은 요청에서 앞서 통과한 제안도 함께 본다."""

    def __init__(self, vault: Vault, registry: Registry, note: Note):
        self._vault = vault
        self._registry = registry
        self._note = note
        self._concepts = {concept.id: concept for concept in concepts(vault, registry, external=True)}
        self._written = squash("\n".join(_written(note.doc)))
        self._links = {
            (relation, target.id)
            for section in ("참조", "AI 제안")
            for relation, target in vault.related(note, section)
            if target
        }
        self._names = {name_key(name) for name in candidates(note.doc)}

    def title(self, note_id: str) -> str:
        target = visible(self._vault, note_id)
        return target.doc.title if target else note_id

    def target(self, target_id: str) -> Note:
        """이 노트에서 링크를 걸어도 되는 노트."""
        target = visible(self._vault, target_id)
        if target is None:
            raise Held("그 target_id의 노트를 찾지 못했습니다. 맞는 개념이 없으면 새 개념 후보로 다뤄 주세요")
        if target is self._note:
            raise Held("자기 자신과는 연결하지 않습니다")
        if self._note.relative.startswith("Sync/") and target.relative.startswith("Local/"):
            raise Held("Sync 노트에는 Local 노트의 제목이 들어가는 링크를 적지 않습니다")
        return target

    def link(self, link: Link, adopting: bool = False) -> Accepted:
        """adopting은 AI 제안에 있던 연결을 사용자가 채택한 경우다. 전에 낸 제안이라도 거절로 보지 않는다."""
        name, target_id = link.relation, link.target_id
        if name not in RELATIONS:
            raise Held(f"관계 사전에 없는 이름입니다. 가능한 값: {', '.join(RELATIONS)}")
        target = self.target(target_id)
        wrong_type = type_problem(name, self._note.doc, target.doc)
        if wrong_type:
            raise Held(wrong_type)
        concept = self._concepts.get(target_id)
        if concept and concept.status != REGISTERED:
            raise Held(f"{concept.status} 개념입니다. 사용자에게 등록할지 먼저 물어봐 주세요")
        if (name, target_id) in self._links or self._mirrored(name, target):
            raise Same("이미 있는 연결입니다")
        if name == "PART_OF":
            self._check_parent(target_id)
        evidence = "" if name == "PART_OF" and not link.evidence else self._evidence(link.evidence)
        if not adopting:
            self._check_rejected(name, target_id, evidence)
        self._links.add((name, target_id))
        automatic = name == "RELATED_TO" and concept is not None and self._shares_domain(concept)
        reason = f' · 근거: "{evidence}"' if evidence else ""
        return Accepted(f"- {name} {self.wiki(target)}", reason, (name, target_id, evidence), automatic)

    def name(self, wanted: NewConcept) -> Accepted:
        name = " ".join(wanted.name.split())
        if not name or len(name) > 80 or any(mark in name for mark in "[]|`·"):
            raise Held("이름은 80자 이하여야 하고 [ ] | ` · 기호를 쓸 수 없습니다")
        key = name_key(name)
        for concept in self._concepts.values():
            if key in map(name_key, (concept.structure.title, *concept.structure.aliases)):
                raise Held(f"이미 있는 개념입니다. 이 ID로 연결해 주세요: {concept.structure.title} ({concept.id}, {concept.status})")
        if key in self._names:
            raise Same("이미 있는 후보입니다")
        similar = self._concepts.get(wanted.similar_to)
        if wanted.similar_to and similar is None:
            raise Held("similar_to의 개념을 찾지 못했습니다")
        evidence = self._evidence(wanted.evidence)
        self._check_rejected(_NEW, key, evidence)
        self._names.add(key)
        reason = f' · 근거: "{evidence}"' + (f" · 비슷한 개념: {self.wiki(similar.note)}" if similar else "")
        return Accepted(f"- 새 개념 후보: {name}", reason, (_NEW, key, evidence))

    def _evidence(self, text: str) -> str:
        """근거가 메모에 그대로 있어야 한다. 지어낸 근거와, AI가 읽은 뒤 바뀐 메모를 함께 거른다."""
        evidence = squash(text)
        if not 2 <= len(evidence) <= _EVIDENCE:
            raise Held(f"근거는 2자 이상 {_EVIDENCE}자 이하로 적어 주세요")
        if evidence not in self._written:
            raise Held("근거가 노트의 원문이나 내 기록에 그대로 있지 않습니다")
        if "[[" in evidence or "](" in evidence or "`" in markdown.mask_code([evidence])[0]:
            raise Held("근거에 링크나 짝이 맞지 않는 코드 기호가 있습니다. 다른 부분을 골라 주세요")
        return evidence

    def _check_parent(self, target_id: str) -> None:
        parents = self._vault.parents()
        if parents.get(self._note.id or ""):
            raise Held("상위 개념은 하나만 둡니다. 이미 상위 개념이 있습니다")
        if any(name == "PART_OF" for name, _ in self._links):
            raise Held("상위 개념 후보가 이미 있습니다")
        if reaches(parents, target_id, self._note.id or ""):
            raise Held("상위 개념이 서로를 가리켜 돌아옵니다")

    def _check_rejected(self, relation: str, target: str, evidence: str) -> None:
        """전에 적었는데 지금 노트에 없으면 사용자가 지운 것이다. 근거를 조금 늘이거나 줄인 것도 같은 제안으로 본다."""
        for before in self._registry.proposed(self._note.id or "", relation, target):
            if evidence in before or before in evidence:
                raise Held("사용자가 지운 제안입니다. 다른 근거가 있을 때만 다시 제안해 주세요")

    def _mirrored(self, name: str, target: Note) -> bool:
        """RELATED_TO는 어느 쪽에 적어도 같은 연결이다."""
        return name == "RELATED_TO" and any(n == name and other is self._note for n, other in self._vault.related(target))

    def _shares_domain(self, concept: Concept) -> bool:
        return bool(set(self._note.doc.texts("domains")) & set(concept.structure.domains))

    def wiki(self, target: Note) -> str:
        if self._vault.target(self._note, target.path.stem) is not target:
            raise Held(f"파일명이 겹쳐 링크로 가리킬 수 없습니다: {target.doc.title}")
        title = re.sub(r"[\[\]|`]", " ", target.doc.title)
        return f"[[{target.path.stem}|{title}]]"


def squash(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _written(doc: Document) -> list[str]:
    """원문과 내 기록의 글. 소제목은 근거가 아니므로 뺀다."""
    headings = {heading.line for heading in doc.headings}
    return [
        line for i, line in enumerate(doc.body) if i not in headings and doc.section_at(i) in ("원문", "내 기록")
    ]


def candidates(doc: Document) -> list[str]:
    lines = ((i, _CANDIDATE.match(line)) for i, line in enumerate(doc.body))
    return [found[1] for i, found in lines if found and doc.section_at(i) == "AI 제안"]


def insert(data: bytes, section: str, new: list[str]) -> bytes:
    """구역의 첫 소제목 앞에 줄을 더한다. 이미 있는 줄은 바이트까지 그대로다."""
    if not new:
        return data
    doc = read(data)
    raw = data.decode("utf-8").split("\n")
    end_of_line = "\r" if raw[0].endswith("\r") else ""
    offset = doc.body_line - 1
    at = next(i for i, h in enumerate(doc.headings) if h.level == 2 and h.text == section)
    heading = doc.headings[at]
    start = offset + (heading.line if heading.underline is None else heading.underline) + 1
    end = offset + doc.headings[at + 1].line if at + 1 < len(doc.headings) else len(raw)
    last = max((i for i in range(start, end) if raw[i].strip()), default=None)
    if last is None:
        place, before = start, [""]
    else:
        place, before = last + 1, [] if _LIST.match(raw[last]) else [""]
    after = [] if place < end else [""]
    if last is None and place < end:  # 제목 바로 뒤의 빈 줄 하나를 줄 앞에 그대로 쓴다
        place, before, after = place + 1, [], [] if place + 1 < end else [""]
    raw[place:place] = [line + end_of_line for line in (*before, *new, *after)]
    result = "\n".join(raw).encode("utf-8")
    changed = read(result)
    if changed.problems or check_structure(changed) or _written(changed) != _written(doc):
        raise ProposeError("제안을 적으면 노트의 구역이 깨집니다")
    return result
