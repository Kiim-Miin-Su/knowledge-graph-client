import io
import json

import pytest
from conftest import note_text

from kgclient.cli import main
from kgclient.concept import Registry
from kgclient.propose import Link, NewConcept, ProposeError, parse, propose
from kgclient.rules import read
from kgclient.store import Store
from kgclient.vault import Vault

NOTE = "Sync/Study/n-memo.md"
MEMO = "주문 실패 때 재고를 되돌렸다.\n결제는 `PAID`에서만 취소한다."


@pytest.fixture
def store(vault, tmp_path):
    return Store(tmp_path / "state", vault.resolve())


def concept(note_id, title, ai="external", **kwargs):
    return note_text(note_id, title=title, type_="knowledge", kind="concept", ai=ai, **kwargs)


@pytest.fixture
def notes(vault, put, store):
    put(NOTE, note_text("memo", source=MEMO, mine="### 오늘의 질문\n왜 순서를 지키나", ai="external"))
    put("Sync/Concepts/n-k1.md", concept("k1", "보상 트랜잭션", aliases="[Compensating Transaction]"))
    put("Sync/Concepts/n-k2.md", concept("k2", "하이브리드 검색").replace("[Dev]", "[AI]"))
    put("Sync/Concepts/n-off.md", concept("off", "숨긴 개념", ai="off"))
    put("Local/n-local.md", concept("local", "로컬 개념"))
    main(["--vault", str(vault), "--state", str(store.folder), "concept", "register", "--apply"])
    put("Sync/Concepts/n-hand.md", concept("hand", "직접 만든 개념"))


@pytest.fixture
def send(notes, store):
    def call(*items, note_id="memo"):
        links = [item for item in items if isinstance(item, Link)]
        names = [item for item in items if isinstance(item, NewConcept)]
        with Registry(store, write=True) as registry:
            return [(r.action, r.detail) for r in propose(store, registry, note_id, links, names)]

    return call


def section(vault, name, path=NOTE):
    text = (vault / path).read_text(encoding="utf-8")
    return [line for line in text.split(f"## {name}\n")[1].split("\n## ")[0].split("\n") if line]


def test_each_proposal_goes_to_its_place(vault, send):
    before = (vault / NOTE).read_text(encoding="utf-8")
    results = send(
        Link("RELATED_TO", "k1", "재고를 되돌렸다"),
        Link("RELATED_TO", "k2", "재고를 되돌렸다"),
        Link("APPLIES", "k1", "주문 실패 때 재고를 되돌렸다. 결제는"),
        NewConcept("재고 복원", "`PAID`에서만", "k1"),
    )
    assert [action for action, _ in results] == ["자동 반영", "제안", "제안", "제안"]
    assert section(vault, "참조") == ['- RELATED_TO [[n-k1|보상 트랜잭션]] · 자동 · 근거: "재고를 되돌렸다"']
    assert section(vault, "AI 제안") == [
        '- RELATED_TO [[n-k2|하이브리드 검색]] · 근거: "재고를 되돌렸다"',
        '- APPLIES [[n-k1|보상 트랜잭션]] · 근거: "주문 실패 때 재고를 되돌렸다. 결제는"',
        '- 새 개념 후보: 재고 복원 · 근거: "`PAID`에서만" · 비슷한 개념: [[n-k1|보상 트랜잭션]]',
    ]
    after = (vault / NOTE).read_text(encoding="utf-8")
    assert after.split("## 참조")[0] == before.split("## 참조")[0]
    checked = Vault(vault)
    checked.check()
    note = next(n for n in checked.notes if n.id == "memo")
    assert note.problems == []
    assert [(name, target.id) for name, target in checked.related(note)] == [("RELATED_TO", "k1")]


@pytest.mark.parametrize(
    "item, reason",
    [
        (Link("USES", "k1", "재고를"), "관계 사전에 없는"),
        (Link("APPLIES", "none", "재고를"), "찾지 못했습니다"),
        (Link("APPLIES", "off", "재고를"), "찾지 못했습니다"),
        (Link("APPLIES", "local", "재고를"), "Local"),
        (Link("APPLIES", "hand", "재고를"), "미등록 개념"),
        (Link("RELATED_TO", "memo", "재고를"), "자기 자신"),
        (Link("SUPERSEDES", "k1", "재고를"), "decision여야"),
        (Link("APPLIES", "k1", "재고를 복원했다"), "그대로 있지 않습니다"),
        (Link("APPLIES", "k1", "오늘의 질문"), "그대로 있지 않습니다"),
        (Link("APPLIES", "k1", "`PAID"), "코드 기호"),
        (Link("APPLIES", "k1"), "2자 이상"),
        (NewConcept("compensating-transaction", "재고를"), "이미 있는 개념입니다"),
        (NewConcept("직접만든개념", "재고를"), "미등록"),
        (NewConcept("재고 [복원]", "재고를"), "기호"),
        (NewConcept("재고 복원", "재고를", "none"), "similar_to"),
    ],
)
def test_wrong_proposal_is_held_without_touching_the_note(vault, send, item, reason):
    before = (vault / NOTE).read_bytes()
    ((action, detail),) = send(item)
    assert action == "보류" and reason in detail
    assert (vault / NOTE).read_bytes() == before


