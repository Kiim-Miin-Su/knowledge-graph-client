import json
import os
import sys
import time

import pytest
from conftest import note_text

pytest.importorskip("mcp", reason="AI 앱 연결은 선택 설치다")

import anyio  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402

from kgclient.cli import main  # noqa: E402
from kgclient.mcp_server import build  # noqa: E402
from kgclient.store import Store  # noqa: E402


@pytest.fixture
def notes(put):
    def write(note_id, title, ai="external", folder="Notes/Study", source="READY에서만 된다"):
        text = note_text(note_id, title=title, source=source).replace('ai: "off"', f'ai: "{ai}"')
        return put(f"{folder}/n-{note_id}.md", text)

    write("a", "결제 취소")
    write("hidden", "결제 비밀", ai="off")
    write("local", "결제 로컬", ai="off", folder="Notes/Study")
    write("mine", "정산 순서", folder="Notes/Study")
    return write


def call(target, *requests):
    async def run():
        async with Client(target) as client:
            tools = (await client.list_tools()).tools
            return tools, [await client.call_tool(name, arguments) for name, arguments in requests]

    return anyio.run(run)


def test_ai_app_can_search_and_read_allowed_notes(notes, vault, tmp_path):
    server = build(Store(tmp_path / "state", vault.resolve()))
    tools, (found, note, mine) = call(
        server,
        ("search_local", {"query": "결제를 취소하려면"}),
        ("get_local_note", {"note_id": "a"}),
        ("get_local_note", {"note_id": "mine"}),
    )
    assert {tool.name for tool in tools if tool.annotations.read_only_hint} == {
        "search_local", "get_local_note", "list_concepts", "review_notes", "get_coaching",
    }  # fmt: skip
    # 켜지 않으면 노트를 바꾸는 도구는 둘이고, 속성을 바꾸거나 옮기는 것만 앱이 실행 전에 묻도록 알린다
    changing = {tool.name: tool.annotations.destructive_hint for tool in tools if not tool.annotations.read_only_hint}
    assert changing == {"apply_review": True, "record_coaching": False}
    assert [tool.name for tool in tools if (tool.meta or {}).get("anthropic/requiresUserInteraction") is True] == ["apply_review"]
    results = found.structured_content["results"]
    assert [result["note_id"] for result in results] == ["a"]
    assert results[0]["passages"][0]["text"] == "READY에서만 된다"
    assert note.structured_content["markdown"].startswith("---\n")
    assert mine.structured_content["path"] == "Notes/Study/n-mine.md"


def test_hidden_and_missing_notes_look_the_same(notes, vault, tmp_path):
    server = build(Store(tmp_path / "state", vault.resolve()))
    ids = ("hidden", "local", "없는-노트", "../../etc/passwd")
    _, answers = call(server, *(("get_local_note", {"note_id": note_id}) for note_id in ids))
    assert all(answer.is_error for answer in answers)
    assert len({answer.content[0].text for answer in answers}) == 1


def test_ai_app_can_propose_only_when_allowed(notes, put, vault, tmp_path):
    put("Notes/n-k1.md", note_text("k1", title="보상 트랜잭션", type_="knowledge", kind="concept", ai="external"))
    put("Notes/n-k2.md", note_text("k2", title="숨긴 개념", type_="knowledge", kind="concept"))
    state = tmp_path / "state"
    server = build(Store(state, vault.resolve()), propose=True)
    link = {"relation": "APPLIES", "target_id": "k1", "evidence": "READY에서만"}
    tools, (listed, held, hidden) = call(
        server,
        ("list_concepts", {}),
        ("propose_links", {"note_id": "a", "links": [link]}),
        ("propose_links", {"note_id": "hidden", "links": [link]}),
    )
    assert "propose_links" in [tool.name for tool in tools if not tool.annotations.read_only_hint]
    assert [item["id"] for item in listed.structured_content["waiting"]] == ["k1"]
    assert held.structured_content["results"][0]["action"] == "보류"
    assert hidden.is_error

    main(["--vault", str(vault), "--state", str(state), "concept", "register", "k1", "--apply"])
    _, (listed, done) = call(server, ("list_concepts", {}), ("propose_links", {"note_id": "a", "links": [link]}))
    assert [item["id"] for item in listed.structured_content["concepts"]] == ["k1"]
    assert done.structured_content["results"][0]["action"] == "제안"
    assert "- APPLIES [[n-k1|보상 트랜잭션]]" in (vault / "Notes/Study/n-a.md").read_text(encoding="utf-8")


