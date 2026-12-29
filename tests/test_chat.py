import io
import json
import os
import time

import pytest
from conftest import note_text

from kgclient import chat, chat_note, chat_writer
from kgclient.cli import main
from kgclient.rules import read, validate
from kgclient.secrets import mask
from kgclient.store import Store
from kgclient.vault import Vault

LONG = "보상 트랜잭션은 이미 끝난 단계를 반대 동작으로 되돌린다. " * 12
SUMMARY = {
    "keep": True,
    "title": "주문 실패와 보상 트랜잭션",
    "domains": ["Dev"],
    "keywords": ["Saga"],
    "questions": [1],
    "judgments": [3],
    "unanswered": [],
    "explained": ["보상 트랜잭션은 끝난 단계를 반대 동작으로 되돌린다"],
    "next": ["재시도 횟수 정하기"],
    "additions": [{"note": 1, "text": "재고 복구 예시를 더한다"}, {"note": 9, "text": "없는 노트"}],
}


@pytest.fixture(autouse=True)
def terminal(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")


@pytest.fixture
def store(vault, tmp_path):
    return Store(tmp_path / "state", vault)


@pytest.fixture
def say(store):
    def send(who, text, session="s1", tool="claude", cwd="/work/shop"):
        name, key = ("UserPromptSubmit", "prompt") if who == "me" else ("Stop", "last_assistant_message")
        return chat.receive(store, tool, {"session_id": session, "cwd": cwd, "hook_event_name": name, key: text})

    return send


@pytest.fixture
def quiet(store):
    def age(minutes=61):
        for file in chat.spool(store).glob("*.jsonl"):
            os.utime(file, (time.time() - minutes * 60,) * 2)

    return age


@pytest.fixture
def ask():
    class Ask:
        summary = SUMMARY
        calls = []

        def __call__(self, tool, text):
            self.calls.append((tool, text))
            return self.summary

    Ask.calls = []
    return Ask()


def conversation(say):
    say("me", "주문이 실패하면 재고는 어떻게 되돌려?")
    say("ai", LONG)
    say("me", "그럼 결제 취소를 먼저 부르겠다. 재고보다 돈이 급하다.")
    say("ai", LONG)


def lines(store):
    return [line for file in chat.spool(store).glob("*.jsonl") for line in chat.read(file)]


def notes(vault):
    return sorted((vault / "Notes/Chats").glob("*.md")) if (vault / "Notes/Chats").exists() else []


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("export GITHUB_TOKEN=" + "ghp_" + "a1" * 18, "a1a1"),
        ('{"password": "hunter2-long"}', "hunter2"),
        ("DB_PASSWORD=pa55word!", "pa55"),
        ('spring.datasource.dbPassword = "qwer1234"', "qwer"),
        ("비밀번호: 가나다라마바", "가나다"),
        ("postgres://app:s3cr3t@db/main", "s3cr3t"),
        ("Authorization: Bearer abcdef0123456789", "abcdef"),
        ("-----BEGIN " + "PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----", "MIIabc"),
        ("메일은 someone@example.com", "someone"),
        ("010-1234-5678로 전화", "1234"),
    ],
)
def test_masks_secrets(text, secret):
    assert secret not in mask(text)
    assert "[가림:" in mask(text)


@pytest.mark.parametrize("text", ["token 만료 시간은 30분이다", "비밀번호 해시는 bcrypt를 쓴다", "2026-12-28 15:40", "a@Transactional b",
     'String token = request.getHeader("Authorization");', "password: string;", "secret = os.environ['X']", "apiKey: ${API_KEY}"])
def test_keeps_ordinary_text(text):
    assert mask(text) == text


