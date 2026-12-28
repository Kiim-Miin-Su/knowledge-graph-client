import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from kgclient import chat, chat_files, chat_writer
from kgclient.cli import main
from kgclient.store import Store

SESSION = "11111111-2222-4333-8444-555555555555"
LONG = "낙관적 락은 버전을 비교해 충돌을 찾는다. " * 12
START = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=3)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    return tmp_path / "home"


@pytest.fixture
def store(vault, tmp_path):
    store = Store(tmp_path / "state", vault)
    store.folder.mkdir(parents=True)
    chat.save(store.folder / "chat-files.json", {"since": (START - timedelta(hours=1)).isoformat()})
    return store


def stamp(seconds):
    return (START + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def claude(home, *rows):
    file = home / ".claude/projects/-work-shop" / f"{SESSION}.jsonl"
    common = {"sessionId": SESSION, "cwd": "/work/shop", "entrypoint": "cli", "isSidechain": False}
    return write(file, [{**common, "timestamp": stamp(at), **row} for at, row in rows])


def codex(home, *rows, **about):
    file = home / ".codex/sessions/2026/12/25" / f"rollout-2026-12-25T10-00-00-{SESSION}.jsonl"
    meta = {"type": "session_meta", "payload": {"id": SESSION, "cwd": "/work/shop", "thread_source": "user", "source": "vscode", **about}}
    return write(file, [meta, *({"timestamp": stamp(at), "type": "event_msg", "payload": row} for at, row in rows)])


def write(file, rows):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    os.utime(file, (time.time() - 2 * 86400,) * 2)
    return file


def me(text, **more):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}, **more}


def ai(text, stop="end_turn"):
    return {"type": "assistant", "message": {"role": "assistant", "stop_reason": stop, "content": [{"type": "text", "text": text}]}}


def item(kind, text):
    return {"type": "item_completed", "item": {"type": kind, "content": [{"type": "text" if kind == "UserMessage" else "Text", "text": text}]}}


def recorded(store):
    return [(line.who, line.text) for file in chat.spool(store).glob("*.jsonl") for line in chat.read(file)]


def test_fills_a_claude_chat_the_hook_never_saw(home, store):
    claude(
        home,
        (0, me("낙관적 락이 뭐야?")),
        (1, ai("찾아보겠습니다", "tool_use")),
        (2, {"type": "user", "toolUseResult": {}, "message": {"content": [{"type": "tool_result", "content": "파일 내용"}]}}),
        (3, ai("첫 답")),
        (4, {"type": "last-prompt"}),
        (10, me("이전 대화 요약", isCompactSummary=True, origin=None)),
        (11, me("<command-name>/model</command-name>", origin=None)),
        (12, ai("명령 뒤에 이어진 답")),
        (13, me("<command-message>x</command-message><command-name>/model</command-name><command-args></command-args>")),
        (14, me("<command-name>/explain</command-name>\n<command-args>인덱스가 뭐야?</command-args>")),
        (15, me("<system-reminder>안내</system-reminder>\n덧붙은 안내가 있는 글")),
        (20, me([{"type": "text", "text": "password=hunter2-long 로 접속하면?"}, {"type": "image"}])),
        (21, ai("중간 보고", "tool_use")),
        (22, {"type": "attachment", "attachment": {"type": "queued_command", "humanTurn": True, "origin": {"kind": "human"}, "prompt": "아니 비관적 락으로"}}),
        (23, ai("둘째 답")),
        (30, {**me("<task-notification>끝남</task-notification>"), "origin": {"kind": "task-notification"}}),
        (31, ai("작업이 끝난 뒤의 답")),
        (40, me('<wake reason="mention">프로젝트의 글</wake>', projectsSession=True, textNotTyped=True)),
        (41, ai("프로젝트에 한 답")),
        (50, me("프로젝트 세션에 직접 쓴 글", projectsSession=True)),
        (51, ai("쓰다가 만 답", "tool_use")),
    )
    assert chat_files.catch_up(store, 30) == [f"채움 claude-{SESSION} 글 11개"]
    assert recorded(store) == [
        ("me", "낙관적 락이 뭐야?"),
        ("ai", "첫 답"),
        ("ai", "명령 뒤에 이어진 답"),
        ("me", "/explain 인덱스가 뭐야?"),
        ("me", "덧붙은 안내가 있는 글"),
        ("me", "password=[가림: 비밀값] 로 접속하면?"),
        ("me", "아니 비관적 락으로"),
        ("ai", "둘째 답"),
        ("ai", "작업이 끝난 뒤의 답"),
        ("me", "프로젝트 세션에 직접 쓴 글"),
        ("ai", "쓰다가 만 답"),
    ]
    assert chat_files.catch_up(store, 30) == []


def test_fills_only_the_answer_lost_by_power_off_and_writes_the_note_at_once(home, store):
    file = chat.spool(store) / f"claude-{SESSION}.jsonl"
    for who, text, at in (("me", "낙관적 락이 뭐야?", 0), ("ai", LONG, 9), ("me", "그럼 재시도는 어디에 둬야 해?", 60)):
        chat.append(file, who, text, "/work/shop", START + timedelta(seconds=at))
    claude(home, (0, me("낙관적 락이 뭐야?")), (8, ai(LONG)), (59, me("그럼 재시도는 어디에 둬야 해?")), (70, ai("트랜잭션 바깥에")))
    assert chat_files.catch_up(store, 30) == [f"채움 claude-{SESSION} 글 1개"]
    assert [who for who, _ in recorded(store)] == ["me", "ai", "me", "ai"]
    summary = {"keep": False}
    assert [o.action for o in chat_writer.write(store, 30, lambda tool, text: summary)] == ["건너뜀"]


