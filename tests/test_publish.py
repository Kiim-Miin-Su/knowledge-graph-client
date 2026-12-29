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
    assert set(files) == {"content/index.md", "content/etc/글.md", ".kg-publish.json"}
    assert "공개할 글" in files["content/etc/글.md"]


def test_drops_private_properties(store, remote, write):
    write("글.md", article(extra='id: "n-1"\ncontext_ids: [secret-project]\nai: "external"\n'))
    push(store)
    text = public(remote)["content/etc/글.md"]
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
    assert "첫 문안" in public(remote)["content/etc/AI 글.md"]

    path.write_text(path.read_text().replace("첫 문안", "몰래 바꾼 문안"))
    push(store)
    assert "첫 문안" in public(remote)["content/etc/AI 글.md"]  # 승인한 판이 그대로 남는다


def test_waits_until_a_direct_article_stops_changing(store, remote, write):
    write("쓰는 중.md", article("반쯤 쓴 문"), recent=True)
    push(store)
    assert commits(remote) == 1
    write("쓰는 중.md", article("다 쓴 문장"))
    push(store)
    assert "다 쓴 문장" in public(remote)["content/etc/쓰는 중.md"]


def test_taking_an_article_down_removes_it_from_the_site(store, remote, write):
    write("글.md", article())
    push(store)
    write("글.md", article(flag="false"), recent=True)
    push(store)
    assert set(public(remote)) == {"content/index.md", ".kg-publish.json"}


def test_missing_publish_folder_never_empties_the_site(store, remote, write):
    path = write("글.md", article())
    push(store)
    path.unlink()
    path.parent.rmdir()
    with pytest.raises(publish.PublishError):
        push(store)
    assert "content/etc/글.md" in public(remote)


def test_same_name_in_another_spelling_keeps_the_article(store, remote, write):
    write(unicodedata.normalize("NFD", "한글.md"), article("첫 판"))
    push(store)
    write(unicodedata.normalize("NFD", "한글.md"), article("둘째 판"))
    push(store)
    assert "둘째 판" in public(remote)["content/etc/한글.md"]

    write("Kafka.md", article("카프카"))
    push(store)
    (store.vault / "Notes/Publish/Kafka.md").rename(store.vault / "Notes/Publish/kafka.md")
    push(store)
    assert [name for name in public(remote) if name.lower().endswith("kafka.md")]
    assert push(store) == "공개 변경 없음"


def test_site_follows_the_folders_of_the_vault(store, remote, write):
    write("msa/saga/보상.md", article())
    write("태그.md", article(extra="tags: [Java, MSA]\n"))
    write("깊은 태그.md", article(extra="tags: [Saga]\n"))
    write("모름.md", article(extra="tags: [개념]\n"))
    push(store)
    assert (store.vault / "Notes/Publish/msa/태그.md").is_file()  # Obsidian에서도 같은 폴더에 보인다
    assert {name for name in public(remote) if name.endswith(".md")} == {
        "content/index.md",
        "content/msa/saga/보상.md",
        "content/msa/태그.md",
        "content/msa/saga/깊은 태그.md",
        "content/etc/모름.md",
    }


def test_moved_article_keeps_its_old_addresses(store, remote, write):
    path = write("글.md", article())
    push(store)
    for folder in ("ddd", "msa/saga"):
        target = store.vault / "Notes/Publish" / folder / "글.md"
        target.parent.mkdir(parents=True)
        path = path.rename(target)
        push(store)
    files = public(remote)
    assert "content/etc/글.md" not in files and "content/ddd/글.md" not in files
    assert 'aliases: ["etc/글", "ddd/글"]' in files["content/msa/saga/글.md"]


def test_articles_from_the_first_layout_move_out_of_one_folder(store, remote, write, tmp_path):
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(remote), str(work))
    for name in ("obsidian/글.md", "obsidian/내린 글.md", "ddd/손으로 쓴 글.md"):
        (work / "content" / name).parent.mkdir(exist_ok=True)
        (work / "content" / name).write_text("예전\n")
    git(work, "add", "-A")
    git(work, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "old")
    git(work, "push", "-q", "origin", "main")
    write("ddd/글.md", article())
    push(store)
    files = public(remote)
    assert {name for name in files if name.endswith(".md")} == {"content/index.md", "content/ddd/글.md", "content/ddd/손으로 쓴 글.md"}
    assert 'aliases: ["obsidian/글"]' in files["content/ddd/글.md"]


def test_never_overwrites_a_hand_made_page(store, remote, write):
    local = store.vault / "quartz-site/content/ddd/글.md"
    local.parent.mkdir(parents=True)
    local.write_text("손으로 쓴 글\n")
    write("ddd/글.md", article())
    with pytest.raises(publish.PublishError, match="겹칩니다"):
        push(store)
    assert local.read_text() == "손으로 쓴 글\n" and commits(remote) == 1


def test_waiting_article_stays_where_it_was(store, remote, write):
    path = write("글.md", article("승인한 글", author="ai"))
    publish.run(store, approval="글.md")
    push(store)
    path.write_text(path.read_text().replace("승인한 글", "고친 글"))
    (store.vault / "Notes/Publish/ddd").mkdir()
    path.rename(store.vault / "Notes/Publish/ddd/글.md")
    push(store)
    assert "승인한 글" in public(remote)["content/etc/글.md"]
    publish.run(store, approval="글.md")
    push(store)
    assert "고친 글" in public(remote)["content/ddd/글.md"]


def test_same_filename_in_two_folders_is_refused(store, remote, write):
    write("ddd/글.md", article())
    write("msa/글.md", article())
    with pytest.raises(publish.PublishError, match="겹칩니다"):
        push(store)


def test_interrupted_copy_is_finished_next_time(store, write, monkeypatch):
    write("ddd/글.md", article())
    original = publish.atomic_write

    def stop(path, data):
        if path.suffix == ".md":
            raise OSError("디스크")
        original(path, data)

    monkeypatch.setattr(publish, "atomic_write", stop)
    with pytest.raises(OSError):
        publish.run(store)
    monkeypatch.setattr(publish, "atomic_write", original)
    publish.run(store)
    assert (store.vault / "quartz-site/content/ddd/글.md").is_file()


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
