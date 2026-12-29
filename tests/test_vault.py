import unicodedata

import pytest
from conftest import note_text

from kgclient.vault import Vault, VaultError


def problems(vault, relative):
    checked = Vault(vault)
    checked.check()
    note = next(n for n in checked.notes if n.relative == relative)
    return [(p.code, p.level) for p in note.problems]


def test_valid_linked_notes(vault, put):
    put("Local/Study/n-a1.md", note_text("a1", references="- STUDIES [[n-b1|상태 전이]]"))
    put("Local/Study/n-b1.md", note_text("b1", title="상태 전이", type_="knowledge", kind="concept"))
    assert problems(vault, "Local/Study/n-a1.md") == []


def test_readable_file_name_keeps_note_id_and_links(vault, put):
    path = "Sync/Concepts/MSA · 보상 트랜잭션.md"
    put(path, note_text("b1", title="MSA · 보상 트랜잭션", type_="knowledge", kind="concept"))
    put("Local/Study/n-a1.md", note_text("a1", references="- STUDIES [[Sync/Concepts/MSA · 보상 트랜잭션]]"))
    checked = Vault(vault)
    checked.check()
    assert all(not note.problems for note in checked.notes)
    target = checked.by_id["b1"][0]
    assert target.relative == path
    assert checked.related(checked.by_id["a1"][0]) == [("STUDIES", target)]


def test_same_title_with_different_ids_stays_separate_and_ambiguous(vault, put):
    put("Local/Study/n-a1.md", note_text("a1", title="Day09"))
    put("Local/Study/n-a2.md", note_text("a2", title="Day09"))
    put("Local/Study/n-a3.md", note_text("a3", source="[[Day09]] 다시 보기"))
    assert problems(vault, "Local/Study/n-a1.md") == []
    assert problems(vault, "Local/Study/n-a3.md") == [("AMBIGUOUS", "주의")]


def test_duplicate_id_is_reported_on_both_files(vault, put):
    put("Local/Study/n-a1.md", note_text("a1"))
    put("Sync/n-a1.md", note_text("a1"))
    assert problems(vault, "Local/Study/n-a1.md") == [("DUPLICATE_ID", "오류")]
    assert problems(vault, "Sync/n-a1.md") == [("DUPLICATE_ID", "오류")]


def test_broken_reference_is_an_error_only_in_formal_references(vault, put):
    put("Local/Study/n-a1.md", note_text("a1", source="[[없는 글]]", references="- RELATED_TO [[n-none]]"))
    assert problems(vault, "Local/Study/n-a1.md") == [("UNRESOLVED", "주의"), ("UNRESOLVED", "오류")]


def test_code_and_ai_suggestions_do_not_create_links(vault, put):
    text = note_text("a1", source="`[[코드]]`\n\n```\n[[코드 블록]]\n```") + "[[AI 후보]]\n"
    put("Local/Study/n-a1.md", text)
    assert problems(vault, "Local/Study/n-a1.md") == []


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ("- STUDIES [[n-a1]]", ("RELATION", "오류")),
        ("- IN_CONTEXT [[n-b1]]", ("RELATION", "오류")),
        ("- INSPIRED_BY [[n-b1]]", ("RELATION", "주의")),
    ],
)
def test_relation_rules(vault, put, reference, expected):
    put("Local/Study/n-a1.md", note_text("a1", references=reference))
    put("Local/Study/n-b1.md", note_text("b1", type_="knowledge", kind="concept"))
    assert problems(vault, "Local/Study/n-a1.md") == [expected]


def test_part_of_cycle(vault, put):
    for here, there in (("a1", "b1"), ("b1", "c1"), ("c1", "a1")):
        text = note_text(here, title=here, type_="knowledge", kind="concept", references=f"- PART_OF [[n-{there}]]")
        put(f"Local/Study/n-{here}.md", text)
    assert problems(vault, "Local/Study/n-b1.md") == [("CYCLE", "오류")]


def test_relative_path_and_attachment_links(vault, put):
    put("docs/안내 문서.md", "안내")
    put("Local/그림.png", b"\x89PNG")
    links = "[안내](../../docs/%EC%95%88%EB%82%B4%20%EB%AC%B8%EC%84%9C.md) ![[그림.png]] [없음](../x.md)"
    put("Local/Study/n-a1.md", note_text("a1", source=links))
    assert problems(vault, "Local/Study/n-a1.md") == [("UNRESOLVED", "주의")]


