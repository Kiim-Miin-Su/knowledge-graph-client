import json
import os
import re
from datetime import date, datetime, timedelta

import pytest
from conftest import note_text

from kgclient import chat, chat_note, coach, learning
from kgclient.chat_writer import SummaryError
from kgclient.cli import main
from kgclient.pull import State
from kgclient.server import ServerError
from kgclient.store import Store
from kgclient.vault import Vault

TODAY = date.today()
SECRET = "아무도 보면 안 되는 글"
ANSWER = {
    "topic": "Outbox", "title": "주문 예제에서 이벤트 유실 재현하기", "why": "최근 30일에 2번 다뤘습니다.",
    "steps": ["서버를 끄고 이벤트가 사라지는지 본다", "Outbox 테이블을 넣고 되풀이한다"], "doneWhen": "두 결과를 비교한 표",
}  # fmt: skip


def ago(days):
    return (TODAY - timedelta(days)).isoformat()


class FakeServer:
    url = "http://127.0.0.1:1"

    def __init__(self):
        self.received = []
        self.error = None

    def send_learning(self, snapshot):
        if self.error:
            raise ServerError(self.error)
        self.received.append(json.loads(json.dumps(snapshot)))


@pytest.fixture
def run(vault, tmp_path):
    return lambda *args: main(["--vault", str(vault), "--state", str(tmp_path / "state"), *args])


@pytest.fixture
def store(vault, tmp_path):
    return Store(tmp_path / "state", vault.resolve())


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def concepts(run, capsys):
    """Kafka 아래에 Outbox와 멱등성이 있고 Kafka만 목표로 적는다. DDD는 목표가 아니다."""
    for args in (("Kafka", "--domain", "Dev"), ("Outbox", "--alias", "아웃박스", "--part-of", "Kafka"), ("멱등성", "--part-of", "Kafka"), ("DDD", "--domain", "Dev")):
        assert run("concept", "add", *args, "--apply") == 0
    capsys.readouterr()


@pytest.fixture
def goals(concepts, put):
    put("templates/goals.md", "# 목표\n\n- kafka\n- 등록 안 한 이름\n")


@pytest.fixture
def note(put):
    """날짜를 적은 노트를 만든다."""

    def write(note_id, day, folder="Notes/Study", source_id="", extra="", **kwargs):
        text = note_text(note_id, **{"ai": "external", **kwargs})
        head = f'created_on: "{day}"\n' + (f'source_id: "{source_id}"\n' if source_id else "") + extra
        return put(f"{folder}/n-{note_id}.md", text.replace("publication_candidate", head + "publication_candidate", 1))

    return write


@pytest.fixture
def send(store, server):
    def call(pick=True, always=False, answer=ANSWER):
        asked = []

        def ask(shape, text):
            asked.append(text)
            if isinstance(answer, Exception):
                raise answer
            return answer

        call.asked = asked
        return learning.send(store, server, pick, always, ask)

    return call


def collect(store):
    return learning.collect(store, TODAY)


def rows(store):
    """(주제, 설명, 실습)을 이름으로."""
    found = collect(store)
    return [tuple([found.names[id] for id in ids] for ids in (r.topics, r.explained, r.practiced)) for r in found.records]


@pytest.mark.parametrize(
    "text, found",
    [
        ("아웃박스를 봤다", ["Outbox"]),
        ("OUTBOX가 필요한 이유", ["Outbox"]),
        ("OutboxEvent와 toolbox", []),
        ("비멱등성", []),
        ("멱 등성이 아니라 멱등성은", ["멱등성"]),
    ],
)
def test_topics_are_found_by_name(concepts, note, store, text, found):
    note("a1", ago(1), title="메모", source=text)
    assert [topics for topics, _, _ in rows(store)] == ([found] if found else [])


def test_evidence_counts_only_for_the_subject_of_the_note(concepts, note, store):
    mine = "### 내가 이해한 내용\n\n#### 요점\n\nKafka로 보내기 전에 DB에 적는다.\n\n### 직접 해 본 것과 결과\n\n- \n"
    note("a1", ago(1), title="Outbox 정리", mine=mine)
    [(topics, explained, practiced)] = rows(store)
    assert sorted(topics) == ["Kafka", "Outbox"]
    assert (explained, practiced) == (["Outbox"], [])


