"""폴더를 정하지 않은 공개 글이 맞는 주제 폴더로 가고, 한 번 정한 뒤에는 그대로 있는지 확인한다."""
import os
import time

import pytest

from conftest import note_text
from kgclient import publish
from kgclient.concept import Registry, register
from kgclient.store import Store

CONCEPTS = [
    ("n-msa", "MSA (마이크로서비스 아키텍처)", '["MSA"]', "Dev", None),
    ("n-saga", "MSA · Saga 패턴", '["Saga", "사가 패턴"]', "Dev", "n-msa"),
    ("n-redis", "레디스", '["Redis"]', "Dev", None),
    ("n-embedding", "임베딩", '["Embedding"]', "AI", None),
]


@pytest.fixture
def store(vault, tmp_path, monkeypatch, put):
    monkeypatch.setattr(publish, "REMOTE", str(tmp_path / "없는 저장소.git"))
    put("quartz-site/quartz.config.yaml", "{}\n")
    put("templates/domains.md", "# 대분류\n\n- Dev\n- CS\n- Math\n- AI\n")
    for id_, title, aliases, domain, parent in CONCEPTS:
        text = note_text(
            id_, title=title, type_="knowledge", kind="concept", aliases=aliases, ai="external",
            references=f"- PART_OF [[{parent}]]" if parent else "",
        )
        put(f"Notes/Concepts/{id_}.md", text.replace("domains: [Dev]", f"domains: [{domain}]"))
    store = Store(tmp_path / "state", vault)
    with Registry(store, write=True) as registry:
        register(store, registry, [], True)
    for name, title in (("msa/msa.md", "MSA (마이크로서비스 아키텍처)"), ("msa/gateway.md", "주소 찾기"), ("jpa/entity.md", "엔티티")):
        put(f"Notes/Publish/{name}", article(title))
    return store


def article(title, body="본문", extra=""):
    return f'---\ntitle: "{title}"\nauthored_by: user\npublish: true\n{extra}---\n{body}\n'


@pytest.fixture
def place(store, put):
    """맨 위에 글을 두고 공개한 뒤, 그 글이 놓인 폴더를 준다."""

    def save(title, body="본문", extra="", recent=False):
        path = put("Notes/Publish/새 글.md", article(title, body, extra))
        if not recent:
            past = time.time() - publish.QUIET_SECONDS - 60
            os.utime(path, (past, past))
        publish.run(store)
        folder = store.vault / "Notes/Publish"
        (found,) = folder.rglob("새 글.md")
        return found.parent.relative_to(folder).as_posix()

    return save


@pytest.mark.parametrize(
    "title, body, extra, expected",
    [
        ("무제", "본문", "tags: [Java, JPA]\n", "jpa"),
        ("MSA · 배포 순서", "본문", "", "msa"),
        ("Saga를 써 본 기록", "본문", "", "msa"),  # Saga 폴더가 없으니 상위 개념을 따른다
        ("JPA에서 지연 로딩", "MSA MSA MSA", "", "jpa"),  # 제목이 본문보다 먼저다
        ("무제", "- STUDIES [[msa|MSA]]", "", "msa"),
        ("무제", "사가 패턴을 봤다. Saga는 되돌린다.", "", "msa"),
        ("무제", "자세한 것은 [[gateway]]에 있다.", "", "msa"),
        ("Redis로 캐시 만들기", "본문", "", "redis"),  # 등록한 개념이면 새 폴더를 만든다
        ("임베딩 고르기", "본문", "", "ai"),
        ("무제", "본문", "domains: [Dev, Math]\n", "math"),
    ],
)
def test_finds_the_folder(place, title, body, extra, expected):
    assert place(title, body, extra) == expected


@pytest.mark.parametrize(
    "title, body",
    [
        ("오늘 배운 것", "본문"),
        ("무제", "MSA를 한 번 언급했다"),
        ("무제", "MSA MSA JPA JPA"),
        ("무제", "```\nMSA MSA MSA\n```"),
        ("main 함수", "domain과 email"),  # 'AI'가 들어 있는 낱말이 아니다
    ],
)
def test_leaves_an_article_without_enough_evidence(store, place, title, body):
    assert place(title, body) == "."
    assert (store.vault / "quartz-site/content/etc/새 글.md").is_file()


def test_keeps_the_folder_when_the_text_changes(store, place):
    assert place("MSA 이야기") == "msa"
    path = store.vault / "Notes/Publish/msa/새 글.md"
    assert time.time() - path.stat().st_mtime > publish.QUIET_SECONDS  # 옮겨도 방금 고친 글이 되지 않는다
    path.write_text(article("JPA 이야기", "JPA JPA"))
    past = time.time() - publish.QUIET_SECONDS - 60
    os.utime(path, (past, past))
    publish.run(store)
    assert "JPA 이야기" in (store.vault / "quartz-site/content/msa/새 글.md").read_text()


def test_keeps_the_folder_chosen_by_the_writer(store, put):
    path = put("Notes/Publish/회고/글.md", article("MSA 이야기", "MSA MSA"))
    past = time.time() - publish.QUIET_SECONDS - 60
    os.utime(path, (past, past))
    publish.run(store)
    assert path.is_file() and (store.vault / "quartz-site/content/회고/글.md").is_file()


def test_does_not_move_an_article_still_being_written(place):
    assert place("MSA 이야기", recent=True) == "."


def test_hidden_concept_never_names_a_public_folder(store, put, place):
    put("Notes/Concepts/n-secret.md", note_text("n-secret", title="Bluebird", type_="knowledge", kind="concept", ai="off"))
    with Registry(store, write=True) as registry:
        register(store, registry, [], True)
    assert place("Bluebird 정리") == "."