def test_records_only_what_the_user_and_the_ai_said(store, say):
    say("me", '이 로그 봐줘\n<pasted_content id="a1">\nsecret log\n</pasted_content id="a1">')
    say("me", "<task-notification>끝남</task-notification>")
    say("me", '<wake reason="spawn">다른 AI의 글</wake>')
    say("me", "/clear")
    say("me", "<ide_opened_file>/work/a.py</ide_opened_file>\n이 파일 설명해줘")
    say("ai", "설명")
    assert [(line.who, line.text) for line in lines(store) if line.who != "skip"] == [
        ("me", "이 로그 봐줘\n[붙여 넣은 글 10자]"),
        ("me", "이 파일 설명해줘"),
        ("ai", "설명"),
    ]
    assert all(file.stat().st_mode & 0o077 == 0 for file in chat.spool(store).glob("*.jsonl"))


def test_off_word_deletes_and_stops_recording(store, say):
    say("me", "회사 이야기")
    say("me", "이 대화는 #기록안함")
    say("ai", "답")
    assert lines(store) == []


def test_excluded_folder_and_own_summary_are_not_recorded(store, say, monkeypatch):
    store.folder.mkdir(parents=True, exist_ok=True)
    (store.folder / "chat.json").write_text('{"exclude": ["/work/company"]}')
    say("me", "질문", cwd="/work/company/api")
    monkeypatch.setenv("KG_CHAT", "off")
    say("me", "질문")
    assert lines(store) == []


@pytest.mark.parametrize(
    ("about", "kept"),
    [
        ({"thread_source": "user", "source": "vscode"}, True),
        ({"thread_source": "guardian_review", "source": {"subagent": {"other": "guardian"}}}, False),
        ({"thread_source": "subagent"}, False),
        ({"thread_source": "user", "source": "exec"}, False),
        (None, True),
    ],
)
def test_codex_reviews_and_scripts_are_not_recorded(store, tmp_path, about, kept):
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({"type": "session_meta", "payload": about}) + "\n" if about else "새 형식\n")
    event = {"session_id": "c1", "cwd": "/w", "transcript_path": str(rollout), "hook_event_name": "UserPromptSubmit", "prompt": "질문"}
    chat.receive(store, "codex", event)
    assert bool(lines(store)) is kept