def test_lines_that_came_with_the_template_are_not_my_answer(store, note, put, concepts):
    box = "### 내가 이해한 내용\n\n> [!abstract] 내 말로\n> \n\n"
    table = "### 직접 해 본 것과 결과\n\n| 조건 | 값 |\n| --- | --- |\n|  |  |\n"
    put("templates/study.md", note_text("", title="{{title}}", mine=box + table))
    note("a1", ago(1), title="Outbox", mine=box + table)
    note("a2", ago(2), title="Outbox", mine=box.replace("> \n", "> DB에 먼저 적는다\n") + table)
    note("a3", ago(3), title="Outbox", mine=box + table + "| 재시도 | 3 |\n")
    assert sorted((explained, practiced) for _, explained, practiced in rows(store)) == [([], []), ([], ["Outbox"]), (["Outbox"], [])]


def test_only_phone_memos_prove_something_in_the_source(concepts, note, store):
    copied = "### 직접 해 본 것은\n\n두 번 보내도 한 번만 처리됐다"
    note("a1", ago(2), title="멱등성", source=copied)
    note("a2", ago(1), title="멱등성", source=copied, source_id="notion:p1", folder="Notes/Inbox")
    assert [practiced for _, _, practiced in rows(store)] == [[], ["멱등성"]]


def test_chats_are_mentions_and_never_evidence(concepts, note, store):
    path = note("c1", ago(1), title="Outbox 질문", source_id="chat:codex:s1", ai="off", mine="### 내가 이해한 내용\n알겠다", folder="Notes/Chats")
    path.write_text(path.read_text() + "\n### 답을 얻지 못한 질문\n\n> 첫 질문\n>\n> 이어진 글\n\n> 둘째 질문\n\n### 다음에 할 것\n\n> 아님\n")
    [chat] = collect(store).records
    assert (chat.tool, chat.open_questions, chat.explained) == ("CODEX", 2, ())


def test_notes_out_of_sync_and_broken_notes_are_not_counted(concepts, note, put, store):
    note("a1", ago(1), title="Outbox", extra="sync: false\n")
    put("Notes/Study/broken.md", "---\nid: [\n---\n# Outbox\n")
    put("Notes/Inbox/draft.md", "Outbox 메모")
    assert collect(store).records == []


def test_goals_include_the_concepts_below(goals, store):
    found = collect(store)
    assert sorted(found.names[id] for id in found.goals) == ["Kafka", "Outbox", "멱등성"]
    assert found.unknown_goals == ["등록 안 한 이름"]
    # 큰 묶음인 Kafka는 권하지 않는다
    assert [(c.topic, c.rule) for c in found.candidates] == [("Outbox", "GOAL_NOT_STARTED"), ("멱등성", "GOAL_NOT_STARTED")]


def test_candidates_put_goals_first_and_skip_what_i_practiced(goals, note, store):
    for number in range(3):
        note(f"d{number}", ago(number), title="DDD")
    note("o1", ago(1), title="아웃박스")
    note("i1", ago(40), title="멱등성", mine="### 직접 해 본 것과 결과\n했다", ai="off")
    note("old", ago(31), title="Outbox")
    assert [(c.topic, c.rule, c.mentions) for c in collect(store).candidates] == [
        ("Outbox", "MENTIONED_NOT_PRACTICED", 1),
        ("DDD", "MENTIONED_NOT_PRACTICED", 3),
    ]


def test_hidden_notes_and_concepts_do_not_reach_the_ai(goals, note, store, vault):
    note("d1", ago(1), title="DDD", ai="off")
    note("d2", ago(1), title="DDD", ai="off")
    file = next(n.path for n in Vault(vault).notes if n.doc.title == "Outbox")
    file.write_text(file.read_text().replace('ai: "external"', 'ai: "off"'))
    assert [c.topic for c in collect(store).candidates] == ["멱등성"]


