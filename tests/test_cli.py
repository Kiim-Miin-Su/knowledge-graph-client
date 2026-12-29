import os

import pytest
from conftest import note_text

from kgclient.cli import main
from kgclient.store import Store, StoreError
from kgclient.vault import Vault


@pytest.fixture
def run(vault, tmp_path):
    def call(*args):
        return main(["--vault", str(vault), "--state", str(tmp_path / "state"), *args])

    return call


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_preview_does_not_write(vault, put, run, tmp_path, capsys):
    put("Notes/Inbox/메모.md", "결제 취소 조건\n")
    before = snapshot(vault)
    assert run("intake") == 0
    assert snapshot(vault) == before
    assert not (tmp_path / "state").exists()
    assert "+## 내 기록" in capsys.readouterr().out


def test_apply_twice_keeps_one_note_with_one_id(vault, put, run):
    put("Notes/Inbox/메모.md", "결제 취소 조건\n")
    assert run("intake", "--apply") == 0
    first = snapshot(vault)
    assert run("intake", "--apply") == 0
    assert snapshot(vault) == first
    assert list(first) == ["Notes/Inbox/메모.md"]
    assert run("check") == 0


def test_a_memo_gets_the_form_of_a_memo(vault, put, run, capsys):
    form = "### 핵심 질문이나 떠오른 생각\n\n> [!question] 한 줄로\n> \n"
    put("templates/capture.md", note_text("", title="{{title}}", kind="capture", mine=form))
    put("Notes/Inbox/메모.md", "결제 취소 조건\n")
    assert run("intake") == 0
    assert "+### 핵심 질문이나 떠오른 생각" in capsys.readouterr().out
    assert run("intake", "--apply") == 0
    first = snapshot(vault)
    text = first["Notes/Inbox/메모.md"].decode()
    assert "## 원문\n\n결제 취소 조건\n" in text and f"## 내 기록\n{form}\n\n## 참조" in text
    assert run("intake", "--apply") == 0 and snapshot(vault) == first
    assert run("check") == 0


def test_user_edit_after_intake_is_kept(vault, put, run):
    path = put("Notes/Inbox/메모.md", "결제 취소 조건\n")
    run("intake", "--apply")
    edited = path.read_text(encoding="utf-8").replace("## 내 기록\n", "## 내 기록\n\nREADY까지만 허용한다.\n")
    path.write_text(edited, encoding="utf-8")
    run("intake", "--apply")
    assert path.read_text(encoding="utf-8") == edited


def test_problem_file_is_held_and_others_continue(vault, put, run, capsys):
    broken = put("Notes/Inbox/가.md", "---\na: [\n---\n본문\n")
    good = put("Notes/Inbox/나.md", "정상 메모\n")
    assert run("intake", "--apply") == 1
    assert broken.read_text(encoding="utf-8") == "---\na: [\n---\n본문\n"
    assert "## 원문" in good.read_text(encoding="utf-8")
    assert "정리함 1개 · 그대로 0개 · 보류 1개" in capsys.readouterr().out


def test_restore_returns_exact_bytes_and_reuses_id(vault, put, run):
    original = "\n\n# 제목\r\n섞인 줄바꿈\n\n\n".encode()
    path = put("Notes/Inbox/메모.md", original)
    run("intake", "--apply")
    converted = path.read_bytes()
    assert run("restore", "Notes/Inbox/메모.md") == 0
    assert path.read_bytes() == original
    run("intake", "--apply")
    assert path.read_bytes() == converted


def test_moved_note_id_is_not_reused_for_same_memo(vault, put, run):
    path = put("Notes/Inbox/무제.md", "test\n")
    run("intake", "--apply")
    os.replace(path, vault / "Notes/Study/옮긴 글.md")
    put("Notes/Inbox/무제.md", "test\n")
    run("intake", "--apply")
    assert len(Vault(vault).by_id) == 2


def test_restore_refuses_to_overwrite_later_edits(vault, put, run, capsys):
    path = put("Notes/Inbox/메모.md", "메모\n")
    run("intake", "--apply")
    path.write_bytes(path.read_bytes() + "내가 더 쓴 글\n".encode())
    edited = path.read_bytes()
    assert run("restore", "Notes/Inbox/메모.md") == 2
    assert path.read_bytes() == edited
    assert "덮어쓰지 않았습니다" in capsys.readouterr().err


def test_file_changed_during_processing_is_not_overwritten(vault, put, tmp_path):
    path = put("Notes/Inbox/메모.md", "새로 고친 글\n")
    store = Store(tmp_path / "state", vault.resolve())
    with pytest.raises(StoreError):
        store.replace("Notes/Inbox/메모.md", "읽었을 때의 글\n".encode(), b"new", "a1")
    assert path.read_text(encoding="utf-8") == "새로 고친 글\n"
    assert os.listdir(path.parent) == ["메모.md"]


def test_backup_folder_inside_vault_is_rejected(vault, run):
    assert main(["--vault", str(vault), "--state", str(vault / "Notes/backup"), "intake"]) == 2


def test_restore_rejects_path_outside_vault(run):
    assert run("restore", "../other.md") == 2


def test_check_reports_line_and_exit_code(vault, put, run, capsys):
    put("Notes/Study/n-a1.md", note_text("a1").replace("## 참조", "## 참고"))
    put("Notes/Inbox/초안.md", "아직 정리하지 않은 글\n")
    assert run("check") == 1
    out = capsys.readouterr().out
    assert "Notes/Study/n-a1.md:20: 오류 SECTIONS" in out
    assert "노트 2개 · 정리 대기 1개 · 오류 1건" in out


def test_vault_is_required(monkeypatch, capsys):
    monkeypatch.delenv("KG_VAULT", raising=False)
    assert main(["check"]) == 2
    assert "KG_VAULT" in capsys.readouterr().err