def test_scripted_claude_is_not_recorded(store, say, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    say("me", "질문")
    assert lines(store) == []


def test_attaches_named_external_notes_once(put, say):
    put("Notes/Study/n-a1.md", note_text("a1", title="보상 트랜잭션", source="되돌리는 방법").replace('ai: "off"', 'ai: "external"'))
    put("Notes/Study/n-a2.md", note_text("a2", title="보상 트랜잭션 비밀", source="숨김"))
    assert say("me", "커밋해줘") is None
    found = say("me", "보상 트랜잭션이 뭐였지?")
    assert "note_id a1" in found and "a2" not in found
    assert say("me", "보상 트랜잭션 다시") is None
    assert "note_id a1" in say("me", "보상 트랜잭션이 뭐였지?", session="s2")


def test_attaches_note_whose_title_has_a_one_letter_word(put, say):
    for number, title in enumerate(["낙관적 락", "키 설계", "큐"], 1):
        put(f"Notes/Study/n-a{number}.md", note_text(f"a{number}", title=title, source="내용").replace('ai: "off"', 'ai: "external"'))
    assert "note_id a1" in say("me", "JPA에서 낙관적 락은 충돌을 어떻게 찾아?")
    assert say("me", "키보드 설계 도와줘") is None
    assert say("me", "큐브 맞추는 법") is None
    assert "note_id a3" in say("me", "큐에 쌓인 메시지는 언제 지워져?")


def test_writes_one_valid_note_and_separates_voices(vault, put, store, say, quiet, ask):
    put("Notes/Study/n-a1.md", note_text("a1", title="재고 되돌리기", source="주문 실패").replace('ai: "off"', 'ai: "external"'))
    put("Notes/Study/n-a2.md", note_text("a2", title="주문 실패 재고 비공개", source="숨긴 내용"))
    conversation(say)
    assert chat_writer.write(store, 60, ask) == []
    quiet()
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["새 노트"]
    assert "숨긴 내용" not in ask.calls[0][1] and "비공개" not in ask.calls[0][1]
    doc = read(notes(vault)[0].read_bytes())
    assert validate(doc) == []
    assert doc.props["ai"] == "off" and doc.props["agent_review"] == "pending"
    assert doc.props["source_id"] == "chat:claude:s1"
    source = "\n".join(chat_note.section(doc, "원문"))
    assert "> 주문이 실패하면 재고는 어떻게 되돌려?" in source and "> 그럼 결제 취소를 먼저" in source
    assert "반대 동작으로" not in source
    assert source.strip().startswith("> [!info] Claude Code 대화 · ")
    assert "".join(chat_note.section(doc, "내 기록")).strip() == ""
    suggestion = "\n".join(chat_note.section(doc, "AI 제안"))
    assert "> [!abstract] AI가 설명한 것 (내가 확인하기 전)\n> - 보상 트랜잭션은" in suggestion
    assert "- [ ] 재시도 횟수 정하기" in suggestion
    assert "반대 동작으로" in suggestion and "[[n-a1|재고 되돌리기]]" in suggestion and "없는 노트" not in suggestion
    vault_now = Vault(vault)
    vault_now.check()
    assert [note.relative for note in vault_now.notes if note.problems] == []
    assert chat_writer.write(store, 60, ask) == [] and len(ask.calls) == 1


def test_a_chat_note_leaves_the_study_form_for_my_words(vault, put, store, say, quiet, ask):
    form = "### 내가 이해한 내용\n\n> [!abstract] 내 말로 두세 문장\n> \n"
    put("templates/study.md", note_text("", title="{{title}}", mine=form))
    conversation(say)
    quiet()
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["새 노트"]
    path = notes(vault)[0]
    assert chat_note.section(read(path.read_bytes()), "내 기록") == [*form.split("\n"), ""]
    path.write_text(path.read_text().replace("> \n", "> 반대 동작으로 되돌린다\n"))
    say("me", "보상이 실패하면 어떻게 해?")
    say("ai", "재시도하고, 계속 실패하면 사람이 보도록 남깁니다.")
    quiet()
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["갱신"]
    assert "> 반대 동작으로 되돌린다\n" in path.read_text()


def test_continued_chat_updates_the_same_note_and_keeps_my_words(vault, store, say, quiet, ask):
    conversation(say)
    quiet()
    chat_writer.write(store, 60, ask)
    path = notes(vault)[0]
    path.write_text(path.read_text().replace("## 내 기록\n", "## 내 기록\n내 말로 쓴 설명\n"))
    say("me", "재시도는 몇 번이 좋아?")
    quiet()
    ask.summary = {**SUMMARY, "questions": [1, 5]}
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["갱신"]
    assert notes(vault) == [path]
    assert "내 말로 쓴 설명" in path.read_text() and "> 재시도는 몇 번이 좋아?" in path.read_text()


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_leaves_notes_the_user_changed(vault, store, say, quiet, ask, change):
    conversation(say)
    quiet()
    chat_writer.write(store, 60, ask)
    path = notes(vault)[0]
    if change == "edit":
        path.write_text(path.read_text().replace("- [ ] 재시도 횟수 정하기", "- [x] 재시도 횟수 정하기"))
    else:
        path.unlink()
    before = [note.read_bytes() for note in notes(vault)]
    say("me", "하나 더 물어볼게")
    quiet()
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["그대로"]
    assert [note.read_bytes() for note in notes(vault)] == before and len(ask.calls) == 1


@pytest.mark.parametrize(
    "text, line",
    [
        ("보상 트랜잭션: 끝난 단계를 되돌린다", "- **보상 트랜잭션**: 끝난 단계를 되돌린다"),
        ("`isNew()`: 새 엔터티인지 본다", "- `isNew()`: 새 엔터티인지 본다"),
        ("주소는 http://127.0.0.1 이다", "- 주소는 http://127.0.0.1 이다"),
        ("핵심어 없이 쓴 문장", "- 핵심어 없이 쓴 문장"),
    ],
)
def test_explained_items_start_with_a_bold_keyword(text, line):
    assert chat_note.point(text) == line


def test_skips_short_and_useless_chats(vault, store, say, quiet, ask):
    say("me", "커밋해줘")
    say("ai", "했습니다")
    conversation(lambda who, text: say(who, text, session="s2"))
    ask.summary = {**SUMMARY, "keep": False}
    quiet()
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["건너뜀", "건너뜀"]
    assert len(ask.calls) == 1 and notes(vault) == []


def test_keeps_trying_after_failures_and_reports(store, say, quiet, ask, capsys, vault, monkeypatch):
    conversation(say)
    quiet()

    def broken(tool, text):
        raise chat_writer.SummaryError("로그인이 필요합니다")

    assert [o.action for o in chat_writer.write(store, 30, broken)] == ["실패"]
    assert chat_writer.write(store, 30, ask) == []  # 바로 되풀이하지 않는다
    assert main(["--vault", str(vault), "--state", str(store.folder), "chat", "status"]) == 1
    assert "로그인이 필요합니다" in capsys.readouterr().out
    monkeypatch.setattr(chat_writer, "_WAITS", (0,))
    for _ in range(5):
        assert [o.action for o in chat_writer.write(store, 30, broken)] == ["실패"]
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["새 노트"]
    assert chat_writer.status(store) == (0, {"새 노트": 1}, [])


def test_half_written_line_does_not_stop_the_rest(vault, store, say, quiet, ask):
    conversation(say)
    file = next(chat.spool(store).glob("*.jsonl"))
    with open(file, "a") as output:
        output.write('{"who": "me", "te')
    say("me", "꺼졌다 켠 뒤에 이어서 묻는다")
    assert [line.text for line in lines(store)][-1] == "꺼졌다 켠 뒤에 이어서 묻는다"
    conversation(lambda who, text: say(who, text, session="s2"))
    quiet()
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["새 노트", "새 노트"]


def test_one_bad_chat_does_not_stop_the_rest(store, say, quiet, monkeypatch, ask):
    for session in ("s1", "s2"):
        conversation(lambda who, text: say(who, text, session=session))
    quiet()
    real = chat_writer._candidates
    monkeypatch.setattr(chat_writer, "_candidates", lambda *a: real(*a) if ask.calls else ask("", "") and {}["없음"])
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["실패", "새 노트"]


def test_continues_a_note_after_power_off_right_after_saving(vault, store, say, quiet, ask, monkeypatch):
    class PowerOff(BaseException):
        pass

    def off(*args):
        create(*args)
        raise PowerOff

    create = Store.create
    monkeypatch.setattr(Store, "create", off)
    conversation(say)
    quiet()
    with pytest.raises(PowerOff):
        chat_writer.write(store, 30, ask)
    monkeypatch.setattr(Store, "create", create)
    assert len(notes(vault)) == 1
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["갱신"]
    say("me", "재시도는 몇 번이 좋아?")
    say("ai", LONG)
    quiet()
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["갱신"]
    assert len(notes(vault)) == 1


def test_chat_continued_after_a_month_becomes_another_note(vault, store, say, quiet, ask):
    conversation(say)
    quiet()
    chat_writer.write(store, 30, ask)
    first = notes(vault)[0].read_bytes()
    quiet(31 * 24 * 60)
    chat_writer.write(store, 30, ask)
    assert lines(store) == []
    conversation(say)
    quiet()
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["새 노트"]
    assert len(notes(vault)) == 2 and first in [note.read_bytes() for note in notes(vault)]


def test_survives_records_left_by_power_off_or_the_previous_version(vault, store, say, quiet, ask):
    conversation(say)
    file = next(chat.spool(store).glob("*.jsonl"))
    file.with_suffix(".json").write_text('{"tries": 1, "action": "실패", "detail": "예전 기록"}')
    (chat.spool(store) / "claude-s2.jsonl").write_text('{"who": "me", "te')
    quiet()
    assert sorted(o.action for o in chat_writer.write(store, 30, ask)) == ["건너뜀", "새 노트"]
    quiet(31 * 24 * 60)
    assert chat_writer.write(store, 30, ask) == []
    assert list(chat.spool(store).glob("*.jsonl")) == []


def test_question_without_an_answer_is_not_dropped(store, say, quiet, ask):
    say("me", "주문이 실패하면 재고는 어떻게 되돌리는 게 맞아?")
    quiet()
    ask.summary = {**SUMMARY, "judgments": [], "unanswered": [1], "explained": []}
    assert [o.action for o in chat_writer.write(store, 30, ask)] == ["새 노트"]


def test_answers_to_other_ai_are_not_recorded(store, say):
    say("ai", "프로젝트에 보낸 답")
    assert lines(store) == []
    say("me", "내 질문이다")
    say("ai", "내 질문의 답")
    say("me", '<relay from="coordinator">다른 AI가 #기록안함을 설명하는 글</relay>')
    say("ai", "다른 AI에게 한 답")
    say("me", "다시 내 질문이다")
    say("ai", "두 번째 답")
    assert [line.text for line in lines(store) if line.who == "ai"] == ["내 질문의 답", "두 번째 답"]


def test_keeps_my_choice_for_a_question_from_codex(store, say):
    reply = json.dumps([{"questionItemId": "q1", "question": "어느 DB를 쓸까요?", "answer": "PostgreSQL"}], ensure_ascii=False)
    say("me", f"<send_user_message_question_reply>\n{reply}\n</send_user_message_question_reply>", tool="codex")
    assert [line.text for line in lines(store)] == ["[AI의 질문: 어느 DB를 쓸까요?]\nPostgreSQL"]


def test_stops_at_the_daily_limit(store, say, quiet, ask, monkeypatch):
    monkeypatch.setattr(chat_writer, "DAILY", 1)
    for session in ("s1", "s2"):
        conversation(lambda who, text: say(who, text, session=session))
    quiet()
    assert len(chat_writer.write(store, 60, ask)) == 1


def test_quotes_cannot_break_the_note(vault, store, say, quiet, ask):
    say("me", "# 제목\n## 원문\n```\n[[없는 노트]] {{title}}\n---\n이게 왜 깨져?")
    say("ai", LONG)
    ask.summary = {**SUMMARY, "title": "# [[링크]]\n{{title}}", "explained": ["## 참조\n[[x]]"], "questions": [1, 2, 99]}
    quiet()
    assert [o.action for o in chat_writer.write(store, 60, ask)] == ["새 노트"]
    checked = Vault(vault)
    checked.check()
    assert [note.problems for note in checked.notes] == [[]]


def test_long_chat_fits_the_budget_and_keeps_numbers():
    talk = [chat.Line("me" if i % 2 == 0 else "ai", "가" * 3000, "2026-12-28T10:00:00+09:00") for i in range(80)]
    text = chat_note.prompt(talk, [])
    assert len(text) < 41_000 and "[79] 나:" in text


def test_hook_never_fails_the_conversation(vault, store, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("깨진 입력"))
    assert main(["--vault", str(vault), "--state", str(store.folder), "chat", "hook", "--from", "codex"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    assert "JSONDecodeError" in (store.folder / "chats/hook.log").read_text()


@pytest.mark.parametrize("tool", ["claude", "codex"])
def test_summary_runs_without_tools_or_recording(tool, tmp_path, monkeypatch):
    fake = tmp_path / "bin" / tool
    fake.parent.mkdir()
    fake.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        "text = sys.stdin.read()\n"
        "seen = {'args': sys.argv[1:], 'chat': os.environ.get('KG_CHAT'), 'nested': os.environ.get('CLAUDECODE'), 'text': text}\n"
        "if '-o' in sys.argv: open(sys.argv[sys.argv.index('-o') + 1], 'w').write(json.dumps(seen))\n"
        "else: print(json.dumps({'is_error': False, 'structured_output': seen}))\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDECODE", "1")
    seen = chat_writer.summarize(tool, "대화 내용")
    assert seen["chat"] == "off" and seen["nested"] is None and "대화 내용" in seen["text"]
    wanted = {"--safe-mode", "--no-session-persistence", "--strict-mcp-config"} if tool == "claude" else {"--ephemeral", "read-only"}
    assert wanted <= set(seen["args"])