def test_nothing_written_in_notes_leaves_the_mac(goals, note, send, server, vault):
    mine = f"### 내가 이해한 내용\n{SECRET}"
    note("a1", ago(1), title=f"Outbox {SECRET}", source=SECRET, mine=mine, references=f"[{SECRET}](https://example.com/{SECRET})")
    path = note("c1", ago(1), title=f"Outbox {SECRET}", source=SECRET, source_id="chat:claude:s1", ai="off", folder="Notes/Chats")
    path.write_text(path.read_text() + f"\n### 답을 얻지 못한 질문\n\n> {SECRET}\n")
    send()
    coach_note = next(iter((vault / "Notes/Coaching").iterdir()))
    coach_note.write_text(coach_note.read_text().replace("## 내 기록\n", f"## 내 기록\n\n- {TODAY} 진행: {SECRET}\n"))
    send()
    for text in (*send.asked, *map(json.dumps, server.received), json.dumps(server.received, ensure_ascii=False)):
        assert SECRET not in text and "example.com" not in text and "a1" not in re.findall(r'"(\w+)"', text)
    assert server.received[-1]["coachings"][0]["log"] == [{"date": str(TODAY), "type": "WORKED"}]
    assert [r["chat"] for r in server.received[-1]["records"]].count({"tool": "CLAUDE", "openQuestions": 1}) == 1


def test_a_pick_becomes_one_valid_note(goals, note, send, run, server, vault):
    note("o1", ago(1), title="Outbox")
    note("o2", ago(2), title="Outbox")
    assert [line.split()[0] for line in send()] == ["새", "보냄"]
    [coaching] = server.received[0]["coachings"]
    assert coaching == {"by": "CLAUDE", "pickedOn": str(TODAY), "status": "PROPOSED", "log": [], **ANSWER}
    checked = Vault(vault)
    checked.check()
    [made] = [n for n in checked.notes if coach.is_coaching(n)]
    assert made.problems == [] and "최근 30일에 2번 다뤘지만" in made.data.decode()
    assert run("check") == 0
    assert send() == [] and send.asked == []  # 같은 주에는 다시 고르지 않고, 달라진 것이 없으면 보내지 않는다


def test_a_pick_shows_the_counted_reason_in_a_box(goals, note, send, vault):
    note("o1", ago(1), title="Outbox")
    note("o2", ago(2), title="Outbox")
    send()
    [made] = [n for n in Vault(vault).notes if coach.is_coaching(n)]
    box = [f"> [!info] {TODAY}에 받은 추천 · Outbox", "> - 프로그램이 센 근거: 최근 30일에 2번 다뤘지만 직접 해 본 기록이 없습니다.", "> - 최근 30일에 다룬 횟수: 2번"]
    assert [line for line in chat_note.section(made.doc, "원문") if line] == box
    assert chat_note.section(made.doc, "내 기록") == [""]  # 글이 생기면 시작한 것으로 세므로 양식을 넣지 않는다


def test_progress_is_kept_and_a_finished_coaching_is_practice(goals, note, send, run, server, vault, capsys):
    note("o1", ago(1), title="Outbox")
    send()
    assert run("learning", "log", "유실을", "재현했다") == 0
    send()
    assert server.received[-1]["coachings"][0]["status"] == "STARTED"
    assert run("learning", "done", "표로 정리했다") == 0
    path = next(iter((vault / "Notes/Coaching").iterdir()))
    assert f"## 내 기록\n\n- {TODAY} 진행: 유실을 재현했다\n- {TODAY} 끝냄: 표로 정리했다\n\n## 참조\n" in path.read_text()
    send()
    last = server.received[-1]
    assert last["coachings"][0]["status"] == "DONE"
    assert [r for r in last["records"] if r["practiced"]] == [
        {"date": str(TODAY), "topics": ["Outbox"], "explained": [], "practiced": ["Outbox"], "chat": None}
    ]
    assert "Outbox" not in [c["topic"] for c in last["candidates"]]
    assert run("check") == 0
    assert run("learning", "log", "더 했다") == 2
    assert "진행할 코칭이 없습니다" in capsys.readouterr().err


def written(note, note_id, day, mine="", topic="Outbox"):
    """전에 받은 코칭."""
    advice = "\n### 고른 이유\n\n이유\n\n### 할 일\n\n1. 하나\n\n### 끝나는 기준\n\n기준\n"
    path = note(note_id, day, folder="Notes/Coaching", source_id=f"coach:claude:{day}", title=f"코칭 {note_id}", mine=mine, references=f"- STUDIES [[{topic}]]")
    path.write_text(path.read_text() + advice)


