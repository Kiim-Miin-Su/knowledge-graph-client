import io
import os
import sys
import time

import pytest
from conftest import note_text

from kgclient import chat, review
from kgclient.cli import main
from kgclient.concept import Registry
from kgclient.propose import Link
from kgclient.propose import propose as propose_links
from kgclient.pull import State
from kgclient.review import Choice, Repair, ReviewError
from kgclient.rules import read, validate
from kgclient.store import Store, StoreError
from kgclient.vault import Vault, own_headings

MEMO = "Notes/Inbox/n-memo.md"
SOURCE = "주문 실패 때 재고를 되돌렸다.\n\n    들여쓴 코드  \n본문 링크 [[없는 노트]]"
MINE = "### 오늘의 질문\n왜 순서를 지키나\n### 내 말로 설명하면\n\n### 직접 해 본 것은\n시험했다"


@pytest.fixture
def store(vault, tmp_path):
    return Store(tmp_path / "state", vault.resolve())


@pytest.fixture
def old(put):
    """쓰는 중이 아닌 노트를 만든다."""

    def write(relative, text, minutes=11):
        path = put(relative, text)
        os.utime(path, (time.time() - minutes * 60,) * 2)
        return path

    return write


def memo(**changes):
    values = {"title": "결제 재시도", "kind": "capture", "source": SOURCE, "mine": MINE, "ai": "external", **changes}
    return note_text("memo", **values).replace("domains: [Dev]", "domains: []")


def concept(note_id, title, **changes):
    return note_text(note_id, title=title, type_="knowledge", kind="concept", **{"ai": "external", **changes})


@pytest.fixture
def notes(vault, old, store):
    old("templates/domains.md", "# 대분류\n\n- Dev\n- AI\n")
    old("Notes/Concepts/n-k1.md", concept("k1", "보상 트랜잭션"))
    old("Notes/Concepts/n-k2.md", concept("k2", "트랜잭션", source="여러 작업을 하나로 묶는다"))
    old("Notes/Concepts/n-off.md", concept("off", "숨긴 개념", ai="off"))
    old("Notes/Study/n-local.md", note_text("local", title="로컬 노트", ai="external", mine="적음"))
    main(["--vault", str(vault), "--state", str(store.folder), "concept", "register", "--apply"])
    main(["--vault", str(vault), "--state", str(store.folder), "review", "--done", "k1", "k2", "local"])
    old(MEMO, memo())


@pytest.fixture
def look(store):
    return lambda *skip: review.describe(store, list(skip))


@pytest.fixture
def pick(store, look):
    """AI가 읽은 판을 그대로 넘겨 반영한다."""

    def call(accept=Choice(), reject=Choice(), done=True, note_id="memo", **changes):  # noqa: B008
        note = Vault(store.vault).by_id[note_id][0]
        values = {"title": note.doc.title, "read_version": review.version(note.data), "titles": {}, **changes}
        return review.apply(store, note_id, values["title"], values["read_version"], accept, reject, done, values["titles"])

    return call


def missing(answer, number=0):
    return [item["what"] for item in answer["notes"][number]["missing"]]


def ids(answer):
    return [note["note_id"] for note in answer["notes"]]


def actions(applied):
    return [result.action for result in applied.results]


def run(vault, store, *args):
    return main(["--vault", str(vault), "--state", str(store.folder), *args])


# 1단계: 찾기


def test_finds_edits_made_while_nothing_was_running(notes, old, store, look, pick):
    assert ids(look()) == ["memo"]
    pick()
    assert ids(look()) == []
    old(MEMO, memo(mine=MINE + "\n한 줄 더"), minutes=60 * 24)
    assert ids(look()) == ["memo"]


@pytest.mark.parametrize(
    "before, after, found",
    [
        ("domains: []", "domains: [Dev]", False),
        ("## 참조\n", "## 참조\n- RELATED_TO [[n-k1]]", False),
        ("## AI 제안\n", "## AI 제안\n- STUDIES [[n-k1]]", False),
        ("# 결제 재시도", "# 결제 재시도 순서", True),
        ("재고를 되돌렸다", "재고를 먼저 되돌렸다", True),
        ("왜 순서를 지키나", "왜 순서를 지켜야 하나", True),
        ("### 직접 해 본 것은", "### 다음에 할 것은", True),
    ],
)
def test_only_my_words_count_as_a_change(notes, old, look, pick, before, after, found):
    pick()
    old(MEMO, memo().replace(before, after))
    assert ids(look()) == (["memo"] if found else [])