def test_does_not_fill_the_question_about_changed_notes(home, store):
    claude(home, (0, me("낙관적 락이 뭐야?")), (3, ai(f"{LONG}\n\n바뀐 노트가 3개 있습니다. 지금 같이 볼까요?")))
    chat_files.catch_up(store, 30)
    assert recorded(store) == [("me", "낙관적 락이 뭐야?"), ("ai", LONG.strip())]


def test_two_quick_prompts_are_told_apart(home, store):
    chat.append(chat.spool(store) / f"claude-{SESSION}.jsonl", "me", "둘째 질문", "/work/shop", START + timedelta(seconds=5))
    claude(home, (0, me("첫째 질문")), (5, me("둘째 질문")))
    chat_files.catch_up(store, 30)
    assert recorded(store) == [("me", "첫째 질문"), ("me", "둘째 질문")]


def test_fills_a_codex_chat(home, store):
    codex(
        home,
        (0, {"type": "task_started"}),
        (1, item("UserMessage", "격리 수준이 뭐야?")),
        (2, item("AgentMessage", "살펴보겠습니다")),
        (3, item("AgentMessage", "마지막 답")),
        (4, {"type": "task_complete", "last_agent_message": "마지막 답"}),
        (10, item("UserMessage", "예를 들어줘")),
        (11, item("AgentMessage", "예를 드는 도중")),
    )
    chat_files.catch_up(store, 30)
    assert recorded(store) == [("me", "격리 수준이 뭐야?"), ("ai", "마지막 답"), ("me", "예를 들어줘"), ("ai", "예를 드는 도중")]


@pytest.mark.parametrize("about", [{"thread_source": "subagent"}, {"source": "exec"}])
def test_leaves_codex_subagents_and_scripts(home, store, about):
    codex(home, (0, item("UserMessage", "질문")), **about)
    chat_files.catch_up(store, 30)
    assert recorded(store) == []


@pytest.mark.parametrize(
    ("about", "suffix", "asked"),
    [(None, "", 0), ({"thread_source": "memory"}, "", 0), ({}, "", 1), ({}, ".zst", 1)],
)
def test_does_not_summarize_chats_codex_opened_by_itself(home, store, about, suffix, asked):
    chat.append(chat.spool(store) / f"codex-{SESSION}.jsonl", "me", "Summarize the memories below. " * 20, "/w", START)
    os.utime(chat.spool(store) / f"codex-{SESSION}.jsonl", (START.timestamp(),) * 2)
    if about is not None:
        file = codex(home, **about)
        file.rename(file.with_name(file.name + suffix))
    calls = []
    outcomes = chat_writer.write(store, 30, lambda tool, text: calls.append(tool) or {"keep": False})
    assert [o.action for o in outcomes] == ["건너뜀"] and len(calls) == asked


def test_respects_off_word_excluded_folder_and_start(home, store):
    claude(home, (0, me("회사 이야기")), (1, me("이 대화는 #기록안함")))
    chat_files.catch_up(store, 30)
    assert recorded(store) == [] and (chat.spool(store) / f"claude-{SESSION}.off").exists()

    (store.folder / "chat.json").write_text('{"exclude": ["/work/shop"]}')
    codex(home, (0, item("UserMessage", "질문")))
    chat_files.catch_up(store, 30)
    assert recorded(store) == []

    (store.folder / "chat.json").unlink()
    chat.save(store.folder / "chat-files.json", {"since": (START + timedelta(seconds=5)).isoformat()})
    codex(home, (0, item("UserMessage", "기록을 켜기 전")), (9, item("UserMessage", "켠 뒤")))
    chat_files.catch_up(store, 30)
    assert recorded(store) == [("me", "켠 뒤")]


def test_first_run_does_not_import_old_chats(home, vault, tmp_path):
    claude(home, (0, me("예전 대화")))
    store = Store(tmp_path / "new", vault)
    assert chat_files.catch_up(store, 30) == [] and recorded(store) == []


def test_leaves_a_chat_that_is_still_going(home, store):
    now = (datetime.now(timezone.utc) - START).total_seconds()
    file = claude(home, (now - 60, me("방금 한 질문")), (now - 30, ai("방금 한 답")))
    assert chat_files.catch_up(store, 30) == []
    os.utime(file)  # 대화가 끝난 뒤에 파일만 바뀐 경우
    claude(home, (0, me("사흘 전 질문")), (1, ai("사흘 전 답")))
    os.utime(file)
    assert chat_files.catch_up(store, 30) == [f"채움 claude-{SESSION} 글 2개"]


def test_leaves_a_chat_that_is_still_being_answered(home, store):
    file = claude(home, (0, me("오래 걸리는 일 해줘")), (1, ai("먼저 살펴보겠습니다", "tool_use")))
    os.utime(file)
    assert chat_files.catch_up(store, 30) == []


def test_reports_a_file_it_no_longer_understands(home, store, vault, capsys):
    chat.append(chat.spool(store) / f"claude-{SESSION}.jsonl", "me", "질문", "/work/shop", START)
    claude(home, (0, {"type": "new-kind", "text": "질문"}))
    chat_files.catch_up(store, 30)
    assert main(["--vault", str(vault), "--state", str(store.folder), "chat", "status"]) == 1
    assert "대화 파일을 읽지 못함" in capsys.readouterr().out
