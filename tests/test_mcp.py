import json
import os
import sys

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
    def write(note_id, title, ai="external", folder="Sync/Study", source="READY에서만 된다"):
        text = note_text(note_id, title=title, source=source).replace('ai: "off"', f'ai: "{ai}"')
        return put(f"{folder}/n-{note_id}.md", text)

    write("a", "결제 취소")
    write("hidden", "결제 비밀", ai="off")
    write("local", "결제 로컬", ai="off", folder="Local/Study")
    write("mine", "정산 순서", folder="Local/Study")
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
    assert {tool.name for tool in tools} == {"search_local", "get_local_note", "list_concepts"}  # 켜지 않으면 쓰기 도구가 없다
    assert all(tool.annotations.read_only_hint for tool in tools)
    results = found.structured_content["results"]
    assert [result["note_id"] for result in results] == ["a"]
    assert results[0]["passages"][0]["text"] == "READY에서만 된다"
    assert note.structured_content["markdown"].startswith("---\n")
    assert mine.structured_content["path"] == "Local/Study/n-mine.md"


def test_hidden_and_missing_notes_look_the_same(notes, vault, tmp_path):
    server = build(Store(tmp_path / "state", vault.resolve()))
    ids = ("hidden", "local", "없는-노트", "../../etc/passwd")
    _, answers = call(server, *(("get_local_note", {"note_id": note_id}) for note_id in ids))
    assert all(answer.is_error for answer in answers)
    assert len({answer.content[0].text for answer in answers}) == 1


def test_ai_app_can_propose_only_when_allowed(notes, put, vault, tmp_path):
    put("Sync/n-k1.md", note_text("k1", title="보상 트랜잭션", type_="knowledge", kind="concept", ai="external"))
    put("Sync/n-k2.md", note_text("k2", title="숨긴 개념", type_="knowledge", kind="concept"))
    state = tmp_path / "state"
    server = build(Store(state, vault.resolve()), propose=True)
    link = {"relation": "APPLIES", "target_id": "k1", "evidence": "READY에서만"}
    tools, (listed, held, hidden) = call(
        server,
        ("list_concepts", {}),
        ("propose_links", {"note_id": "a", "links": [link]}),
        ("propose_links", {"note_id": "hidden", "links": [link]}),
    )
    assert [tool.name for tool in tools if not tool.annotations.read_only_hint] == ["propose_links"]
    assert [item["id"] for item in listed.structured_content["waiting"]] == ["k1"]
    assert held.structured_content["results"][0]["action"] == "보류"
    assert hidden.is_error

    main(["--vault", str(vault), "--state", str(state), "concept", "register", "k1", "--apply"])
    _, (listed, done) = call(server, ("list_concepts", {}), ("propose_links", {"note_id": "a", "links": [link]}))
    assert [item["id"] for item in listed.structured_content["concepts"]] == ["k1"]
    assert done.structured_content["results"][0]["action"] == "제안"
    assert "- APPLIES [[n-k1|보상 트랜잭션]]" in (vault / "Sync/Study/n-a.md").read_text(encoding="utf-8")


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