@pytest.mark.parametrize(
    "first, second, expected",
    [
        ("", "", ["MISSED", "PROPOSED"]),
        ("- 2026-01-02 끝냄: 결과", "직접 적은 글", ["DONE", "STARTED"]),
        ("- 2026-01-02 건너뜀", "", ["SKIPPED", "PROPOSED"]),
        ("- 2026-01-02 진행: 늦게 시작", "", ["STARTED", "MISSED"]),
        ("", "- 2026-01-02 끝냄: 결과", ["MISSED", "DONE"]),
    ],
)
def test_status_follows_what_i_wrote(concepts, note, vault, first, second, expected):
    written(note, "k1", ago(20), first)
    written(note, "k2", ago(3), second)
    assert [c.status for c in coach.history(Vault(vault))] == expected


@pytest.fixture
def changed(note):
    """저장한 지 오래돼 AI와 같이 볼 수 있는 노트."""
    path = note("m1", ago(1), title="메모")
    os.utime(path, (path.stat().st_mtime - 3600,) * 2)


@pytest.fixture
def say(store, monkeypatch):
    """며칠 뒤의 첫 대화. 한 도구가 물으면 다른 도구는 묻지 않아야 한다."""
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")

    def send(days=0, tool="claude"):
        class Later(date):
            @classmethod
            def today(cls):
                return TODAY + timedelta(days)

        monkeypatch.setattr(chat, "date", Later)
        event = {"session_id": f"{tool}{days}", "cwd": "/work", "hook_event_name": "UserPromptSubmit", "prompt": "커밋해줘"}
        return chat.receive(store, tool, event) or ""

    return send


def test_asks_about_the_coaching_once_a_week_across_both_tools(concepts, note, changed, say):
    written(note, "k1", ago(6))
    assert "코칭" not in say(0)  # 바뀐 노트만 묻는다
    first = say(1, "codex")
    assert "'코칭 k1' 코칭(시작 전" in first and "record_coaching(note_id k1)" in first
    assert "바뀐 노트" not in first  # 하루에 하나만 묻는다
    assert say(1) == ""
    assert "바뀐 노트" in say(2) and "코칭 k1" not in say(7)
    assert "'코칭 k1' 코칭" in say(8)


@pytest.mark.parametrize("mine, ai", [("- 2026-01-02 끝냄: 결과", "external"), ("", "off")])
def test_does_not_ask_about_an_ended_or_hidden_coaching(concepts, note, say, vault, mine, ai):
    written(note, "k1", ago(9), mine)
    path = vault / "Notes/Coaching/n-k1.md"
    path.write_text(path.read_text().replace('ai: "external"', f'ai: "{ai}"'))
    assert "코칭" not in say()


@pytest.mark.parametrize("shape", ["\n\n{}", "\n\n---\n\n**{}**\n", '\n\n> "{}"', " {}"])
@pytest.mark.parametrize("gap", [" ", "\n"])
def test_the_coaching_question_is_not_recorded_as_an_answer(concepts, note, say, store, shape, gap):
    written(note, "k1", ago(9))
    asked = re.search(r"'코칭 k1' 코칭.*건너뛴다", say())[0]
    asked = re.sub(r" (?=\d\. )", gap, asked)
    answer = "it's the 'lag' of a **consumer group**"
    event = {"session_id": "claude0", "cwd": "/work", "hook_event_name": "Stop", "last_assistant_message": answer + shape.format(asked)}
    chat.receive(store, "claude", event)
    (file,) = chat.spool(store).glob("*.jsonl")
    assert [line.text for line in chat.read(file) if line.who == "ai"] == [answer]


def test_a_coaching_title_with_quotes_is_removed_whole():
    asked = "'\"lag\"과 'offset' 정리' 코칭(진행 중, 2026-12-28에 받음)을 어떻게 할까요? 1. 끝냈다 2. 계속한다 3. 건너뛴다"
    assert chat.without_question(f"답\n\n{asked}") == "답"


def test_asking_about_the_coaching_can_be_turned_off(concepts, note, changed, say, store):
    written(note, "k1", ago(9))
    (store.folder / "chat.json").write_text('{"coach": false}')
    assert "바뀐 노트" in say()