def test_hidden_and_missing_targets_get_the_same_answer(send):
    assert send(Link("APPLIES", "off", "재고를")) == send(Link("APPLIES", "none", "재고를"))


@pytest.mark.parametrize("note_id", ["none", "off"])
def test_hidden_and_missing_notes_get_the_same_answer(send, note_id):
    with pytest.raises(ProposeError, match="찾지 못했습니다"):
        send(Link("APPLIES", "k1", "재고를"), note_id=note_id)


def test_repeating_changes_nothing_and_adopted_link_is_not_proposed_again(vault, send):
    items = (Link("APPLIES", "k1", "재고를 되돌렸다"), NewConcept("재고 복원", "재고를 되돌렸다"))
    send(*items)
    path = vault / NOTE
    first = path.read_bytes()
    assert [action for action, _ in send(*items)] == ["그대로", "그대로"]
    assert path.read_bytes() == first
    line = section(vault, "AI 제안")[0]
    text = path.read_text(encoding="utf-8").replace(line + "\n", "").replace("## 참조\n", f"## 참조\n{line}\n")
    path.write_text(text, encoding="utf-8")
    assert send(items[0]) == [("그대로", "이미 있는 연결입니다")]


def test_deleted_proposal_does_not_come_back_with_the_same_reason(vault, send):
    items = (Link("APPLIES", "k1", "재고를 되돌렸다"), NewConcept("재고 복원", "재고를 되돌렸다"))
    before = (vault / NOTE).read_bytes()
    send(*items)
    (vault / NOTE).write_bytes(before)
    shorter = (Link("APPLIES", "k1", "재고를"), NewConcept("재고복원", "주문 실패 때 재고를 되돌렸다"))
    assert {action for action, _ in send(*items, *shorter)} == {"보류"}
    assert (vault / NOTE).read_bytes() == before
    assert send(Link("APPLIES", "k1", "왜 순서를 지키나"))[0][0] == "제안"


def test_parent_is_proposed_without_evidence_and_only_once(vault, send):
    child = "Sync/Concepts/n-k1.md"
    ((action, _), (second, reason)) = send(Link("PART_OF", "k2"), Link("PART_OF", "k2"), note_id="k1")
    assert (action, second) == ("제안", "그대로")
    assert section(vault, "AI 제안", child) == ["- PART_OF [[n-k2|하이브리드 검색]]"]
    text = (vault / child).read_text(encoding="utf-8")
    (vault / child).write_text(text.replace("## 참조\n", "## 참조\n- PART_OF [[n-k2|하이브리드 검색]]\n"), encoding="utf-8")
    ((action, reason),) = send(Link("PART_OF", "k1"), note_id="k2")
    assert action == "보류"  # 구조가 바뀐 k1은 다시 등록하기 전까지 고를 수 없다
    assert "바뀜" in reason


def test_related_to_is_the_same_link_from_either_side(vault, send):
    assert send(Link("RELATED_TO", "k1", "재고를"))[0][0] == "자동 반영"
    assert send(Link("RELATED_TO", "memo", "재고를"), note_id="k1") == [("그대로", "이미 있는 연결입니다")]


def test_lines_go_before_sub_headings_and_keep_other_bytes(vault, put, send):
    text = note_text("memo", source=MEMO, ai="external").replace("## AI 제안\n", "## AI 제안\n\n### AI가 설명한 것\n글")
    put(NOTE, text.replace("\n", "\r\n"))
    send(Link("APPLIES", "k1", "재고를"), Link("RELATED_TO", "k1", "재고를"))
    after = (vault / NOTE).read_bytes().decode()
    assert after.count("\n") == after.count("\r\n")
    assert '## AI 제안\r\n\r\n- APPLIES [[n-k1|보상 트랜잭션]] · 근거: "재고를"\r\n\r\n### AI가 설명한 것\r\n글' in after
    kept = [line for line in after.split("\r\n") if "[[n-k1|" not in line and line]
    assert kept == [line for line in text.split("\n") if line]


def test_note_can_be_restored(vault, send, store):
    before = (vault / NOTE).read_bytes()
    send(Link("APPLIES", "k1", "재고를"))
    store.restore(NOTE)
    assert (vault / NOTE).read_bytes() == before


def test_command_reads_json(vault, notes, store, monkeypatch, capsys):
    command = ["--vault", str(vault), "--state", str(store.folder), "propose"]
    value = {"note_id": "memo", "links": [{"relation": "APPLIES", "target_id": "k1", "evidence": "재고를"}]}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(value)))
    assert main(command) == 0
    assert "제안 APPLIES 보상 트랜잭션" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))
    assert main(command) == 2


@pytest.mark.parametrize(
    "value", [None, {}, {"note_id": 1}, {"note_id": "a", "links": [{"to": "b"}]}, {"note_id": "a", "links": ["b"]}, {"note_id": "a", "x": 1}]
)
def test_malformed_request_is_rejected(value):
    with pytest.raises(ProposeError):
        parse(value)


def test_written_note_is_still_readable(vault, send):
    send(Link("RELATED_TO", "k1", "재고를"))
    assert read((vault / NOTE).read_bytes()).problems == []
