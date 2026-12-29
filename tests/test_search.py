import sqlite3

import pytest
from conftest import note_text

from kgclient.cli import main
from kgclient.index import Index, tokens
from kgclient.search import excerpt, search
from kgclient.server import Incoming
from kgclient.source import new_note
from kgclient.store import Store


@pytest.fixture
def store(vault, tmp_path):
    return Store(tmp_path / "state", vault.resolve())


@pytest.fixture
def add(put):
    def write(note_id, title, source="", *, folder="Notes/Study", ai="external", **options):
        text = note_text(note_id, title=title, source=source, **options).replace('ai: "off"', f'ai: "{ai}"')
        return put(f"{folder}/n-{note_id}.md", text)

    return write


@pytest.fixture
def find(store):
    def run(query, **options):
        with Index(store) as index:
            return [hit.id or hit.path for hit in search(index, query, options.pop("limit", 10), **options)]

    return run


@pytest.mark.parametrize(
    "query", ["결제를 취소하려면?", "취소", "paymentservice", "Service", "cancel", "C++", "++", "멱등", "결제 취소"]
)
def test_words_are_found_however_they_are_written(add, find, query):
    add("a", "결제 취소 규칙", "PaymentService.cancel()을 부른다. C++ 예제와 멱등키도 본다.")
    add("b", "산책", "공원에 갔다")
    assert find(query) == ["a"]


def test_decomposed_hangul_is_the_same_word(add, find):
    add("a", "\u1100\u1167\u11af\u110c\u1166", "")  # 자모로 풀린 '결제'
    assert find("결제") == ["a"]


def test_query_syntax_is_plain_text(add, find):
    add("a", "제목", '따옴표 "OR" 별표')
    for query in ('"', '" OR *', "NEAR(a b)", "title:제목", "%", "';--", "()", "-"):
        find(query)
    assert find("별표 AND") != []


def test_a_form_nobody_filled_in_is_not_found(add, find, put):
    form = "### 내가 이해한 내용\n\n> [!abstract] 내 말로 두세 문장\n> \n"
    add("a", "Outbox", mine=form)
    add("b", "Saga", mine=form.replace("> \n", "> 보상으로 되돌린다\n"))
    assert find("이해한 내용") == ["a", "b"]  # 템플릿이 없으면 내가 쓴 소제목이다
    put("templates/study.md", note_text("", title="{{title}}", mine=form))
    assert find("이해한 내용") == ["b"]
    assert find("두세 문장") == ["b"]
    assert find("Outbox") == ["a"]


def test_exact_mode_needs_the_same_letters(add, find):
    add("a", "하나", "상태 전이를 정리했다")
    add("b", "둘", "전이 상태")
    assert find("상태 전이", exact=True) == ["a"]
    assert find("상태  전이", exact=True) == []


def test_connections_are_followed_for_two_steps(add, find):
    add("a", "결제 취소", references="- RELATED_TO [[n-b]]")
    add("b", "둘째", references="- RELATED_TO [[n-c]]")
    add("c", "셋째", references="- RELATED_TO [[n-d]]")
    add("d", "넷째")
    assert find("결제") == ["a", "b", "c"]
    assert find("넷째") == ["d", "c", "b"]


def test_ai_does_not_pass_through_a_hidden_note(add, find):
    add("a", "결제 취소", references="- RELATED_TO [[n-b]]")
    add("b", "둘째", references="- RELATED_TO [[n-c]]", ai="off")
    add("c", "셋째")
    assert find("결제", external=True) == ["a"]
    assert find("결제") == ["a", "b", "c"]


def test_best_match_stays_first_among_connected_notes(add, find):
    add("best", "연관관계 끊기 기준", "연관관계를 어디서 끊을지 정했다")
    for number in range(30):
        near = f"- RELATED_TO [[n-w{(number + 1) % 30}]]\n- RELATED_TO [[n-w{(number + 2) % 30}]]"
        add(f"w{number}", f"잡기 {number}", "관계 이야기", references=near)
    assert find("연관관계 끊기")[0] == "best"


def test_suggested_links_are_not_connections(add, find, vault):
    path = add("a", "결제 취소")
    path.write_text(path.read_text() + "[[n-b]]\n")
    add("b", "둘째")
    assert find("결제") == ["a"]