def test_a_form_nobody_filled_in_is_blank(notes, old, look):
    form = "### 오늘의 질문\n\n> [!question] 무엇이 궁금했나\n> \n\n### 다음에 확인할 문제\n\n- [ ] \n"
    old("templates/study.md", note_text("", title="{{title}}", mine=form))
    old(MEMO, memo(kind="study", mine=form))
    assert look()["notes"][0]["blank_sections"] == ["내 기록"]
    old(MEMO, memo(kind="study", mine=form.replace("> \n", "> 왜 순서를 지키나\n")))
    assert look()["notes"][0]["blank_sections"] == ["다음에 확인할 문제"]


def test_unreadable_kind_does_not_stop_the_review(notes, old, look):
    old(MEMO, memo().replace("kind: capture", "kind: [study, x]"))
    assert missing(look()) == ["broken"]


def test_note_being_written_waits(notes, old, look, capsys, vault, store):
    old(MEMO, memo(), minutes=9)
    assert ids(look()) == []
    run(vault, store, "review")
    assert "방금 고친 노트 1개" in capsys.readouterr().out


def test_tells_what_is_missing(notes, old, look):
    found = look()["notes"][0]
    assert [item["what"] for item in found["missing"]] == ["domains", "kind", "body_link", "move"]
    assert found["blank_sections"] == ["내 말로 설명하면"]
    old(MEMO, memo(kind="study", references="- APPLIES [[사라진 개념]]").replace("domains: []", "domains: [Backend]"))
    found = look()["notes"][0]
    assert [item["detail"] for item in found["missing"]] == [
        "목록에 없는 대분류입니다: Backend",
        "본문 18번째 줄의 링크가 끊겼거나 여러 곳을 가리킵니다: [[없는 노트]]",
        "참조의 링크가 끊겼거나 여러 곳을 가리킵니다: [[사라진 개념]]",
        "수집함에 있습니다. 옮길 곳: Notes/Study",
    ]


def test_concept_without_parent_or_registration_is_found(notes, old, look):
    old("Notes/Concepts/n-k3.md", concept("k3", "사가 패턴"))
    answer = look()
    assert missing(answer, ids(answer).index("k3")) == ["parent", "register"]


def test_hidden_notes_are_only_counted_for_ai(notes, old, vault, store, look, monkeypatch, capsys):
    old("Notes/Study/n-secret.md", note_text("secret", title="비밀 메모", kind="capture"))
    old("Notes/Inbox/자유 메모.md", "양식 없이 적은 비밀")
    answer = look()
    assert ids(answer) == ["memo"] and "비밀" not in str(answer)
    assert answer["hidden_notes_with_gaps"] == 3  # 상위 개념이 없는 숨긴 개념까지
    capsys.readouterr()
    run(vault, store, "review")
    shown = capsys.readouterr().out
    assert "비밀" not in shown and "자유" not in shown and "숨긴 노트 중 빠진 것이 있는 노트 3개" in shown
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    run(vault, store, "review")
    shown = capsys.readouterr().out
    assert "비밀 메모 · AI에 숨김" in shown and "Notes/Inbox/자유 메모.md" in shown and "kg intake" in shown


def test_review_command_changes_no_note(notes, vault, store):
    before = {path: path.read_bytes() for path in vault.rglob("*.md")}
    assert run(vault, store, "review") == 0
    assert run(vault, store, "review", "--done", MEMO) == 0
    assert run(vault, store, "review", "--done", "없는-노트") == 2
    assert {path: path.read_bytes() for path in vault.rglob("*.md")} == before


def test_shows_five_at_a_time(notes, old, look):
    for number in range(6):
        old(f"Notes/Study/n-s{number}.md", note_text(f"s{number}", ai="external", mine="적음"), minutes=20 + number)
    first = look()
    assert ids(first) == ["memo", "s0", "s1", "s2", "s3"] and first["remaining"] == 2  # 빠진 것이 있는 노트가 먼저다
    assert ids(look(*ids(first))) == ["s4", "s5"]


# 2단계: 고른 것만 반영하기


