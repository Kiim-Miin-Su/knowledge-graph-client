import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from kgclient.cli import main
from kgclient.pull import State, pull
from kgclient.rules import read, validate
from kgclient.server import CursorExpired, Incoming, Page, Server, ServerError
from kgclient.source import new_note, render
from kgclient.store import Store
from kgclient.vault import Vault

MEMO = Incoming("a1", 1, "notion:p1", "https://example.com/p1", "결제 취소", "READY에서 가능한가?", ("Dev",))
PATH = "Notes/Inbox/n-a1.md"


class FakeServer:
    url = "http://127.0.0.1:1"

    def __init__(self):
        self.pages = []
        self.cursors = []

    def add(self, *items):
        self.pages.append(items)

    def changes(self, after):
        self.cursors.append(after)
        start = int(after or 0)
        if start > len(self.pages):
            raise CursorExpired("다시 시작")
        items = self.pages[start] if start < len(self.pages) else ()
        end = min(start + 1, len(self.pages))
        return Page(list(items), str(end), end < len(self.pages))


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def store(vault, tmp_path):
    return Store(tmp_path / "state", vault.resolve())


@pytest.fixture
def sync(store, server):
    def run():
        state = State(store)
        try:
            return [outcome.action for outcome in pull(store, state, server)]
        finally:
            state.close()

    return run


def notes(vault):
    return [note.relative for note in Vault(vault).notes]


def edit(vault, before, after, path=PATH):
    file = vault / path
    text = file.read_text(encoding="utf-8")
    assert before in text
    file.write_text(text.replace(before, after, 1), encoding="utf-8")


def test_first_memo_becomes_one_valid_note(vault, server, sync):
    server.add(MEMO)
    assert sync() == ["새 노트"]
    assert sync() == []
    checked = Vault(vault)
    checked.check()
    assert [(n.relative, n.problems) for n in checked.notes] == [(PATH, [])]
    assert checked.notes[0].doc.props["source_id"] == "notion:p1"


def test_judgement_survives_when_the_memo_changes(vault, server, sync):
    server.add(MEMO)
    sync()
    edit(vault, "## 내 기록\n", "## 내 기록\n\nREADY까지만 허용한다.\n")
    edit(vault, "## 참조\n", "## 참조\n\n- [결정](https://example.com)\n")
    before = (vault / PATH).read_text(encoding="utf-8")
    server.add(replace(MEMO, revision=2, text="READY와 PAID에서 가능한가?"))
    assert sync() == ["갱신"]
    after = (vault / PATH).read_text(encoding="utf-8")
    assert after == before.replace("READY에서 가능한가?", "READY와 PAID에서 가능한가?")
    assert notes(vault) == [PATH]


def test_same_memo_received_again_changes_nothing(vault, server, sync):
    server.add(MEMO)
    server.add(replace(MEMO, revision=2, domains=("Dev", "CS")))
    assert sync() == ["새 노트", "그대로"]


def test_edited_source_is_held_with_both_versions(vault, server, sync, store):
    server.add(MEMO)
    sync()
    edit(vault, "READY에서", "내가 고친 READY에서")
    mine = (vault / PATH).read_bytes()
    server.add(replace(MEMO, revision=2, text="폰에서 고친 글"))
    assert sync() == ["보류"]
    assert (vault / PATH).read_bytes() == mine
    state = State(store)
    assert [item.text for item, _ in state.held()] == ["폰에서 고친 글"]
    state.close()


def test_held_change_can_be_taken_or_dropped(vault, server, sync, tmp_path, capsys):
    server.add(MEMO)
    sync()
    edit(vault, "READY에서", "내가 고친 READY에서")
    edit(vault, "## 내 기록\n", "## 내 기록\n\n내 판단\n")
    server.add(replace(MEMO, revision=2, text="폰에서 고친 글"))
    sync()
    command = ["--vault", str(vault), "--state", str(tmp_path / "state"), "held"]
    assert main(command) == 0
    assert "폰에서 고친 글" in capsys.readouterr().out
    assert main([*command, "--take", "a1"]) == 0
    text = (vault / PATH).read_text(encoding="utf-8")
    assert "폰에서 고친 글" in text and "내 판단" in text and "내가 고친" not in text
    assert main([*command, "--drop", "a1"]) == 2

    server.add(replace(MEMO, revision=3, text="다시 자동으로 반영"))
    assert sync() == ["갱신"]


def test_note_deleted_on_mac_is_not_recreated(vault, server, sync):
    server.add(MEMO)
    sync()
    (vault / PATH).unlink()
    server.add(replace(MEMO, revision=2, text="고침"))
    assert sync() == ["보류"]
    assert notes(vault) == []


