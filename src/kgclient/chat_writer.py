"""한동안 멈춘 대화를, 그 대화를 나눈 도구에 한 번 요약하게 한 뒤 노트로 저장한다."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from kgclient import chat_note
from kgclient.chat import Line, Settings, read, spool
from kgclient.index import Index
from kgclient.search import excerpt, search
from kgclient.source import fingerprint
from kgclient.store import Store, StoreError
from kgclient.vault import Vault

DAILY = 20  # 잘못 돌아도 사용량이 끝없이 늘지 않게 하루에 요약하는 횟수를 막는다
_TRIES = 3
_KEEP_DAYS = 30
_NOTES = 5
_SECONDS = 180
_OWNED = ("원문", "AI 제안")


class SummaryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Outcome:
    action: str  # 새 노트, 갱신, 건너뜀, 그대로, 실패
    session: str
    detail: str


Ask = Callable[[str, str], dict]


def write(store: Store, idle_minutes: int = 60, ask: Ask | None = None) -> list[Outcome]:
    ask = ask or summarize
    settings = Settings.load(store)
    outcomes = []
    for file in sorted(spool(store).glob("*.jsonl"), key=lambda item: item.stat().st_mtime):
        quiet = time.time() - file.stat().st_mtime
        done = _record(file)
        lines = read(file)
        if done.get("lines") == len(lines):
            if quiet > _KEEP_DAYS * 86400:
                file.unlink()
                file.with_suffix(".json").unlink()
            continue
        if quiet < idle_minutes * 60:
            continue
        if _used_today(store) >= DAILY:
            break
        outcome, extra = _write_one(store, settings, file, lines, done, ask)
        outcomes.append(outcome)
        finished = outcome.action != "실패" or done.get("tries", 0) + 1 >= _TRIES
        _save(file, {**done, "tries": 0 if outcome.action != "실패" else done.get("tries", 0) + 1, **extra,
                     **({"lines": len(lines)} if finished else {}), "action": outcome.action, "detail": outcome.detail})  # fmt: skip
    return outcomes


def _write_one(store: Store, settings: Settings, file: Path, lines: list[Line], done: dict, ask: Ask) -> tuple[Outcome, dict]:
    tool, _, session = file.stem.partition("-")
    if _trivial(lines):
        return Outcome("건너뜀", session, "짧은 대화"), {}
    note_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"knowledge-graph-chat:{tool}:{session}"))
    vault = Vault(store.vault)
    found = vault.by_id.get(note_id, [])
    if len(found) > 1:
        return Outcome("그대로", session, "같은 id의 노트가 여러 개"), {}
    if not found and "sections" in done:
        return Outcome("그대로", session, "사용자가 지운 노트"), {}
    if found:
        current = {name: fingerprint(chat_note.section(found[0].doc, name)) for name in _OWNED}
        if current != done.get("sections"):
            return Outcome("그대로", session, f"사용자가 고친 구역이 있는 노트: {found[0].relative}"), {}
    notes = _candidates(store, lines, note_id)
    used = {"asked_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        summary = ask(tool, chat_note.prompt(lines, [(title, text) for _, title, text in notes]))
        if not summary["keep"] and not found:
            return Outcome("건너뜀", session, "남길 내용이 없음"), used
        names = [(name, title) for name, title, _ in notes]
        parts = chat_note.sections(tool, lines, summary, names)
        if found:
            relative, action = found[0].relative, "갱신"
            store.replace(relative, found[0].data, chat_note.replace(found[0].data, parts), note_id)
        else:
            relative, action = f"{settings.folder}/n-{note_id}.md", "새 노트"
            store.create(relative, chat_note.new_note(note_id, tool, session, lines, summary, names, settings))
    except (SummaryError, StoreError, KeyError, TypeError, ValueError) as error:
        return Outcome("실패", session, str(error)[:300]), used
    return Outcome(action, session, relative), {**used, "sections": {name: fingerprint(rows) for name, rows in parts.items()}}


def _trivial(lines: list[Line]) -> bool:
    """AI에 물을 필요도 없는 짧은 대화. 애매하면 AI가 keep으로 판단한다."""
    mine = sum(len(line.text) for line in lines if line.who == "me")
    theirs = sum(len(line.text) for line in lines if line.who == "ai")
    return mine < 15 or theirs < 300


def _candidates(store: Store, lines: list[Line], own_id: str) -> list[tuple[str, str, str]]:
    """보탤 만한 기존 노트. 내용이 AI로 가므로 AI에 보여도 되는 노트만 고른다. (파일 이름, 제목, 발췌)"""
    question = " ".join(line.text[:300] for line in lines if line.who == "me")[:2000]
    with Index(store) as index:
        hits = [hit for hit in search(index, question, _NOTES + 1, external=True) if hit.id != own_id][:_NOTES]
    return [
        (Path(hit.path).stem, hit.title, " ".join(excerpt(hit.passages[0].text, question, 200).split()) if hit.passages else "")
        for hit in hits
    ]


def summarize(tool: str, text: str) -> dict:
    """도구와 파일 접근 없이 한 번만 묻는다. 이 요청이 다시 대화로 기록되지 않게 KG_CHAT을 끈다."""
    schema = json.dumps(chat_note.SCHEMA, ensure_ascii=False)
    inherited = ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT")  # AI가 이 명령을 실행했을 때 물려받는 값
    environment = {**{name: value for name, value in os.environ.items() if name not in inherited}, "KG_CHAT": "off"}
    with tempfile.TemporaryDirectory(prefix="kg-chat-") as folder:
        answer = Path(folder) / "answer.json"
        if tool == "claude":
            command = [
                "claude", "-p", "--safe-mode", "--model", "haiku", "--tools", "", "--disallowedTools", "mcp__*",
                "--strict-mcp-config", "--no-session-persistence", "--system-prompt", chat_note.INSTRUCTIONS,
                "--output-format", "json", "--json-schema", schema,
            ]  # fmt: skip
        else:
            (Path(folder) / "schema.json").write_text(schema, encoding="utf-8")
            command = [
                "codex", "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "-s", "read-only", "-C", folder,
                "--disable", "hooks", "--output-schema", f"{folder}/schema.json", "-o", str(answer), "-",
            ]  # fmt: skip
            text = f"{chat_note.INSTRUCTIONS}\n명령을 실행하거나 파일을 읽지 말고 바로 답한다.\n\n{text}"
        try:
            done = subprocess.run(command, cwd=folder, env=environment, input=text, capture_output=True, text=True, timeout=_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SummaryError(f"{command[0]}을(를) 실행하지 못했습니다: {type(error).__name__}") from error
        if done.returncode:
            raise SummaryError(f"{command[0]} 종료 코드 {done.returncode}: {(done.stderr or done.stdout).strip()[-200:]}")
        try:
            if tool == "claude":
                result = json.loads(done.stdout)
                value = result.get("structured_output")
                if result.get("is_error") or not isinstance(value, dict):
                    raise SummaryError(f"요약을 받지 못했습니다: {str(result.get('result'))[:200]}")
                return value
            return json.loads(answer.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise SummaryError("요약 형식을 읽을 수 없습니다") from error


def status(store: Store) -> tuple[int, dict[str, int], list[tuple[str, str]]]:
    """(정리를 기다리는 대화 수, 결과별 수, 실패한 대화와 이유)"""
    waiting, counts, failed = 0, {}, []
    for file in spool(store).glob("*.jsonl"):
        done = _record(file)
        if done.get("action") == "실패":
            failed.append((file.stem, done["detail"]))
        if done.get("lines") != len(read(file)):
            waiting += 1
        elif done["action"] != "실패":
            counts[done["action"]] = counts.get(done["action"], 0) + 1
    return waiting, counts, failed


def _used_today(store: Store) -> int:
    since = datetime.now().astimezone() - timedelta(days=1)
    asked = [_record(file.with_suffix(".jsonl")).get("asked_at") for file in spool(store).glob("*.json")]
    return sum(datetime.fromisoformat(at) > since for at in asked if at)


def _record(file: Path) -> dict:
    record = file.with_suffix(".json")
    return json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}


def _save(file: Path, record: dict) -> None:
    temporary = file.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, file.with_suffix(".json"))