def test_applies_only_what_was_picked_and_keeps_my_words(notes, vault, store, look, pick):
    before = (vault / MEMO).read_text(encoding="utf-8")
    applied = pick(Choice(domains=("Dev",), kind="troubleshooting", links=(Link("APPLIES", "k1", "재고를 되돌렸다"),), move=True))
    assert actions(applied) == ["반영"] * 4 and applied.seen
    assert not (vault / MEMO).exists()
    after = (vault / "Notes/Troubleshooting/n-memo.md").read_text(encoding="utf-8")
    line = '- APPLIES [[n-k1|보상 트랜잭션]] · 근거: "재고를 되돌렸다"\n'
    assert after == (
        before.replace("domains: []", 'domains: ["Dev"]')
        .replace("kind: capture", "kind: troubleshooting")
        .replace("## 참조\n\n\n", f"## 참조\n\n{line}\n")
    )
    assert ids(look()) == []


def test_keeps_windows_line_endings_and_other_properties(notes, old, vault, pick):
    text = memo().replace("domains: []", "domains:\n  - Backend\n  - Dev").replace("aliases: []", "aliases: []\n# 내 메모\nkeywords:\n  - 재시도")
    old(MEMO, text.replace("\n", "\r\n").encode())
    applied = pick(Choice(domains=("AI",)))
    assert [(r.action, r.detail) for r in applied.results] == [("반영", "목록에 없는 Backend은(는) 뺐습니다")]
    expected = text.replace("domains:\n  - Backend\n  - Dev", 'domains: ["Dev", "AI"]').replace("\n", "\r\n")
    assert (vault / MEMO).read_bytes() == expected.encode()


@pytest.mark.parametrize(
    "choice, reason",
    [
        (Choice(domains=("Backend",)), "목록에 없는 대분류"),
        (Choice(kind="diary"), "쓸 수 없는 종류"),
        (Choice(kind="capture"), "이미 그 종류"),
        (Choice(links=(Link("LIKES", "k1", "재고를 되돌렸다"),)), "관계 사전에 없는"),
        (Choice(links=(Link("APPLIES", "k1", "지어낸 근거"),)), "그대로 있지 않습니다"),
        (Choice(links=(Link("APPLIES", "off", "재고를 되돌렸다"),)), "찾지 못했습니다"),
        (Choice(repairs=(Repair("[[없는 노트]]", "k1"),)), "본문의 링크는 직접"),
        (Choice(move=True), "종류를 먼저"),
    ],
)
def test_refuses_values_outside_the_rules(notes, vault, look, pick, choice, reason):
    before = (vault / MEMO).read_bytes()
    applied = pick(choice)
    assert reason in applied.results[0].detail and "숨긴 개념" not in str(applied.results)
    assert (vault / MEMO).read_bytes() == before
    assert ids(look()) == ([] if "이미" in reason else ["memo"])  # 보류한 것이 있으면 다 본 것으로 치지 않는다


def test_stops_when_the_note_changed_after_reading(notes, old, vault, pick):
    seen = review.version((vault / MEMO).read_bytes())
    old(MEMO, memo(mine="새로 적은 글"))
    with pytest.raises(ReviewError, match="바뀌었습니다"):
        pick(Choice(domains=("Dev",)), read_version=seen)
    assert "새로 적은 글" in (vault / MEMO).read_text(encoding="utf-8")


def test_titles_in_the_confirmation_must_be_true(notes, vault, pick):
    link = Choice(links=(Link("APPLIES", "k1", "재고를 되돌렸다"),))
    before = (vault / MEMO).read_bytes()
    with pytest.raises(ReviewError, match="target_title"):
        pick(link, titles={"k1": "다른 이름"})
    with pytest.raises(ReviewError, match="제목이"):
        pick(link, title="다른 이름")
    assert (vault / MEMO).read_bytes() == before


def test_rejected_recommendations_do_not_come_back(notes, old, look, pick):
    link = Link("APPLIES", "k1", "재고를 되돌렸다")
    rejected = pick(reject=Choice(domains=("AI",), kind="study", links=(link,)))
    assert actions(rejected) == ["거절"] * 3
    old(MEMO, memo(mine="다시 고침"))
    assert look()["notes"][0]["rejected_before"] == ["대분류 AI", "종류 study", '연결 APPLIES 보상 트랜잭션 · 근거 "재고를 되돌렸다"']
    again = pick(Choice(domains=("AI", "Dev"), kind="study", links=(link, Link("APPLIES", "k1", "주문 실패"))))
    assert actions(again) == ["보류", "반영", "보류", "보류", "반영"]


def test_rejected_move_is_not_offered_again(notes, old, look, pick):
    pick(Choice(kind="study"), Choice(move=True))
    old(MEMO, memo(kind="study", mine="다시 고침"))
    assert "move" not in missing(look())


