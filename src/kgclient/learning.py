"""노트를 세어 학습 현황을 만들고, 달라졌을 때 서버로 보낸다.

서버로는 등록한 개념의 이름, 날짜, 횟수와 코칭만 보낸다. 노트의 제목과 글은 코칭 노트의 추천 말고는 보내지 않는다.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from kgclient import chat_note, coach
from kgclient.chat_writer import SummaryError
from kgclient.coach import Candidate, Coaching, CoachError
from kgclient.concept import REGISTERED, Concept, Registry, concepts
from kgclient.index import is_external
from kgclient.pull import State, exclusive
from kgclient.rules import Document, validate
from kgclient.server import Server, ServerError
from kgclient.store import Store, digest
from kgclient.vault import Note, Vault, name_key, normalize

# 이 소제목 아래에 글이 있으면 근거로 센다. Vault의 노트 템플릿과 Notion 수집함 템플릿에 있는 이름이다.
_EXPLAINED = {"내 말로 설명한 정의", "내가 이해한 내용", "내 말로 설명하면"}
_PRACTICED = {"직접 해 본 것과 결과", "측정 결과와 단위", "직접 해 본 것은", "어떻게 풀었고 무엇으로 확인했나"}
_PROVES = ("STUDIES", "APPLIES")
_UNANSWERED = "답을 얻지 못한 질문"
_TOOLS = {"claude": "CLAUDE", "codex": "CODEX"}
_RECENT = timedelta(days=30)
_CANDIDATES = 5
_RULES = ("MENTIONED_NOT_PRACTICED", "EXPLAINED_NOT_PRACTICED", "QUESTION_OPEN", "GOAL_NOT_STARTED")


@dataclass(frozen=True)
class Record:
    """노트나 AI 대화 하나. 값은 개념의 ID다."""

    date: str
    topics: tuple[str, ...]
    explained: tuple[str, ...] = ()
    practiced: tuple[str, ...] = ()
    tool: str = ""  # AI 대화일 때만 있다
    open_questions: int = 0
    visible: bool = True  # 추천 후보를 셀 때 써도 되는 기록


@dataclass
class Learning:
    topics: dict[str, Concept]
    goals: set[str]
    records: list[Record]
    coachings: list[Coaching]
    candidates: list[Candidate] = field(default_factory=list)
    unknown_goals: list[str] = field(default_factory=list)  # 목표 목록에 있지만 등록하지 않은 이름

    @property
    def names(self) -> dict[str, str]:
        return {id: found.structure.title for id, found in self.topics.items()}

    @property
    def sendable(self) -> list[Coaching]:
        """주제의 등록이 풀렸거나 추천 칸을 지운 코칭은 보내지 않는다."""
        return [c for c in self.coachings if c.topic_id in self.topics and all(c.advice) and not _excluded(c.note.doc)]


def collect(store: Store, today: date) -> Learning:
    vault = Vault(store.vault)
    with Registry(store) as registry:
        topics = {found.id: found for found in concepts(vault, registry) if found.status == REGISTERED and not _excluded(found.note.doc)}
    goals, unknown = _goals(vault, topics)
    coachings = coach.history(vault)
    records = [*_records(vault, topics), *_finished(coachings, topics)]
    learning = Learning(topics, goals, sorted(records, key=lambda r: (r.date, r.topics)), coachings, unknown_goals=unknown)
    learning.candidates = _candidates(learning, today)
    return learning


def _excluded(doc: Document) -> bool:
    """서버와 관계없게 하려고 `sync: false`를 적은 노트. 횟수에도 넣지 않는다."""
    return doc.props.get("sync") is False


def _goals(vault: Vault, topics: dict[str, Concept]) -> tuple[set[str], list[str]]:
    """목록에 적은 개념과 그 아래의 개념이 모두 목표다."""
    by_name = {name_key(name): id for id, found in topics.items() for name in (*found.structure.aliases, found.structure.title)}
    goals = {by_name[name_key(name)] for name in vault.goals if name_key(name) in by_name}
    while True:
        below = {id for id, found in topics.items() if goals & set(found.structure.parents)} - goals
        if not below:
            return goals, [name for name in vault.goals if name_key(name) not in by_name]
        goals |= below


def _records(vault: Vault, topics: dict[str, Concept]) -> list[Record]:
    patterns = {id: [_pattern(name) for name in (found.structure.title, *found.structure.aliases)] for id, found in topics.items()}

    def named(text: str) -> set[str]:
        text = normalize(text)
        return {id for id, names in patterns.items() if any(name.search(text) for name in names)}

    found = []
    for note in vault.notes:
        doc = note.doc
        if validate(doc) or _excluded(doc) or coach.is_coaching(note) or len(vault.by_id[note.id]) > 1:
            continue
        explained, practiced = _answered(vault, note, _EXPLAINED), _answered(vault, note, _PRACTICED)
        if note.is_concept:
            if note.id in topics and explained:
                found.append(Record(_day(note), (note.id,), (note.id,), visible=is_external(doc)))
            continue
        if doc.props.get("type") != "record":
            continue
        related = [(name, target.id) for name, target in vault.related(note) if target and target.id in topics]
        text = "\n".join([doc.title, *doc.texts("keywords"), *chat_note.section(doc, "원문"), *chat_note.section(doc, "내 기록")])
        about = named(doc.title) | {id for name, id in related if name in _PROVES}
        mentioned = tuple(sorted(named(text) | {id for _, id in related}))
        tool = _TOOLS.get(_origin(doc, "chat"), "")
        if tool:
            found.append(Record(_day(note), mentioned, tool=tool, open_questions=_unanswered(doc)))
        elif mentioned:
            proven = tuple(sorted(about))
            found.append(Record(_day(note), mentioned, proven if explained else (), proven if practiced else (), visible=is_external(doc)))
    return found


def _pattern(name: str) -> re.Pattern:
    """'사가 패턴'과 '사가패턴'은 같은 이름이고, 'AI'는 'main'에 나온 것이 아니다. 한글 뒤에는 조사가 붙을 수 있다."""
    words = [re.escape(word) for word in re.split(r"[\s_-]+", normalize(name)) if word]
    if not words:
        return re.compile("(?!)")
    before = "(?<![가-힣])" if "가" <= words[0][0] <= "힣" else "(?<![a-z0-9])"
    after = "(?![a-z0-9])" if words[-1][-1].isascii() else ""
    return re.compile(before + r"[\s_-]*".join(words) + after)


def _origin(doc: Document, kind: str) -> str:
    """source_id가 'chat:claude:…'이면 kind가 chat일 때 'claude'다."""
    parts = str(doc.props.get("source_id", "")).split(":")
    return parts[1] if len(parts) > 1 and parts[0] == kind else ""


def _answered(vault: Vault, note: Note, names: set[str]) -> bool:
    """내가 답을 적은 소제목이 있는지. 폰 메모의 답은 `원문`에 있고, 다른 노트의 `원문`은 옮겨 온 글일 수 있어 보지 않는다."""
    doc = note.doc
    mine = ("내 기록", "원문") if _origin(doc, "notion") else ("내 기록",)
    headings = {heading.line: heading for heading in doc.headings}
    given = vault.template_lines(doc)
    level = 0  # 지금 줄이 들어 있는, 찾는 소제목의 단계
    for i, line in enumerate(doc.body):
        heading = headings.get(i)
        if heading and not 0 < level < heading.level:
            level = heading.level if heading.text in names and doc.section_at(i) in mine else 0
        elif not heading and level and line.strip(" \t-*+>") and line.strip() not in given:
            return True
    return False


def _unanswered(doc: Document) -> int:
    """대화 노트의 '답을 얻지 못한 질문' 아래에 인용한 질문의 수. 질문 사이는 빈 줄로 떨어져 있다."""
    count, inside, quoted = 0, False, False
    for line in chat_note.section(doc, "AI 제안"):
        if line.startswith("### "):
            inside = line[4:].strip() == _UNANSWERED
        count += inside and line.startswith(">") and not quoted
        quoted = line.startswith(">")
    return count


def _day(note: Note) -> str:
    """적은 날. 노트에 날짜가 없으면 마지막으로 고친 날로 본다."""
    for name in ("class_date", "created_on"):
        if name in note.doc.props:
            return str(note.doc.props[name])
    return date.fromtimestamp(note.path.stat().st_mtime).isoformat()


def _finished(coachings: list[Coaching], topics: dict[str, Concept]) -> list[Record]:
    """끝냈다고 적은 코칭은 직접 해 본 것으로 센다. 추천을 받기만 한 것은 세지 않는다."""
    return [
        Record(max(day for day, kind in c.log if kind == coach.DONE), (c.topic_id,), practiced=(c.topic_id,))
        for c in coachings
        if c.status == coach.DONE and c.topic_id in topics and not _excluded(c.note.doc)
    ]


def _candidates(learning: Learning, today: date) -> list[Candidate]:
    """AI에 이름이 나가므로 숨긴 개념은 뺀다. 숨긴 노트는 횟수에 넣지 않되, 이미 해 본 것을 권하지 않으려고 실습은 본다."""
    since = (today - _RECENT).isoformat()
    practiced = {id for r in learning.records for id in r.practiced}
    explained = {id for r in learning.records if r.visible for id in r.explained}
    recent = [r for r in learning.records if r.visible and r.date > since]
    mentions = Counter(id for r in recent for id in r.topics)
    questions = Counter({id: 0 for id in learning.topics})
    for r in recent:
        questions.update({id: r.open_questions for id in r.topics})
    above = {parent for found in learning.topics.values() for parent in found.structure.parents}
    found = []
    for id, topic in learning.topics.items():
        goal = id in learning.goals
        if id not in practiced and mentions[id] >= (1 if goal else 2):
            rule = "MENTIONED_NOT_PRACTICED"
        elif id not in practiced and id in explained:
            rule = "EXPLAINED_NOT_PRACTICED"
        elif questions[id]:
            rule = "QUESTION_OPEN"
        elif goal and id not in practiced and not mentions[id] and id not in above:  # 큰 묶음보다 그 아래의 개념을 권한다
            rule = "GOAL_NOT_STARTED"
        else:
            continue
        if is_external(topic.note.doc):
            found.append(Candidate(topic, rule, mentions[id], questions[id], goal))
    found.sort(key=lambda c: (not c.goal, _RULES.index(c.rule), -c.mentions, -c.open_questions, name_key(c.topic)))
    return found[:_CANDIDATES]


def snapshot(learning: Learning, now: datetime) -> dict:
    """서버로 보내는 것 전체."""
    names = learning.names
    return {
        "schemaVersion": 1,
        "computedAt": now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "coachings": [
            {
                "by": "CLAUDE", "pickedOn": c.picked_on, "topic": names[c.topic_id], "title": c.title,
                "why": why, "steps": steps, "doneWhen": done_when, "status": c.status,
                "log": [{"date": day, "type": kind} for day, kind in c.log],
            }
            for c in learning.sendable
            for why, steps, done_when in [c.advice]
        ],
        "candidates": [
            {"topic": c.topic, "rule": c.rule, "mentions": c.mentions, "openQuestions": c.open_questions} for c in learning.candidates
        ],
        "topics": [
            {"name": names[id], "area": next(iter(found.structure.domains), "대분류 없음"), "goal": id in learning.goals}
            for id, found in learning.topics.items()
        ],
        "records": [
            {
                "date": r.date,
                "topics": [names[id] for id in r.topics],
                "explained": [names[id] for id in r.explained],
                "practiced": [names[id] for id in r.practiced],
                "chat": {"tool": r.tool, "openQuestions": r.open_questions} if r.tool else None,
            }
            for r in learning.records
        ],
    }  # fmt: skip


def send(store: Store, server: Server, pick: bool, always: bool, ask: coach.Ask | None = None) -> list[str]:
    """필요하면 추천을 고르고 결과를 보낸다. always가 아니면 달라졌거나 날이 바뀌었을 때만 보낸다."""
    done = []
    with exclusive(store, "learning.lock"):
        state = State(store)
        try:
            now = datetime.now().astimezone()
            learning = collect(store, now.date())
            if pick and learning.candidates and coach.due(learning.coachings, state, now):
                try:
                    done.append(f"새 추천 {coach.pick(store, state, learning.candidates, learning.coachings, learning.names, now, ask)}")
                    learning = collect(store, now.date())
                except (CoachError, SummaryError) as error:
                    done.append(f"추천을 고르지 못함: {error}")  # 지난 추천을 그대로 두고 센 결과는 보낸다
            value = snapshot(learning, now)
            content = digest(json.dumps([{**value, "computedAt": None}, str(now.date())], ensure_ascii=False).encode("utf-8"))
            last = state.learning(f"sent:{server.url}")
            if not always and last.get("content") == content and "problem" not in last:
                return done
            at = now.isoformat(timespec="seconds")
            try:
                server.send_learning(value)
            except ServerError as error:
                state.save_learning(f"sent:{server.url}", {**last, "problem": str(error), "tried_at": at})
                raise
            state.save_learning(f"sent:{server.url}", {"content": content, "at": at})
            done.append(f"보냄 {server.url}")
            return done
        finally:
            state.close()