def test_decomposed_korean_file_name_resolves(vault, put):
    put(f"Local/Study/{unicodedata.normalize('NFD', '결제')}.md", note_text("b1", title="다른 제목"))
    put("Local/Study/n-a1.md", note_text("a1", source="[[결제]]"))
    assert problems(vault, "Local/Study/n-a1.md") == []


def test_unusable_link_path_does_not_stop_the_check(vault, put):
    put("Local/Study/n-a1.md", note_text("a1", source=f"[a](../{'x' * 5000}) [b](%00)"))
    assert problems(vault, "Local/Study/n-a1.md") == [("UNRESOLVED", "주의")] * 2


def test_file_name_must_match_id(vault, put):
    put("Local/Study/n-a2.md", note_text("a1"))
    assert problems(vault, "Local/Study/n-a2.md") == [("FILE_NAME", "오류")]


def test_only_note_folders_are_checked(vault, put):
    put("templates/study.md", "# {{title}}")
    put("Local/.trash/old.md", "지운 글")
    put("Local/repo/README.md", "코드 저장소")
    (vault / "Local/repo/.git").mkdir()
    (vault / "Local/link.md").symlink_to(vault / "templates/study.md")
    put("SyncOld/a.md", "예전 글")
    assert Vault(vault).notes == []


def test_folder_without_notes_is_rejected(tmp_path):
    with pytest.raises(VaultError):
        Vault(tmp_path)


def concept(note_id, title, **kwargs):
    return note_text(note_id, title=title, type_="knowledge", kind="concept", **kwargs)


def test_same_concept_title_is_an_error_and_shared_alias_a_warning(vault, put):
    put("Sync/n-a1.md", concept("a1", "사가 패턴"))
    put("Sync/n-a2.md", concept("a2", "사가-패턴"))
    put("Sync/n-b1.md", concept("b1", "Saga (분산 트랜잭션)", aliases="[Saga]"))
    put("Sync/n-b2.md", concept("b2", "SAGA (최적화 솔버)", aliases="[SAGA]"))
    put("Sync/n-r1.md", note_text("r1", title="사가 패턴"))  # 개념이 아닌 기록의 제목은 겹쳐도 된다
    assert problems(vault, "Sync/n-a1.md") == problems(vault, "Sync/n-a2.md") == [("CONCEPT_NAME", "오류")]
    assert problems(vault, "Sync/n-b1.md") == problems(vault, "Sync/n-b2.md") == [("CONCEPT_NAME", "주의")]
    assert problems(vault, "Sync/n-r1.md") == []


def test_headings_follow_the_templates_of_the_vault(vault, put):
    mine = "### 오늘의 질문\n\n### 내가 지은 소제목\n\n#### 세부는 자유\n"
    put("Local/Study/n-a1.md", note_text("a1", source="### 받은 글의 소제목", mine=mine))
    put("Local/Study/n-a2.md", note_text("a2", kind="question", mine=mine))
    assert problems(vault, "Local/Study/n-a1.md") == []  # 템플릿이 없으면 검사하지 않는다
    put("templates/study.md", note_text("", title="{{title}}", mine="### 오늘의 질문\n"))
    assert problems(vault, "Local/Study/n-a1.md") == [("HEADING", "주의")]
    assert problems(vault, "Local/Study/n-a2.md") == []


def test_domains_follow_the_list_of_the_vault(vault, put):
    put("Local/Study/n-a1.md", note_text("a1"))
    put("Local/Study/n-a2.md", note_text("a2").replace("[Dev]", "[dev, CS]"))
    assert problems(vault, "Local/Study/n-a2.md") == []
    put("templates/domains.md", "# 대분류\n\n- Dev\n- CS\n")
    assert problems(vault, "Local/Study/n-a1.md") == []
    assert problems(vault, "Local/Study/n-a2.md") == [("DOMAIN", "주의")]


def test_concept_has_one_parent(vault, put):
    put("Sync/n-a1.md", concept("a1", "MSA"))
    put("Sync/n-a2.md", concept("a2", "DDD"))
    put("Sync/n-a3.md", concept("a3", "Saga", references="- PART_OF [[n-a1]]\n- PART_OF [[n-a1|MSA]]"))
    assert problems(vault, "Sync/n-a3.md") == []
    put("Sync/n-a3.md", concept("a3", "Saga", references="- PART_OF [[n-a1]]\n- PART_OF [[n-a2]]"))
    assert problems(vault, "Sync/n-a3.md") == [("PARENTS", "주의")]