def test_later_keeps_the_note_in_the_list(notes, look, pick):
    applied = pick(Choice(domains=("Dev",)), done=False)
    assert actions(applied) == ["반영"] and not applied.seen


def test_suggestion_already_in_the_note_can_be_adopted_or_rejected(notes, vault, store, pick):
    links = [Link("APPLIES", "k1", "재고를 되돌렸다"), Link("STUDIES", "k2", "주문 실패")]
    with Registry(store, write=True) as registry:
        propose_links(store, registry, "memo", links, [])
    applied = pick(Choice(links=(links[0],)), Choice(links=(links[1],)))
    assert sorted(actions(applied)) == ["거절", "반영"]
    text = (vault / MEMO).read_text(encoding="utf-8")
    assert text.count("n-k1") == 1 and "n-k1" in text.split("## 참조")[1].split("## AI 제안")[0]
    assert "n-k2" not in text


def test_rejecting_without_a_reason_needs_the_quote(notes, pick):
    applied = pick(reject=Choice(links=(Link("APPLIES", "k1"),), move=True))
    assert [(r.action, r.item) for r in applied.results] == [("보류", "APPLIES 보상 트랜잭션"), ("거절", "위치")]
    assert not applied.seen


def test_repairs_a_broken_reference(notes, old, vault, pick):
    old(MEMO, memo(references="- APPLIES [[사라진 개념]] · 메모"))
    assert actions(pick(Choice(repairs=(Repair("[[사라진 개념]]", "k1"),)))) == ["반영"]
    assert "- APPLIES [[n-k1|보상 트랜잭션]] · 메모\n" in (vault / MEMO).read_text(encoding="utf-8")


def test_registers_a_concept_and_keeps_it_registered_after_a_change(notes, old, vault, store, pick, look):
    old("Notes/Concepts/n-k3.md", concept("k3", "사가 패턴"))
    applied = pick(Choice(links=(Link("PART_OF", "k2"),), register=True), note_id="k3")
    assert actions(applied) == ["반영", "반영"]
    applied = pick(Choice(domains=("AI",)), note_id="k3")
    assert actions(applied) == ["반영", "반영"]
    assert "바뀜" not in str(look())
    same = pick(Choice(register=True), note_id=old("Notes/Concepts/n-k4.md", concept("k4", "숨긴개념")).stem[2:])
    assert same.results[0].action == "보류" and "숨긴 개념" not in same.results[0].detail


def test_visible_memo_without_a_form(notes, old, vault, look, store):
    path = "Notes/Inbox/재고 메모.md"
    old(path, '---\nai: "external"\n---\n재고를 되돌렸다\n')
    found = next(note for note in look()["notes"] if note["note_id"] == path)
    assert [item["what"] for item in found["missing"]] == ["form", "domains", "kind", "move"]
    with pytest.raises(ReviewError, match="form"):
        review.apply(store, path, "", found["version"], Choice(kind="study"), Choice(), True)
    applied = review.apply(store, path, "", found["version"], Choice(form=True, domains=("Dev",), kind="study", move=True), Choice(), True)
    assert actions(applied) == ["반영"] * 4
    doc = read((vault / "Notes/Study/재고 메모.md").read_bytes())
    assert (doc.title, doc.props["kind"], doc.props["ai"]) == ("재고를 되돌렸다", "study", "external")
    assert ids(look()) == ["memo"]
    store.restore("Notes/Study/재고 메모.md")
    run(vault, store, "intake", "--apply")
    assert read((vault / path).read_bytes()).props["id"] == doc.props["id"]  # 되돌렸다 다시 정리해도 같은 노트다


FORMS = {"study": "### 오늘의 질문\n\n> [!question] 무엇이 궁금했나\n> \n", "capture": "### 떠오른 생각\n\n- [ ] \n"}


@pytest.fixture
def forms(old):
    for kind, form in FORMS.items():
        old(f"templates/{kind}.md", note_text("", title="{{title}}", kind=kind, mine=form))


def test_deciding_the_kind_brings_its_form(notes, forms, old, vault, pick):
    old(MEMO, memo(mine=FORMS["capture"]))
    assert actions(pick(Choice(kind="study"))) == ["반영"]
    assert (vault / MEMO).read_text(encoding="utf-8") == memo(kind="study", mine=FORMS["study"])


