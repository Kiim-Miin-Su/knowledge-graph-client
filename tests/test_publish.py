"""공개 폴더의 승인된 글만 나가고, 실패하면 사이트를 건드리지 않는지 확인한다. 원격은 임시 bare 저장소다."""
import os
import subprocess
import time
import unicodedata

import pytest

from kgclient import cli, publish
from kgclient.store import Store
from kgclient.vault import Vault


def article(body="공개할 글", *, author="user", flag="true", extra=""):
    return f'---\ntitle: "글"\nauthored_by: {author}\npublish: {flag}\n{extra}---\n{body}\n'


def git(folder, *arguments):
    result = subprocess.run(["git", *arguments], cwd=folder, check=True, capture_output=True, text=True)
    return result.stdout


@pytest.fixture
def store(vault, tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "REMOTE", str(tmp_path / "없는 저장소.git"))  # 실수로도 진짜 저장소에 올리지 않는다
    (vault / "Notes/Publish").mkdir()
    (vault / "quartz-site").mkdir()
    (vault / "quartz-site/quartz.config.yaml").write_text("{}\n")
    return Store(tmp_path / "state", vault)


@pytest.fixture
def remote(store, tmp_path, monkeypatch):
    seed, bare = tmp_path / "seed", tmp_path / "remote.git"
    (seed / "content").mkdir(parents=True)
    (seed / "content/index.md").write_text("홈\n")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "seed")
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    monkeypatch.setattr(publish, "REMOTE", str(bare))
    return bare


@pytest.fixture
def write(put):
    """다 쓰고 한참 지난 글을 둔다. recent면 방금 고친 글이다."""

    def save(name, text, recent=False):
        path = put(f"Notes/Publish/{name}", text)
        if not recent:
            past = time.time() - publish.QUIET_SECONDS - 60
            os.utime(path, (past, past))
        return path

    return save


def push(store):
    return publish.run(store, push=True)


def public(bare):
    names = git(bare, "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "main").splitlines()
    return {name: git(bare, "show", f"main:{name}") for name in names}


def commits(bare):
    return int(git(bare, "rev-list", "--count", "main"))


def test_pushes_only_the_publish_folder(store, remote, write, put):
    write("글.md", article())
    write("초안.md", article("초안", flag="false"))
    write("빈 글.md", article(""))
    put("Notes/Study/비공개.md", article("다른 폴더의 글"))
    put("Notes/Chats/대화.md", article("대화 기록"))
    push(store)
    files = public(remote)
    assert set(files) == {"content/index.md", "content/obsidian/글.md"}
    assert "공개할 글" in files["content/obsidian/글.md"]


def test_drops_private_properties(store, remote, write):
    write("글.md", article(extra='id: "n-1"\ncontext_ids: [secret-project]\nai: "external"\n'))
    push(store)
    text = public(remote)["content/obsidian/글.md"]
    assert "n-1" not in text and "secret-project" not in text and "authored_by" not in text


@pytest.mark.parametrize(
    "text",
    [
        article(extra='ai: "off"\n'),
        article(extra='source_id: "chat:claude:1"\n'),
        article("[열기](file:///tmp/a.md)"),
        article("메일은 someone@example.com"),
        article(author="unknown"),
    ],
)
def test_holds_everything_when_a_public_file_looks_private(store, remote, write, text):
    write("괜찮은 글.md", article())
    write("문제.md", text)
    with pytest.raises(publish.PublishError):
        push(store)
    assert set(public(remote)) == {"content/index.md"}


def test_ai_text_waits_for_approval_of_that_exact_text(store, remote, write):
    path = write("AI 글.md", article("첫 문안", author="ai"))
    assert "승인 대기: AI 글.md" in publish.run(store)
    push(store)
    assert commits(remote) == 1

    publish.run(store, approval="AI 글.md")
    push(store)
    assert "첫 문안" in public(remote)["content/obsidian/AI 글.md"]

    path.write_text(path.read_text().replace("첫 문안", "몰래 바꾼 문안"))
    push(store)
    assert "첫 문안" in public(remote)["content/obsidian/AI 글.md"]  # 승인한 판이 그대로 남는다


def test_waits_until_a_direct_article_stops_changing(store, remote, write):
    write("쓰는 중.md", article("반쯤 쓴 문"), recent=True)
    push(store)
    assert commits(remote) == 1
    write("쓰는 중.md", article("다 쓴 문장"))
    push(store)
    assert "다 쓴 문장" in public(remote)["content/obsidian/쓰는 중.md"]


def test_taking_an_article_down_removes_it_from_the_site(store, remote, write):
    write("글.md", article())
    push(store)
    write("글.md", article(flag="false"), recent=True)
    push(store)
    assert set(public(remote)) == {"content/index.md"}


def test_missing_publish_folder_never_empties_the_site(store, remote, write):
    path = write("글.md", article())
    push(store)
    path.unlink()
    path.parent.rmdir()
    with pytest.raises(publish.PublishError):
        push(store)
    assert "content/obsidian/글.md" in public(remote)


def test_same_name_in_another_spelling_keeps_the_article(store, remote, write):
    write(unicodedata.normalize("NFD", "한글.md"), article("첫 판"))
    push(store)
    write(unicodedata.normalize("NFD", "한글.md"), article("둘째 판"))
    push(store)
    assert "둘째 판" in public(remote)["content/obsidian/한글.md"]

    write("Kafka.md", article("카프카"))
    push(store)
    (store.vault / "Notes/Publish/Kafka.md").rename(store.vault / "Notes/Publish/kafka.md")
    push(store)
    assert [name for name in public(remote) if name.lower().endswith("kafka.md")]
    assert push(store) == "공개 변경 없음"


def test_does_not_push_again_without_a_change(store, remote, write):
    write("글.md", article())
    push(store)
    count = commits(remote)
    assert push(store) == "공개 변경 없음"
    assert commits(remote) == count


def test_keeps_other_pages_of_the_site(store, remote, write):
    local = store.vault / "quartz-site/content/index.md"
    local.parent.mkdir()
    local.write_text("직접 만든 홈\n")
    write("글.md", article())
    push(store)
    assert local.read_text() == "직접 만든 홈\n"
    assert public(remote)["content/index.md"] == "홈\n"


def test_failed_push_is_tried_again_with_the_same_message(store, write):
    write("글.md", article())
    reasons = []
    for _ in range(2):
        with pytest.raises(publish.PublishError) as error:
            push(store)
        reasons.append(str(error.value))
    assert reasons[0] == reasons[1]  # 같은 이유는 로그에 한 번만 남는다


def test_public_folders_are_not_personal_notes(store, write, put):
    write("글.md", article())
    put("Notes/Templates/공개 글.md", article("", extra=""))
    assert [note.relative for note in Vault(store.vault).notes] == []


def test_auto_publish_is_off_until_turned_on(store, tmp_path, capsys):
    base = ["--vault", str(store.vault), "--state", str(store.folder), "publish"]
    assert not publish.enabled(store)
    assert cli.main([*base, "--enable-auto"]) == 0 and publish.enabled(store)
    assert cli.main([*base, "--disable-auto"]) == 0 and not publish.enabled(store)