def test_ai_app_applies_only_what_the_user_picked(notes, put, vault, tmp_path):
    put("templates/domains.md", "- Dev\n- AI\n")
    put("Notes/Inbox/n-memo.md", note_text("memo", title="결제 재시도", kind="capture", source="재고를 되돌렸다", ai="external"))
    for path in vault.rglob("*.md"):
        os.utime(path, (time.time() - 3600,) * 2)
    server = build(Store(tmp_path / "state", vault.resolve()))
    _, (found,) = call(server, ("review_notes", {}))
    assert "비밀" not in json.dumps(found.structured_content, ensure_ascii=False)
    memo = next(note for note in found.structured_content["notes"] if note["note_id"] == "memo")
    link = {"relation": "RELATED_TO", "target_id": "a", "target_title": "결제 취소", "evidence": "재고를 되돌렸다"}
    asked = {"note_id": "memo", "title": "결제 재시도", "version": memo["version"], "accept": {"kind": "study", "links": [link], "move": True}}
    wrong = {**asked, "accept": {"links": [{**link, "target_title": "다른 노트"}]}}
    _, (refused, done, late, rest) = call(
        server, ("apply_review", wrong), ("apply_review", asked), ("apply_review", asked), ("review_notes", {"skip": ["a"]})
    )
    assert refused.is_error and late.is_error  # 제목이 다르거나, 읽은 뒤에 바뀐 노트
    answer = done.structured_content
    assert [result["action"] for result in answer["results"]] == ["반영"] * 3 and answer["finished"]
    assert answer["undo"] == "kg restore 'Notes/Study/n-memo.md'"
    assert [note["note_id"] for note in rest.structured_content["notes"]] == ["mine"]


def test_ai_app_records_only_the_answer_about_a_visible_coaching(put, vault, tmp_path):
    def coaching(note_id, ai):
        advice = "\n### 고른 이유\n\n이유\n\n### 할 일\n\n1. 하나\n2. 둘\n\n### 끝나는 기준\n\n기준\n"
        text = note_text(note_id, title=f"코칭 {note_id}").replace('ai: "off"', f'ai: "{ai}"\ncreated_on: "2026-01-02"\nsource_id: "coach:claude:2026-01-02"')
        return put(f"Notes/Coaching/n-{note_id}.md", text + advice)

    path = coaching("k1", "external")
    server = build(Store(tmp_path / "state", vault.resolve()))
    answer = {"note_id": "k1", "result": "끝냄", "text": "두 결과를\n비교했다"}
    _, (found, wrong, done, again, after) = call(
        server,
        ("get_coaching", {}),
        ("record_coaching", {**answer, "result": "완료"}),
        ("record_coaching", answer),
        ("record_coaching", answer),
        ("get_coaching", {}),
    )
    assert found.structured_content["coaching"] == {
        "note_id": "k1", "title": "코칭 k1", "status": "시작 전", "picked_on": "2026-01-02",
        "why": "이유", "steps": ["하나", "둘"], "done_when": "기준", "log": [],
    }  # fmt: skip
    assert wrong.is_error and not done.is_error and again.is_error
    assert path.read_text().count("끝냄: 두 결과를 비교했다\n") == 1
    assert after.structured_content == {"coaching": None}

    hidden = coaching("k2", "off")
    before = hidden.read_text()
    _, (found, refused) = call(server, ("get_coaching", {}), ("record_coaching", {**answer, "note_id": "k2"}))
    assert found.structured_content == {"coaching": None} and refused.is_error
    assert hidden.read_text() == before


def test_real_process_speaks_only_the_protocol(notes, vault, tmp_path):
    command = StdioServerParameters(
        command=sys.executable,
        args=["-m", "kgclient", "--vault", str(vault), "--state", str(tmp_path / "state"), "mcp"],
        env={"PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
    )
    _, (found,) = call(command, ("search_local", {"query": "결제"}))
    assert not found.is_error
    assert "비밀" not in json.dumps(found.structured_content, ensure_ascii=False)
    assert "로컬" not in json.dumps(found.structured_content, ensure_ascii=False)