def test_only_deciding_the_kind_brings_a_form_and_my_words_stay(notes, forms, old, vault, pick):
    old(MEMO, memo(mine=""))
    assert actions(pick(Choice(domains=("Dev",)))) == ["반영"]
    assert (vault / MEMO).read_text(encoding="utf-8") == memo(mine="").replace("domains: []", 'domains: ["Dev"]')
    old(MEMO, memo())
    assert actions(pick(Choice(kind="study"))) == ["반영"]
    assert (vault / MEMO).read_text(encoding="utf-8") == memo(kind="study")


def test_deciding_the_kind_of_a_memo_answered_in_a_notion_template_leaves_no_blank_form(notes, forms, old, vault, pick):
    for mine, kind in (("", "question"), (FORMS["capture"], "troubleshooting")):  # 같은 종류를 되풀이하면 거절로 기억한다
        phone = memo(source="### 핵심 질문이나 떠오른 생각\n재고를 먼저 되돌리나", mine=mine).replace('ai: "external"', 'source_id: "notion:p1"\nai: "external"')
        old(MEMO, phone)
        assert actions(pick(Choice(kind=kind))) == ["반영"]
        doc = read((vault / MEMO).read_bytes())
        assert doc.props["kind"] == kind and own_headings(doc) == [] and validate(doc) == []
    free = memo(source="재고를 먼저 되돌리나", mine="").replace('ai: "external"', 'source_id: "notion:p1"\nai: "external"')
    old(MEMO, free)
    pick(Choice(kind="study"))
    assert [h.text for h in own_headings(read((vault / MEMO).read_bytes()))] == ["오늘의 질문"]


def test_a_memo_without_a_form_gets_the_form_of_the_kind_i_picked(notes, forms, old, vault, look, store):
    for name, choice, heading in (("가", Choice(form=True), "떠오른 생각"), ("나", Choice(form=True, kind="study"), "오늘의 질문")):
        path = f"Notes/Inbox/{name}.md"
        old(path, f'---\nai: "external"\n---\n재고를 되돌렸다 {name}\n')
        found = next(note for note in look()["notes"] if note["note_id"] == path)
        review.apply(store, path, "", found["version"], choice, Choice(), True)
        doc = read((vault / path).read_bytes())
        assert [h.text for h in own_headings(doc)] == [heading] and validate(doc) == []


def test_says_that_a_memo_without_a_form_cannot_remember_a_rejection(notes, old, look, store):
    path = "Notes/Inbox/재고 메모.md"
    old(path, '---\nai: "external"\n---\n재고를 되돌렸다\n')
    found = next(note for note in look()["notes"] if note["note_id"] == path)
    refused = Choice(form=True, domains=("Dev",), kind="study", links=(Link("APPLIES", "k1", "재고"),), move=True)
    applied = review.apply(store, path, "", found["version"], Choice(), refused, True)
    assert [r.item for r in applied.results] == ["양식", "대분류 Dev", "종류 study", "APPLIES 보상 트랜잭션", "위치"]
    assert all(r.action == "거절" and "기억하지 않았습니다" in r.detail for r in applied.results)
    assert applied.seen and not applied.changed and ids(look()) == ["memo"]


def test_every_choice_that_does_not_fit_the_note_is_answered(notes, pick):
    applied = pick(Choice(form=True, register=True), Choice(register=True))
    assert [(r.action, r.item) for r in applied.results] == [("그대로", "양식"), ("거절", "개념 등록"), ("보류", "개념 등록")]


def test_note_with_a_wrong_form_can_only_be_put_aside(notes, old, vault, look, pick):
    path = old(MEMO, memo(kind="diary"))
    before = path.read_bytes()
    assert missing(look()) == ["broken"]
    for choices in ((Choice(domains=("AI",)),), (Choice(), Choice(domains=("AI",)))):
        with pytest.raises(ReviewError, match="kg check"):
            pick(*choices)
    assert pick().seen and ids(look()) == [] and path.read_bytes() == before


def test_undo_returns_the_note_to_its_folder(notes, vault, store, pick):
    before = (vault / MEMO).read_bytes()
    moved = "Notes/Study/n-memo.md"
    pick(Choice(kind="study", move=True))
    assert run(vault, store, "restore", moved) == 0
    assert (vault / MEMO).read_bytes() == before and not (vault / moved).exists()


def test_undo_does_not_overwrite_later_edits(notes, vault, store, pick):
    pick(Choice(kind="study", move=True))
    path = vault / "Notes/Study/n-memo.md"
    path.write_text(path.read_text(encoding="utf-8") + "더 적음\n", encoding="utf-8")
    with pytest.raises(StoreError, match="편집된 파일"):
        store.restore("Notes/Study/n-memo.md")
    assert "더 적음" in path.read_text(encoding="utf-8") and not (vault / MEMO).exists()


