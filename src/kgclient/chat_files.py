"""hook이 실행되지 못해 빠진 글을 두 도구가 저장한 대화 파일에서 찾아 채운다.

대화 중에 Mac이 꺼졌거나, hook을 아직 승인하지 않았거나, hook이 실패한 경우다. 두 도구의 파일 형식은 버전마다 바뀔 수
있으므로 hook이 모은 글을 우선하고, 사람의 글이라고 확실히 표시된 것만 읽는다. 명령 실행 결과와 파일 내용은 읽지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

from kgclient.chat import OFF, OTHER_AI, Line, Settings, append, clean, load, read, save, spool, stored, without_question
from kgclient.store import Store

_CODEX = ("sessions", "archived_sessions")
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
_SAME_PROMPT = timedelta(seconds=10)  # hook이 적은 시각과 대화 파일의 시각이 이만큼 가까우면 같은 글이다
_SAME_ANSWER = timedelta(seconds=60)


@dataclass(frozen=True)
class Said:
    who: str  # me, ai
    text: str
    at: datetime
    folder: str
    ended: bool = True  # 끝까지 받은 답인지. 도중에 꺼졌거나 아직 답하는 중이면 거짓이다


def files() -> list[tuple[str, Path]]:
    """(모은 글의 파일 이름, 대화 파일). 이름은 hook이 받는 session_id로 짓는다."""
    home = Path.home()
    found = [("claude", file) for file in (home / ".claude/projects").glob("*/*.jsonl")]
    for folder in _CODEX:
        found += [("codex", file) for file in (home / ".codex" / folder).rglob("rollout-*.jsonl")]
    return [(f"{tool}-{session[0]}", file) for tool, file in found if (session := _ID.search(file.stem))]


def by_person(name: str) -> bool:
    """Codex 앱은 스스로 연 대화에도 hook을 실행하는데, 그런 대화는 파일이 없거나 사용자의 대화가 아니라고 표시한다.

    첫 질문 때는 사용자의 대화도 아직 파일이 없을 수 있어서, hook이 아니라 정리할 때 확인한다.
    """
    tool, _, session = name.partition("-")
    if tool != "codex":
        return True
    found = [file for folder in _CODEX for file in (Path.home() / ".codex" / folder).rglob(f"rollout-*{session}.jsonl*")]
    plain = [file for file in found if file.suffix == ".jsonl"]
    return _is_user(next(_rows(plain[0]), {}).get("payload") or {}) if plain else bool(found)


def changed_within(minutes: int) -> set[str]:
    """대화 파일이 방금까지 바뀐 대화. AI가 오래 걸리는 답을 하는 중일 수 있다."""
    return {name for name, file in files() if time.time() - _changed(file) < minutes * 60}


def catch_up(store: Store, idle_minutes: int) -> list[str]:
    """빠진 글을 채우고, 한 일과 읽지 못한 파일을 돌려준다. 처음 실행한 때보다 앞선 대화는 가져오지 않는다."""
    settings = Settings.load(store)
    spool(store)
    known = load(_memory(store))
    since = datetime.fromisoformat(known.setdefault("since", datetime.now().astimezone().isoformat(timespec="seconds")))
    seen, problems, report = known.get("seen", {}), known.get("problems", {}), []
    current = files()
    for name, file in current:
        changed = _changed(file)
        if changed < since.timestamp() or seen.get(str(file)) == changed:
            continue
        try:
            said = list((_claude if name.startswith("claude-") else _codex)(file))
            # 대화가 끝난 뒤에도 파일이 바뀔 수 있어, 답을 다 받은 대화는 마지막 글의 시각으로 멈춘 시간을 잰다
            last = said[-1].at.timestamp() if said and said[-1].who == "ai" and said[-1].ended else changed
            if time.time() - last < idle_minutes * 60:
                continue
            problems.pop(name, None)
            added = _fill(store, settings, name, said, since)
            if added:
                report.append(f"채움 {name} 글 {added}개")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            problems[name] = f"{type(error).__name__}: {error}"[:200]
            report.append(f"대화 파일을 읽지 못함 {name} {problems[name]}")
        seen[str(file)] = changed
    save(_memory(store), {**known, "seen": {path: at for path, at in seen.items() if os.path.exists(path)},
                          "problems": {name: why for name, why in problems.items() if name in dict(current)}})  # fmt: skip
    return report


def problems(store: Store) -> dict[str, str]:
    return load(_memory(store)).get("problems", {})


def _memory(store: Store) -> Path:
    return store.folder / "chat-files.json"


def _fill(store: Store, settings: Settings, name: str, said: list[Said], since: datetime) -> int:
    target = spool(store) / f"{name}.jsonl"
    if target.with_suffix(".off").exists():
        return 0
    if any(item.who == "me" and OFF in clean(item.text) for item in said):
        target.with_suffix(".off").touch(mode=0o600)
        target.unlink(missing_ok=True)
        return 0
    lines = read(target) if target.exists() else []
    if any(line.who == "me" and not line.text.startswith("/") for line in lines) and not any(item.who == "me" for item in said):
        raise ValueError("hook은 질문을 받았는데 대화 파일에서는 찾지 못했다. 형식이 바뀐 것 같다")
    after = load(target.with_suffix(".json")).get("after")
    start = max(since, datetime.fromisoformat(after) + _SAME_ANSWER) if after else since  # 이미 정리하고 지운 글은 다시 채우지 않는다
    wanted = [replace(item, text=stored(clean(item.text) if item.who == "me" else without_question(item.text))) for item in said]
    missing = [item for item in wanted if item.text and item.at > start and not settings.excludes(item.folder)]
    left = [line for line in lines if line.who in ("me", "ai")]
    for same in (lambda line, item: line.text == item.text, _near):  # 글이 같은 것을 먼저 짝짓고, 남은 것은 시각으로 짝짓는다
        for item in list(missing):
            found = next((line for line in left if line.who == item.who and same(line, item)), None)
            if found:
                left.remove(found)
                missing.remove(item)
    if missing:
        quiet = max([datetime.fromisoformat(line.at) for line in lines] + [item.at for item in missing]).timestamp()
        for item in missing:
            append(target, item.who, item.text, item.folder, item.at)
        os.utime(target, (quiet, quiet))  # 멈춘 시간은 채운 때가 아니라 대화한 때부터 센다
    return len(missing)


def _near(line: Line, item: Said) -> bool:
    return abs(datetime.fromisoformat(line.at) - item.at) <= (_SAME_PROMPT if item.who == "me" else _SAME_ANSWER)


def _claude(file: Path) -> Iterator[Said]:
    mine, answer = False, None
    for row in _rows(file):
        kind, message, extra = row.get("type"), row.get("message") or {}, row.get("attachment") or {}
        if str(row.get("entrypoint", "")).startswith(("sdk", "remote")):
            return
        if row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary") or row.get("isApiErrorMessage"):
            continue
        at, folder = _when(row), str(row.get("cwd") or "")
        origin = (row.get("origin") or extra.get("origin") or {}).get("kind")
        text = _text(message.get("content"))
        if kind == "assistant" and text and message.get("stop_reason") == "end_turn":
            if mine:
                yield Said("ai", text, at, folder)
            answer = None
        elif kind == "assistant":
            answer = Said("ai", text, at, folder, ended=False) if text else answer
        elif kind == "user" and (OTHER_AI.match(text) or (text and row.get("projectsSession") and row.get("textNotTyped"))):
            if mine and answer:
                yield answer
            mine, answer = False, None
        elif kind == "user" and origin == "human":
            if mine and answer:
                yield answer
            mine, answer = True, None
            yield Said("me", text, at, folder)
        elif kind == "attachment" and extra.get("type") == "queued_command" and extra.get("humanTurn") and origin == "human":
            mine, answer = True, None  # 답하는 도중에 보낸 글. 앞의 글은 중간 보고이므로 답으로 세지 않는다
            yield Said("me", _text(extra.get("prompt")), at, folder)
    if mine and answer:
        yield answer


def _codex(file: Path) -> Iterator[Said]:
    folder, answer = "", None
    for row in _rows(file):
        kind, payload = row.get("type"), row.get("payload") or {}
        if kind == "session_meta":
            if not _is_user(payload):
                return
            folder = str(payload.get("cwd") or "")
        if kind != "event_msg":
            continue
        at, event, item = _when(row), payload.get("type"), payload.get("item") or {}
        if event == "item_completed" and item.get("type") == "UserMessage":
            answer = None
            yield Said("me", _text(item.get("content")), at, folder)
        elif event == "item_completed" and item.get("type") == "AgentMessage":
            answer = Said("ai", _text(item.get("content")), at, folder, ended=False)
        elif event in ("task_complete", "turn_aborted", "task_started"):
            last = payload.get("last_agent_message")
            if last or answer:
                yield Said("ai", last or answer.text, at if last else answer.at, folder)
            answer = None
    if answer:
        yield answer


def _is_user(about: dict) -> bool:
    return about.get("thread_source", "user") == "user" and about.get("source") != "exec"


def _rows(file: Path) -> Iterator[dict]:
    with open(file, "rb") as source:
        for line in source:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # 저장하는 도중에 꺼져 반만 적힌 줄
            if isinstance(row, dict):
                yield row


def _text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    parts = [part for part in content or () if isinstance(part, dict)]
    return "\n".join(part["text"] for part in parts if str(part.get("type")).lower() == "text" and part.get("text")).strip()


def _when(row: dict) -> datetime:
    """Python 3.10까지는 끝의 Z를 읽지 못한다."""
    return datetime.fromisoformat((row.get("timestamp") or "1970-01-01T00:00:00Z").replace("Z", "+00:00"))


def _changed(file: Path) -> float:
    try:
        return file.stat().st_mtime
    except OSError:
        return 0.0