def test_excluded_note_is_not_updated(vault, server, sync):
    server.add(MEMO)
    sync()
    path = vault / PATH
    edit(vault, 'ai: "external"\n', 'ai: "external"\nsync: false\n')
    before = path.read_bytes()
    server.add(replace(MEMO, revision=2, text="고침"))
    assert sync() == ["보류"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("moved", ["Notes/Study/n-a1.md", "Notes/Study/결제 취소.md"])
def test_moved_note_is_updated_in_place(vault, server, sync, moved):
    server.add(MEMO)
    sync()
    (vault / PATH).rename(vault / moved)
    server.add(replace(MEMO, revision=2, text="고침"))
    assert sync() == ["갱신"]
    assert notes(vault) == [moved]


def test_unreadable_note_does_not_create_a_second_file(vault, server, sync):
    server.add(MEMO)
    sync()
    edit(vault, "type: record\n", "type: [\n")
    server.add(replace(MEMO, revision=2, text="고침"))
    assert sync() == ["보류"]
    assert notes(vault) == [PATH]


def test_title_follows_the_phone_until_edited_on_mac(vault, server, sync):
    server.add(MEMO)
    sync()
    server.add(replace(MEMO, revision=2, title="결제 취소 조건"))
    assert sync() == ["갱신"]
    assert "# 결제 취소 조건\n" in (vault / PATH).read_text(encoding="utf-8")
    edit(vault, "# 결제 취소 조건\n", "# 내가 붙인 제목\n")
    server.add(replace(MEMO, revision=3, title="폰 제목", text="고침"))
    assert sync() == ["갱신"]
    text = (vault / PATH).read_text(encoding="utf-8")
    assert "# 내가 붙인 제목\n" in text and "고침" in text


def test_restart_from_the_beginning_after_server_reset(vault, server, sync):
    for revision in (1, 2, 3):
        server.add(replace(MEMO, revision=revision, text=f"{revision}판"))
    sync()
    server.pages = [(replace(MEMO, revision=1, text="3판"),)]
    assert sync() == ["그대로"]
    assert server.cursors[-2:] == ["3", None]
    assert notes(vault) == [PATH]


def test_deleted_note_stays_deleted_after_server_reset(vault, server, sync):
    server.add(MEMO)
    server.add()
    sync()
    (vault / PATH).unlink()
    server.pages = [(MEMO,)]
    assert sync() == ["그대로"]
    assert notes(vault) == []


def test_interrupted_run_is_repeated_without_duplicates(vault, server, sync, store):
    server.add(MEMO)
    store.create(PATH, new_note(MEMO))  # 파일을 쓴 직후 꺼져서 기록이 남지 않은 상태
    assert sync() == ["그대로"]
    server.add(replace(MEMO, revision=2, text="고침"))
    assert sync() == ["갱신"]


def test_crlf_and_other_bytes_are_kept(vault, server, sync):
    server.add(MEMO)
    sync()
    path = vault / PATH
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n") + "끝\u2028줄".encode())
    server.add(replace(MEMO, revision=2, text="첫 줄\n둘째 줄"))
    assert sync() == ["갱신"]
    text = path.read_bytes().decode()
    assert "첫 줄\r\n둘째 줄\r\n" in text and text.endswith("끝\u2028줄")
    assert text.count("\n") == text.count("\r\n")


def test_notion_text_cannot_break_the_note():
    body = "# 큰 제목\n<p />\n## 내 기록\n가짜 구역\n\n```\n<p />\n# 주석\n```\n<p />"
    item = replace(MEMO, title="  {{title}}\n둘째 줄 ", text=body, domains=('따"옴표', "a: b"))
    doc = read(new_note(item))
    assert validate(doc) == []
    assert doc.props["domains"] == ['따"옴표', "a: b"]
    assert render(item)[:3] == ["### 큰 제목", "", "#### 내 기록"]
    assert "<p />" in render(item)


@pytest.mark.parametrize("change", [{"noteId": "../../x"}, {"noteId": 1}, {"text": None}, {"revision": True}, {"recordType": 1}])
def test_unexpected_server_values_are_rejected(change):
    value = {
        "noteId": "a1", "revision": 1, "sourceId": "s", "sourceUrl": "", "title": "", "text": "", "domains": [],
    }  # fmt: skip
    assert Incoming.parse(value).record_type == ""  # 기록 유형을 모르는 예전 서버
    with pytest.raises(ServerError):
        Incoming.parse({**value, **change})


def test_token_is_only_sent_over_https_or_loopback():
    with pytest.raises(ServerError):
        Server("http://example.com", "token")
    Server("https://example.com", "token")
    Server("http://127.0.0.1:8080", "token")


@pytest.fixture
def http():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers["Authorization"]))
            status = 200 if "after" not in self.path else 302 if "move" in self.path else 410
            self.send_response(status)
            self.send_header("Location", "/stolen")
            self.end_headers()
            self.wfile.write(json.dumps({"items": [], "nextCursor": "e.0", "hasMore": False}).encode())

        def do_PUT(self):
            seen.append((self.path, self.headers["Authorization"], self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(400)
            self.end_headers()
            self.wfile.write(json.dumps({"detail": "topics가 없습니다"}).encode())

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Server(f"http://127.0.0.1:{httpd.server_port}/", "secret"), seen
    httpd.shutdown()
    httpd.server_close()


def test_http_contract(http):
    server, seen = http
    assert server.changes(None) == Page([], "e.0", False)
    with pytest.raises(CursorExpired):
        server.changes("old+/1")
    with pytest.raises(ServerError):
        server.changes("move")
    assert seen[0] == ("/api/v1/sync/changes", "Bearer secret")
    assert seen[1][0].endswith("?after=old%2B%2F1")
    assert len(seen) == 3


def test_refused_learning_result_shows_the_reason(http):
    server, seen = http
    with pytest.raises(ServerError, match="HTTP 400.*topics가 없습니다"):
        server.send_learning({"topics": "개념"})
    assert seen == [("/api/v1/learning/snapshot", "Bearer secret", '{"topics": "개념"}'.encode())]


def test_unreachable_server_changes_nothing(vault, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KG_TOKEN", "token")
    command = ["--vault", str(vault), "--state", str(tmp_path / "state"), "pull", "--server", "http://127.0.0.1:1"]
    assert main(command) == 2
    assert "연결하지 못했습니다" in capsys.readouterr().err
    assert notes(vault) == []


TEMPLATE = "### 무엇인가\n\n{answer}\n\n### 왜 남기나\n\n<p />\n\n### 직접 확인한 것은\n\n<p />\n\n### 다음에 볼 것은\n\n<p />"


def test_unanswered_template_headings_are_left_out():
    item = replace(MEMO, text=TEMPLATE.format(answer="READY에서 가능한가?"), source_url="")
    assert render(item) == ["### 무엇인가", "", "READY에서 가능한가?"]
    # 서버는 출처 링크를 본문 끝에 붙인다. 비어 있는 마지막 칸의 답이 아니다.
    assert render(replace(item, text=item.text + "\n\nhttps://example.com/a"))[-1:] == ["https://example.com/a"]
    assert "### 다음에 볼 것은" not in render(replace(item, text=item.text + "\n\nhttps://example.com/a"))


def test_unanswered_checkboxes_of_the_template_are_left_out():
    text = "### 오늘의 질문\n\nREADY에서 가능한가?\n\n### 직접 해 본 것과 결과\n\n<p />\n\n### 다음에 확인할 문제\n\n- [ ]"
    assert render(replace(MEMO, text=text, source_url="")) == ["### 오늘의 질문", "", "READY에서 가능한가?"]
    assert render(replace(MEMO, text=text + " 취소 API 보기", source_url=""))[-3:] == ["### 다음에 확인할 문제", "", "- [ ] 취소 API 보기"]
    mine = "### 내가 만든 목록\n\n- [ ]"
    assert render(replace(MEMO, text=mine, source_url="")) == mine.split("\n")


def test_my_own_empty_headings_and_code_are_kept():
    text = "## 재고 복원\n\n## 왜 남기나\n\n### 세부\n답\n\n```\n## 왜 그랬나\n```\n\n## 왜 그랬나\n"
    kept = "\n".join(render(replace(MEMO, text=text, source_url="")))
    assert "### 재고 복원" in kept
    assert "### 왜 남기나\n\n#### 세부\n답" in kept
    assert kept.endswith("```\n## 왜 그랬나\n```")


def test_untitled_template_memo_is_named_after_the_answer():
    assert read(new_note(replace(MEMO, title="", text=TEMPLATE.format(answer="재고를 되돌렸다")))).title == "재고를 되돌렸다"
    assert read(new_note(replace(MEMO, title="", text=TEMPLATE.format(answer="<p />")))).title == "제목 미정"


def test_note_received_before_the_headings_were_left_out_is_still_updated(vault, server, sync, monkeypatch):
    item = replace(MEMO, text=TEMPLATE.format(answer="처음 답"))
    with monkeypatch.context() as patch:
        patch.setattr("kgclient.source.TEMPLATE_HEADINGS", frozenset())
        server.add(item)
        sync()
    assert "### 왜 남기나" in (vault / PATH).read_text(encoding="utf-8")
    server.add(replace(item, revision=2, text=TEMPLATE.format(answer="고친 답")))
    assert sync() == ["갱신"]
    text = (vault / PATH).read_text(encoding="utf-8")
    assert "고친 답" in text and "### 왜 남기나" not in text


@pytest.fixture
def form(vault):
    """Vault에 둔 학습 양식."""
    text = "### 오늘의 질문\n\n> [!question] 무엇이 궁금했나\n> \n"
    (vault / "templates").mkdir()
    (vault / "templates/study.md").write_text(
        f"---\ntype: record\nkind: study\n---\n# {{{{title}}}}\n\n## 원문\n\n## 내 기록\n\n{text}\n## 참조\n\n## AI 제안\n", encoding="utf-8"
    )
    return text


def test_a_new_note_comes_with_the_form_of_its_kind(vault, server, sync, form):
    server.add(replace(MEMO, record_type="학습"), replace(MEMO, note_id="a2", source_id="notion:p2"))
    assert sync() == ["새 노트", "새 노트"]
    assert f"## 내 기록\n\n{form}\n## 참조" in (vault / PATH).read_text(encoding="utf-8")
    assert "## 내 기록\n\n## 참조" in (vault / "Notes/Inbox/n-a2.md").read_text(encoding="utf-8")  # 종류를 고르지 않은 메모
    edit(vault, "> \n", "> READY에서 취소할 수 있는가\n")
    server.add(replace(MEMO, record_type="학습", revision=2, text="READY와 PAID에서 가능한가?"))
    assert sync() == ["갱신"]
    text = (vault / PATH).read_text(encoding="utf-8")
    assert "> READY에서 취소할 수 있는가\n" in text and "READY와 PAID에서 가능한가?" in text
    checked = Vault(vault)
    checked.check()
    assert [note.problems for note in checked.notes] == [[], []]


def test_a_memo_answered_in_a_notion_template_gets_no_second_form(vault, server, sync, form):
    answered = "### 오늘의 질문\n\n컨슈머가 늘면 파티션은 어떻게 나뉘나\n\n### 내가 이해한 내용\n\n<p />"
    not_yet = "### 오늘의 질문\n\n<p />\n\n### 내가 이해한 내용\n\n<p />"
    study = replace(MEMO, record_type="학습")
    later = [replace(study, note_id=name, source_id=f"notion:{name}", text=not_yet) for name in ("a2", "a3")]
    server.add(replace(study, text=answered), *later)
    assert sync() == ["새 노트"] * 3
    text = lambda name: (vault / f"Notes/Inbox/n-{name}.md").read_text(encoding="utf-8")  # noqa: E731
    assert "## 내 기록\n\n## 참조" in text("a1")  # 답이 이미 원문에 양식대로 있다
    assert f"## 내 기록\n\n{form}\n## 참조" in text("a2")  # 아직 답을 적지 않았다
    edit(vault, "> \n", "> Mac에서 적은 답\n", "Notes/Inbox/n-a3.md")
    server.add(*(replace(memo, revision=2, text=answered) for memo in later))
    assert sync() == ["갱신", "갱신"]
    assert "## 내 기록\n\n## 참조" in text("a2")  # 폰에서 답을 적어 오면 먼저 넣은 빈 양식을 걷는다
    assert f"## 내 기록\n\n{form}\n## 참조".replace("> \n", "> Mac에서 적은 답\n") in text("a3")
    checked = Vault(vault)
    checked.check()
    assert [note.problems for note in checked.notes] == [[], [], []]


@pytest.mark.parametrize(
    "record_type, kind",
    [("학습", "study"), ("설계 결정", "decision"), ("문제 해결", "troubleshooting"), ("", "capture"), ("새 유형", "capture")],
)
def test_record_type_becomes_the_kind(record_type, kind):
    doc = read(new_note(replace(MEMO, record_type=record_type)))
    assert (doc.props["type"], doc.props["kind"]) == ("record", kind)


def test_kind_is_not_changed_after_the_first_time(vault, server, sync):
    server.add(MEMO)
    sync()
    server.add(replace(MEMO, revision=2, record_type="학습"))
    assert sync() == ["그대로"]
    assert "kind: capture\n" in (vault / PATH).read_text(encoding="utf-8")