@pytest.mark.parametrize("name", ["Notes/Study/n-other.md", "docs/안내.md"])
def test_does_not_move_when_a_link_would_break(notes, old, vault, pick, name):
    link = "[메모](../Inbox/n-memo.md)" if name.startswith("Notes") else "[메모](../Notes/Inbox/n-memo.md)"
    old(name, note_text("other", source=link, mine="적음"))
    applied = pick(Choice(kind="study", move=True))
    assert actions(applied) == ["반영", "보류"] and "끊기는 링크가 1개" in applied.results[1].detail
    assert (vault / MEMO).exists()


def test_move_keeps_links_by_name_and_never_overwrites(notes, old, vault, pick):
    old("Notes/Study/n-other.md", note_text("other", references="- RELATED_TO [[n-memo]]", mine="적음"))
    old("Notes/Questions/n-memo.md", "다른 파일")
    assert actions(pick(Choice(kind="question", move=True))) == ["반영", "보류"]
    assert (vault / "Notes/Questions/n-memo.md").read_text(encoding="utf-8") == "다른 파일"


def test_failed_move_leaves_one_original(notes, vault, store):
    with pytest.raises(StoreError, match="바뀌어"):
        store.replace(MEMO, b"old", b"new", "memo", "Notes/Study/n-memo.md")
    assert (vault / MEMO).exists() and not (vault / "Notes/Study/n-memo.md").exists()


# 3단계: 그날 첫 대화에서 묻기


@pytest.fixture
def say(store, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")

    def send(text="커밋해줘", session="s1", tool="claude"):
        event = {"session_id": session, "cwd": "/work", "hook_event_name": "UserPromptSubmit", "prompt": text}
        return chat.receive(store, tool, event)

    return send


def test_asks_once_a_day(notes, say, store):
    first = say()
    assert '"바뀐 노트 1개에 빠진 분류나 연결이 있습니다. 지금 같이 볼까요?"' in first and "결제 재시도" not in first
    assert say() is None and say(session="s2", tool="codex") is None
    state = State(store)
    assert state.first_time_on("2999-01-01") and not state.first_time_on("2999-01-01")
    state.close()


def test_does_not_ask_without_a_visible_change(notes, old, say, pick):
    pick()
    old("Notes/Study/n-secret.md", note_text("secret", title="비밀 메모", kind="capture"))
    assert say() is None


def test_asks_together_with_related_notes(notes, say):
    found = say("보상 트랜잭션이 뭐였지?")
    assert "note_id k1" in found and "같이 볼까요" in found


@pytest.mark.parametrize("shape", ["\n\n{}", "\n\n---\n\n**{}**\n", '\n\n> "{}"', " {}"])
def test_the_question_is_not_recorded_as_an_answer(notes, say, store, shape):
    asked = say().split('"')[1]
    answer = "잠금은 **먼저 읽은 버전**"
    event = {"session_id": "s1", "cwd": "/work", "hook_event_name": "Stop", "last_assistant_message": answer + shape.format(asked)}
    chat.receive(store, "claude", event)
    (file,) = chat.spool(store).glob("*.jsonl")
    assert [line.text for line in chat.read(file) if line.who == "ai"] == [answer]


@pytest.mark.parametrize("asked", ["바뀐 노트 14개 중 8개에 빠진 분류나 연결이 있습니다", "바뀐 노트가 3개 있습니다"])
def test_only_the_question_at_the_end_is_removed(asked):
    asked += ". 지금 같이 볼까요?"
    assert chat.without_question(f"답\n\n{asked}") == "답"
    assert chat.without_question(f"안내는 '{asked}'라고 묻습니다") == f"안내는 '{asked}'라고 묻습니다"


def test_asking_can_be_turned_off(notes, say, store):
    (store.folder / "chat.json").write_text('{"review": false}')
    assert say() is None


def test_failure_does_not_block_the_conversation(notes, vault, store, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setattr(review, "changed", lambda *_: 1 / 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "질문"}'))
    capsys.readouterr()
    assert run(vault, store, "chat", "hook", "--from", "claude") == 0
    assert capsys.readouterr().out == "{}\n"
    assert "ZeroDivisionError" in (chat.spool(store) / "hook.log").read_text(encoding="utf-8")