def test_only_allowed_notes_reach_ai(add, put, find):
    add("open", "결제 공개")
    add("local", "결제 로컬", folder="Notes/Study")
    add("off", "결제 숨김", ai="off")
    add("mac", "결제 로컬 모델", ai="local")
    path = add("excluded", "결제 제외")
    path.write_text(path.read_text().replace("---\n#", "sync: false\n---\n#"))
    put("Notes/Inbox/메모.md", "결제 초안\n")
    put("Notes/Study/깨짐.md", '---\nai: "external"\nai: "external"\n---\n# 결제 깨짐\n')
    add("local-off", "결제 로컬 숨김", folder="Notes/Study", ai="off")
    assert sorted(find("결제", external=True)) == ["excluded", "local", "open"]
    assert len(find("결제")) == 8


def test_hidden_note_is_not_a_path(add, find):
    add("a", "결제 취소", mine="[[n-b]]")
    add("b", "숨김", folder="Notes/Study", ai="off", mine="[[n-c]]")
    add("c", "셋째", folder="Notes/Study")
    assert find("결제", external=True) == ["a"]
    assert find("결제") == ["a", "b", "c"]


def test_index_from_an_older_rule_is_rebuilt(add, store):
    add("a", "결제", folder="Notes/Study")
    with Index(store) as index:
        search(index, "결제", 5)
        index.db.execute("UPDATE note SET external = 0")
        index.db.execute("PRAGMA user_version = 1")
        index.db.commit()
    with Index(store) as index:
        assert [hit.id for hit in search(index, "결제", 5, external=True)] == ["a"]


def test_memo_from_the_phone_is_visible_to_ai(put, find):
    memo = Incoming("p1", 1, "notion:1", "https://example.com/1", "결제 메모", "READY", ())
    put("Notes/Inbox/n-p1.md", new_note(memo))
    assert find("결제", external=True) == ["p1"]


def test_edits_show_up_at_once(add, find):
    path = add("a", "제목", "처음 내용")
    assert find("처음") == ["a"]
    path.write_text(path.read_text().replace("처음", "나중"))  # 크기는 그대로다
    assert find("처음") == []
    assert find("나중", external=True) == ["a"]
    path.write_text(path.read_text().replace('ai: "external"', 'ai: "off"'))
    assert find("나중", external=True) == []
    path.unlink()
    assert find("나중") == []


def test_connection_follows_names_when_other_files_change(add, put, find):
    add("a", "결제 취소", references="- RELATED_TO [[상태 전이]]")
    assert find("결제") == ["a"]
    add("b", "상태 전이")
    assert find("결제") == ["a", "b"]
    add("c", "상태 전이")  # 같은 이름이 둘이면 어느 쪽인지 고르지 않는다
    assert find("결제") == ["a"]


def test_index_is_a_private_disposable_copy(add, find, store, vault, tmp_path):
    path = add("a", "결제 취소")
    before = path.read_bytes()
    assert find("결제") == ["a"]
    file = tmp_path / "state/index.sqlite"
    assert file.stat().st_mode & 0o777 == 0o600
    file.write_bytes(b"broken" * 1000)
    assert find("결제") == ["a"]
    with sqlite3.connect(file) as db:
        db.execute("PRAGMA user_version = 999")
    assert find("결제") == ["a"]
    assert path.read_bytes() == before


def test_another_vault_does_not_see_old_notes(add, find, tmp_path):
    add("a", "결제 취소")
    assert find("결제") == ["a"]
    other = tmp_path / "other"
    (other / "Notes").mkdir(parents=True)
    with Index(Store(tmp_path / "state", other.resolve())) as index:
        assert search(index, "결제", 10) == []


def test_command_shows_where_and_why(add, vault, tmp_path, capsys):
    add("a", "결제 취소", "READY에서만 된다", references="- STUDIES [[n-b]]")
    add("b", "상태 전이", type_="knowledge", kind="concept", ai="off")
    command = ["--vault", str(vault), "--state", str(tmp_path / "state"), "search"]
    assert main([*command, "결제", "취소"]) == 0
    shown = capsys.readouterr().out
    assert "원문: READY에서만 된다" in shown
    assert "Notes/Study/n-a.md:15" in shown
    assert "연결: 결제 취소 > STUDIES > 이 노트" in shown
    assert main([*command, "--ai", "전이"]) == 0
    assert "찾은 노트가 없습니다" in capsys.readouterr().out


def test_tokens_and_excerpt():
    assert tokens("paymentService의 HTTPServer C# 락") == [
        "paymentservice", "payment", "service", "의", "httpserver", "http", "server", "c#", "락"
    ]  # fmt: skip
    short = excerpt("가" * 300 + " 결제 취소 " + "나" * 300, "결제", 80)
    assert "결제 취소" in short and short.startswith("…") and short.endswith("…") and len(short) <= 82
