import json

import pytest
from conftest import note_text

from kgclient.cli import main
from kgclient.vault import Vault


@pytest.fixture
def run(vault, tmp_path):
    def call(*args):
        return main(["--vault", str(vault), "--state", str(tmp_path / "state"), *args])

    return call


@pytest.fixture
def listed(run, capsys):
    def call(*args):
        capsys.readouterr()
        assert run("concept", "list", "--json", *args) == 0
        return {item["title"]: item for item in json.loads(capsys.readouterr().out)}

    return call


def concept(note_id, title, ai="external", **kwargs):
    return note_text(note_id, title=title, type_="knowledge", kind="concept", ai=ai, **kwargs)


def test_preview_writes_nothing(vault, run, tmp_path):
    assert run("concept", "add", "MSA", "--domain", "Dev") == 0
    assert Vault(vault).notes == []
    assert not (tmp_path / "state").exists()


def test_added_concept_is_registered_and_valid(vault, run, listed):
    assert run("concept", "add", "MSA", "--alias", "마이크로서비스", "--domain", "Dev", "--apply") == 0
    assert run("concept", "add", "Saga (분산 트랜잭션)", "--alias", "Saga", "--part-of", "마이크로 서비스", "--apply") == 0
    found = listed("--ai")
    saga = found["Saga (분산 트랜잭션)"]
    assert (saga["parent"], saga["domains"], saga["status"]) == (found["MSA"]["id"], ["Dev"], "등록")
    assert saga["path"] == f"Notes/Concepts/n-{saga['id']}.md"
    assert run("check") == 0


def test_added_concept_comes_with_the_form_to_explain_it(vault, put, run, listed):
    form = "### 내 말로 설명한 정의\n\n> [!abstract] 한 문장으로\n> \n"
    put("templates/knowledge.md", note_text("", title="{{title}}", type_="knowledge", kind="concept", mine=form))
    assert run("concept", "add", "MSA", "--domain", "Dev", "--apply") == 0
    note = Vault(vault).concepts[0]
    assert f"## 내 기록\n{form}\n\n## 참조" in note.data.decode()
    assert listed()["MSA"]["status"] == "등록" and run("check") == 0


@pytest.mark.parametrize(
    "args, reason",
    [
        (["사가-패턴"], "이미 있는 개념입니다: Saga"),
        (["새 개념", "--alias", "SAGA"], "다른 개념의 제목입니다"),
        (["새 개념", "--domain", "dev"], "목록에 없는 대분류입니다: dev"),
        (["새 개념", "--part-of", "없는 개념"], "개념을 찾지 못했습니다"),
        (["[[링크]]"], "기호"),
    ],
)
def test_concept_that_breaks_the_structure_is_not_made(vault, put, run, capsys, args, reason):
    put("templates/domains.md", "- Dev\n")
    run("concept", "add", "Saga", "--alias", "사가 패턴", "--domain", "Dev", "--apply")
    capsys.readouterr()
    assert run("concept", "add", *args, "--apply") == 2
    assert reason in capsys.readouterr().err
    assert len(Vault(vault).concepts) == 1


def test_concept_made_by_hand_waits_until_registered(vault, put, run, listed, capsys):
    put("Notes/Concepts/n-a1.md", concept("a1", "MSA"))
    put("Notes/Concepts/n-a2.md", concept("a2", "Saga", references="- PART_OF [[n-a1|MSA]]"))
    assert {item["status"] for item in listed().values()} == {"미등록"}
    capsys.readouterr()
    assert run("check", "--json") == 0
    assert [p["code"] for p in json.loads(capsys.readouterr().out)["problems"]] == ["UNREGISTERED"] * 2
    assert run("concept", "register", "Saga", "--apply") == 1  # 상위 개념이 먼저다
    assert "상위 개념을 먼저 등록" in capsys.readouterr().out
    assert run("concept", "register") == 0
    assert {item["status"] for item in listed().values()} == {"미등록"}
    assert run("concept", "register", "--apply") == 0
    assert {item["status"] for item in listed().values()} == {"등록"}


def test_only_a_changed_structure_needs_registering_again(vault, put, run, listed):
    put("Notes/Concepts/n-a1.md", concept("a1", "MSA"))
    run("concept", "register", "--apply")
    put("Notes/Concepts/n-a1.md", concept("a1", "MSA", mine="### 내 말로 설명한 정의\n서비스를 나눈다"))
    assert listed()["MSA"]["status"] == "등록"
    put("Notes/Concepts/n-a1.md", concept("a1", "MSA", aliases="[마이크로서비스]"))
    assert listed()["MSA"]["status"] == "바뀜"


def test_concepts_that_point_at_each_other_are_not_registered(vault, put, run, listed):
    put("Notes/Concepts/n-a1.md", concept("a1", "가", references="- PART_OF [[n-a2]]"))
    put("Notes/Concepts/n-a2.md", concept("a2", "나", references="- PART_OF [[n-a1]]"))
    assert run("concept", "register", "--apply") == 1
    assert {item["status"] for item in listed().values()} == {"미등록"}


def test_ai_list_does_not_mention_hidden_concepts(vault, put, listed):
    put("Notes/n-a1.md", concept("a1", "비밀", ai="off"))
    put("Notes/n-a2.md", concept("a2", "공개", references="- PART_OF [[n-a1]]"))
    assert set(listed()) == {"비밀", "공개"}
    found = listed("--ai")
    assert set(found) == {"공개"} and found["공개"]["parent"] is None
