from __future__ import annotations

import argparse
import difflib
import os
import sys
import uuid
from pathlib import Path

from kgclient.intake import convert
from kgclient.rules import ERROR, Problem
from kgclient.store import Store, StoreError
from kgclient.vault import Vault, VaultError

_PREVIEW_ID = "00000000-0000-0000-0000-000000000000"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.vault:
        print("Vault 폴더를 --vault 또는 환경 변수 KG_VAULT로 지정해 주세요", file=sys.stderr)
        return 2
    try:
        vault = Vault(Path(args.vault))
        if args.command == "check":
            return check(vault)
        store = Store(Path(args.state), vault.root)
        if args.command == "intake":
            return intake(vault, store, args.apply)
        return restore(vault, store, args.path)
    except (VaultError, StoreError, OSError) as error:
        print(f"중단: {error}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kg", description="Obsidian 노트 검증과 수집함 정리")
    parser.add_argument("--vault", default=os.environ.get("KG_VAULT"), help="Vault 폴더 (기본값: KG_VAULT)")
    parser.add_argument(
        "--state",
        default=os.environ.get("KG_STATE", "~/.knowledge-graph-client"),
        help="원본 백업을 둘 Vault 밖의 폴더 (기본값: KG_STATE 또는 ~/.knowledge-graph-client)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Local과 Sync의 노트를 검사한다. 파일은 바꾸지 않는다")
    command = commands.add_parser("intake", help="수집함 메모를 노트로 정리한다. 기본은 미리보기다")
    command.add_argument("--apply", action="store_true", help="원본을 백업하고 실제로 저장한다")
    command = commands.add_parser("restore", help="정리하기 전 내용으로 되돌린다")
    command.add_argument("path", help="Vault 기준 경로. 예: Local/Inbox/메모.md")
    return parser


def check(vault: Vault) -> int:
    vault.check()
    drafts = [note for note in vault.notes if note.is_draft]
    errors = warnings = 0
    for note in vault.notes:
        _print_problems(note.relative, note.problems)
        errors += sum(p.level == ERROR for p in note.problems)
        warnings += sum(p.level != ERROR for p in note.problems)
    print(f"노트 {len(vault.notes)}개 · 정리 대기 {len(drafts)}개 · 오류 {errors}건 · 주의 {warnings}건")
    return 1 if errors else 0


def intake(vault: Vault, store: Store, apply: bool) -> int:
    changed = unchanged = held = 0
    for note in (n for n in vault.notes if n.in_inbox):
        if note.id and len(vault.by_id[note.id]) > 1:
            _print_problems(note.relative, [Problem("DUPLICATE_ID", "같은 id가 다른 파일에도 있습니다")])
            held += 1
            continue
        note_id = _PREVIEW_ID
        if apply:
            previous = store.previous_id(note.relative, note.data)
            note_id = previous if previous and previous not in vault.by_id else str(uuid.uuid4())
        result = convert(note.data, note_id)
        problems = result.problems
        if result.data is not None and apply:
            try:
                store.replace(note.relative, note.data, result.data, note_id)
            except StoreError as error:
                problems = [Problem("NOT_SAVED", str(error))]
        if problems:
            _print_problems(note.relative, problems)
            held += 1
        elif result.data is None:
            unchanged += 1
        else:
            changed += 1
            if apply:
                print(f"저장 {note.relative} (id {note_id})")
            else:
                _print_diff(note.relative, note.data, result.data)
    action = "정리함" if apply else "정리 예정"
    print(f"{action} {changed}개 · 그대로 {unchanged}개 · 보류 {held}개")
    if changed and not apply:
        print("아직 저장하지 않았습니다. 저장하려면 --apply를 붙여 다시 실행하세요")
    return 1 if held else 0


def restore(vault: Vault, store: Store, relative: str) -> int:
    path = (vault.root / relative).resolve()
    if vault.root not in path.parents:
        raise StoreError("Vault 안의 경로만 되돌릴 수 있습니다")
    backup = store.restore(path.relative_to(vault.root).as_posix())
    print(f"되돌림 {relative} (백업 {backup})")
    return 0


def _print_problems(relative: str, problems: list[Problem]) -> None:
    for problem in problems:
        print(f"{relative}:{problem.line}: {problem.level} {problem.code} {problem.message}")


def _print_diff(relative: str, before: bytes, after: bytes) -> None:
    new = after.decode("utf-8").replace(_PREVIEW_ID, "(저장할 때 발급)")
    print(
        "\n".join(
            difflib.unified_diff(
                before.decode("utf-8").split("\n"), new.split("\n"), f"{relative} (지금)", f"{relative} (정리 후)", lineterm=""
            )
        )
    )