def test_a_late_answer_goes_to_the_coaching_that_was_asked(concepts, note, store, vault):
    written(note, "k1", ago(15))
    written(note, "k2", ago(1), topic="멱등성")
    coach.record(store, coach.DONE, "표로 정리했다", TODAY, "k1")
    assert [c.status for c in coach.history(Vault(vault))] == ["DONE", "PROPOSED"]
    with pytest.raises(coach.CoachError, match="이미 '끝냄'"):
        coach.record(store, coach.WORKED, "더 했다", TODAY, "k1")
    with pytest.raises(coach.CoachError, match="찾지 못했습니다"):
        coach.record(store, coach.DONE, "결과", TODAY, "없는-노트")


@pytest.mark.parametrize(
    "days, mine, picks",
    [(6, "- 2026-01-02 끝냄: 결과", 0), (7, "- 2026-01-02 끝냄: 결과", 1), (13, "", 0), (14, "", 1), (30, "- 2026-01-02 진행: 하는 중", 0)],
)
def test_a_new_pick_waits_a_week_and_for_the_current_one(goals, note, send, server, days, mine, picks):
    written(note, "k1", ago(days), mine, topic="멱등성")
    send()
    assert len(send.asked) == picks
    if picks:
        assert json.loads(send.asked[0])["지난 코칭"] == [{"주제": "멱등성", "결과": "끝냄" if mine else "시작 전", "받은 날": ago(days)}]
        assert server.received[-1]["coachings"][-1]["topic"] == "Outbox"


@pytest.mark.parametrize("answer", [SummaryError("사용 한도"), {**ANSWER, "topic": "DDD"}, {**ANSWER, "steps": []}, {"topic": "Outbox"}])
def test_a_failed_pick_still_sends_and_is_not_repeated_at_once(goals, send, store, server, vault, answer, monkeypatch):
    assert send(answer=answer)[0].startswith("추천을 고르지 못함")
    assert len(server.received) == 1 and not (vault / "Notes/Coaching").exists()
    send(answer=answer)
    assert send.asked == []
    state = State(store)
    before = (datetime.now().astimezone() - timedelta(hours=7)).isoformat()
    state.save_learning("coach", {"tried_at": before})
    state.close()
    send()
    assert len(send.asked) == 1 and server.received[-1]["coachings"]


def test_only_the_latest_result_is_sent_after_the_server_comes_back(goals, note, send, server, run, capsys):
    server.error = "서버에 연결하지 못했습니다"
    for number in range(2):
        note(f"o{number}", ago(number), title="Outbox")
        with pytest.raises(ServerError):
            send(pick=False)
    assert run("learning", "status", "--server", server.url) == 1
    assert "연결하지 못했습니다" in capsys.readouterr().out
    server.error = None
    send(pick=False)
    assert [len(s["records"]) for s in server.received] == [2]
    assert run("learning", "status", "--server", server.url) == 1  # 목표 목록에 등록하지 않은 이름이 있다
    assert "보내지 못함" not in capsys.readouterr().out


def test_unchanged_results_are_sent_once_a_day(goals, send, server, monkeypatch):
    send(pick=False)
    assert send(pick=False) == []

    class Tomorrow(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=1)

    monkeypatch.setattr(learning, "datetime", Tomorrow)
    assert len(send(pick=False)) == 1
    assert len(send(pick=False, always=True)) == 1


def test_sending_by_hand_does_not_use_ai(goals, run, monkeypatch, server):
    monkeypatch.setattr("kgclient.cli._connect", lambda url: server)
    monkeypatch.setattr(coach, "_ask", lambda *args: pytest.fail("AI를 불렀다"))
    assert run("learning", "send") == 0
    assert server.received[0]["coachings"] == []


def test_note_without_a_date_uses_the_last_edit(concepts, put, store):
    path = put("Notes/Study/n-a1.md", note_text("a1", title="Outbox"))
    os.utime(path, (datetime(2026, 1, 2, 12).timestamp(),) * 2)
    assert collect(store).records[0].date == "2026-01-02"


def test_open_uses_a_link_from_the_server_only(run, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda link: opened.append(link) or True)
    monkeypatch.setenv("KG_TOKEN", "secret")
    for path, code in (("/login/ott?token=t", 0), ("//evil.example.com/", 2)):
        monkeypatch.setattr("kgclient.server.Server._request", lambda self, method, where, data=None: json.dumps({"path": path}).encode())
        assert run("learning", "open", "--server", "http://127.0.0.1:8080") == code
    assert opened == ["http://127.0.0.1:8080/login/ott?token=t"]
    assert "secret" not in capsys.readouterr().out
