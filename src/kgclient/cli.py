from __future__ import annotations

import argparse
import difflib
import json
import os
import sqlite3
import sys
import time
import uuid
import webbrowser
from contextlib import closing, nullcontext
from datetime import date
from pathlib import Path

from kgclient import chat, chat_files, chat_writer, coach, concept, learning, propose, publish, review, service
from kgclient.coach import CoachError
from kgclient.concept import ConceptError, Registry
from kgclient.index import Index
from kgclient.intake import Conversion, convert
from kgclient.propose import ProposeError
from kgclient.pull import Hold, State, apply, exclusive, pull
from kgclient.rules import ERROR, WARNING, Problem
from kgclient.server import Server, ServerError, keychain_token
from kgclient.search import excerpt, search
from kgclient.service import ServiceError
from kgclient.source import SourceError
from kgclient.store import Store, StoreError
from kgclient.vault import GOALS, Vault, VaultError, vault_root

_PREVIEW_ID = "00000000-0000-0000-0000-000000000000"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "service" and args.action != "install":
        try:
            return switch(args.action)
        except (ServiceError, OSError) as error:
            print(f"중단: {error}", file=sys.stderr)
            return 2
    if not args.vault:
        print("Vault 폴더를 --vault 또는 환경 변수 KG_VAULT로 지정해 주세요", file=sys.stderr)
        return 2
    try:
        root = vault_root(Path(args.vault))
        store = Store(Path(args.state), root)
        if args.command == "check":
            return check(Vault(root), store, args.json)
        if args.command == "search":
            return find(store, " ".join(args.query), args.limit, args.ai, args.exact)
        if args.command == "mcp":
            return serve(store, args.propose)
        if args.command == "concept":
            return concepts(store, args)
        if args.command == "propose":
            return propose_links(store)
        if args.command == "review":
            return review_changes(store, args.done)
        if args.command == "intake":
            return intake(Vault(root), store, args.apply)
        if args.command == "restore":
            return restore(store, args.path)
        if args.command == "pull":
            return pull_changes(store, args.server, args.watch)
        if args.command == "chat":
            return chats(store, args)
        if args.command == "publish":
            try:
                print(publish.run(store, push=args.push, approval=args.approve, auto=args.auto))
            except publish.ERRORS as error:
                print(f"공개 반영 보류: {error}", file=sys.stderr)
                return 2
            return 0
        if args.command == "learning":
            return learn(store, args)
        if args.command == "service":
            service.install(root, store.folder, args.server_dir, args.chat, args.learning, args.ssh)
            return show_status()
        return held(store, args.take, args.drop)
    except KeyboardInterrupt:
        return 0
    except (VaultError, StoreError, ServerError, ServiceError, Hold, SourceError, ConceptError, ProposeError, CoachError, OSError, sqlite3.Error) as error:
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
    command = commands.add_parser("check", help="Notes의 노트를 검사한다. 파일은 바꾸지 않는다")
    command.add_argument("--json", action="store_true", help="프로그램이 읽을 수 있게 출력한다")
    command = commands.add_parser("intake", help="수집함 메모를 노트로 정리한다. 기본은 미리보기다")
    command.add_argument("--apply", action="store_true", help="원본을 백업하고 실제로 저장한다")
    command = commands.add_parser("restore", help="정리하기 전 내용으로 되돌린다")
    command.add_argument("path", help="Vault 기준 경로. 예: Notes/Inbox/메모.md")
    command = commands.add_parser("search", help="내 노트를 찾는다. 연결된 노트도 두 단계까지 찾는다")
    command.add_argument("query", nargs="+", metavar="찾을말")
    command.add_argument("--limit", type=int, default=10, help="보여줄 노트 수 (기본값: 10)")
    command.add_argument("--exact", action="store_true", help="적은 그대로 이어진 글자만 찾는다")
    command.add_argument("--ai", action="store_true", help="AI 앱에 보이는 노트에서만 찾는다")
    command = commands.add_parser("mcp", help="AI 앱이 노트를 검색하도록 연결한다. AI 앱이 직접 실행한다")
    command.add_argument("--propose", action="store_true", help="AI 앱이 연결과 새 개념 후보를 노트에 적을 수 있게 한다")
    command = commands.add_parser("concept", help="분류에 쓸 개념을 보고 등록한다")
    actions = command.add_subparsers(dest="action", required=True)
    action = actions.add_parser("list", help="개념의 이름, 대분류, 상위 개념과 등록 상태를 보여준다")
    action.add_argument("--ai", action="store_true", help="AI에 보이는 개념만 보여준다")
    action.add_argument("--json", action="store_true", help="프로그램이 읽을 수 있게 출력한다")
    action = actions.add_parser("add", help="새 개념을 만들어 등록한다. 기본은 미리보기다")
    action.add_argument("name", metavar="이름")
    action.add_argument("--alias", action="append", default=[], metavar="별칭", help="여러 번 적을 수 있다")
    action.add_argument("--domain", action="append", default=[], metavar="대분류", help="생략하면 상위 개념을 따른다")
    action.add_argument("--part-of", metavar="상위개념", help="상위 개념의 이름이나 ID")
    action.add_argument("--apply", action="store_true", help="실제로 만들고 등록한다")
    action = actions.add_parser("register", help="직접 만들거나 구조를 고친 개념을 검사해 등록한다. 기본은 미리보기다")
    action.add_argument("names", nargs="*", metavar="개념", help="이름이나 ID. 생략하면 등록하지 않은 개념 모두")
    action.add_argument("--apply", action="store_true", help="실제로 등록한다")
    commands.add_parser("propose", help="AI가 고른 연결을 검사해 노트에 적는다. 제안은 표준 입력의 JSON으로 받는다")
    command = commands.add_parser("review", help="지난번에 함께 본 뒤 바뀐 노트와 빠진 것을 보여준다. 노트는 바꾸지 않는다")
    command.add_argument("--done", nargs="*", metavar="노트", help="본 것으로 표시한다. ID나 경로를 적고, 생략하면 보여준 노트 모두")
    command = commands.add_parser("pull", help="서버가 수집한 메모를 Notes/Inbox에 받는다")
    command.add_argument("--server", default=os.environ.get("KG_SERVER", "http://127.0.0.1:8080"), help="서버 주소")
    command.add_argument("--watch", type=int, metavar="초", help="멈출 때까지 이 간격으로 되풀이한다")
    command = commands.add_parser("held", help="자동으로 반영하지 않고 보류한 변경을 보여준다")
    choice = command.add_mutually_exclusive_group()
    choice.add_argument("--take", metavar="ID", help="받은 원문으로 바꾼다. 지금 파일은 백업한다")
    choice.add_argument("--drop", metavar="ID", help="받은 원문을 버리고 지금 노트를 그대로 둔다")
    command = commands.add_parser("chat", help="Claude Code, Codex와 나눈 대화를 학습 기록으로 남긴다")
    actions = command.add_subparsers(dest="action", required=True)
    action = actions.add_parser("hook", help="두 도구가 직접 실행한다. 질문과 답을 모으고 관련 노트를 알려 준다")
    action.add_argument("--from", dest="tool", choices=sorted(chat.TOOLS), required=True)
    action = actions.add_parser("write", help="한동안 멈춘 대화를 요약해 노트로 저장한다. 그 도구의 사용량을 쓴다")
    action.add_argument("--idle", type=int, default=10, metavar="분", help="이만큼 멈춘 대화만 정리한다 (기본값: 10)")
    action.add_argument("--watch", type=int, metavar="초", help="멈출 때까지 이 간격으로 되풀이한다")
    actions.add_parser("status", help="기다리는 대화와 정리한 결과를 보여준다")
    command = commands.add_parser("publish", help="공개용 Obsidian 원고를 Quartz에 반영한다")
    options = command.add_mutually_exclusive_group()
    options.add_argument("--enable-auto", dest="auto", action="store_const", const=True, help="대화 기록 작업에서 자동 반영 켜기")
    options.add_argument("--disable-auto", dest="auto", action="store_const", const=False, help="대화 기록 작업에서 자동 반영 끄기")
    options.add_argument("--push", action="store_true", help="공개 원고의 변경을 GitHub에 올리기")
    options.add_argument("--approve", metavar="파일명", help="사용자가 승인한 AI 원고를 공개 대상으로 표시")
    command = commands.add_parser("learning", help="학습 현황을 서버로 보내 화면에서 보고, 코칭의 진행을 남긴다")
    actions = command.add_subparsers(dest="action", required=True)
    action = actions.add_parser("send", help="노트를 세어 결과를 보낸다. 노트의 글은 보내지 않는다")
    action.add_argument("--coach", action="store_true", help="마지막 추천에서 한 주가 지났으면 Claude Code로 새 추천을 고른다. 사용량을 쓴다")
    action.add_argument("--watch", type=int, metavar="초", help="멈출 때까지 이 간격으로 확인해 달라졌을 때만 보낸다")
    opening = actions.add_parser("open", help="학습 코칭 화면을 브라우저에서 연다")
    status = actions.add_parser("status", help="지금 코칭과 마지막으로 보낸 결과를 보여준다")
    for action in (action, opening, status):
        action.add_argument("--server", default=os.environ.get("KG_SERVER", "http://127.0.0.1:8080"), help="서버 주소")
    for name, what in (("log", "한 것을"), ("done", "끝낸 결과를"), ("skip", "건너뛴 이유를")):
        action = actions.add_parser(name, help=f"지금 코칭에 {what} 남긴다")
        action.add_argument("text", nargs="+", metavar="글")
    command = commands.add_parser("service", help="macOS에 로그인하면 자동으로 켜지게 하고, 켜고 끈다")
    actions = command.add_subparsers(dest="action", required=True)
    action = actions.add_parser("install", help="자동 실행을 등록하고 바로 켠다")
    where = action.add_mutually_exclusive_group()
    where.add_argument("--server-dir", type=Path, metavar="폴더", help="이 Mac에서 서버도 켤 때 knowledge-graph-sync 폴더")
    where.add_argument("--ssh", metavar="접속이름", help="서버가 다른 곳에 있을 때, SSH 통로를 열 ~/.ssh/config의 Host 이름")
    action.add_argument("--chat", action="store_true", help="AI 대화도 10분마다 확인해 노트로 정리한다")
    action.add_argument("--learning", action="store_true", help="학습 현황도 10분마다 확인해 보내고, 한 주에 한 번 추천을 고른다")
    actions.add_parser("start", help="지금 켠다")
    actions.add_parser("stop", help="지금 끈다. 다음에 로그인하면 다시 켜진다")
    actions.add_parser("status", help="켜져 있는지 보여준다")
    actions.add_parser("uninstall", help="끄고 자동 실행도 해제한다")
    return parser


def check(vault: Vault, store: Store, as_json: bool) -> int:
    vault.check()
    with Registry(store) as registry:
        for found in concept.concepts(vault, registry):
            if found.status != concept.REGISTERED:
                message = f"{found.status} 개념이라 분류와 AI의 선택에 쓰지 않습니다. 맞으면 kg concept register {found.id}"
                found.note.problems.append(Problem("UNREGISTERED", message, level=WARNING))
    drafts = [note for note in vault.notes if note.is_draft]
    if as_json:
        problems = [
            {"path": note.relative, "note_id": note.id, "line": p.line, "level": p.level, "code": p.code, "message": p.message}
            for note in vault.notes
            for p in note.problems
        ]
        report = {"notes": len(vault.notes), "drafts": [note.relative for note in drafts], "problems": problems}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if any(problem["level"] == ERROR for problem in problems) else 0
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
        if result.data is not None:
            result = Conversion(vault.with_form(result.data))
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


def restore(store: Store, relative: str) -> int:
    path = (store.vault / relative).resolve()
    if store.vault not in path.parents:
        raise StoreError("Vault 안의 경로만 되돌릴 수 있습니다")
    backup = store.restore(path.relative_to(store.vault).as_posix())
    print(f"되돌림 {relative} (백업 {backup})")
    return 0


def find(store: Store, query: str, limit: int, ai: bool, exact: bool) -> int:
    with Index(store) as index:
        hits = search(index, query, max(1, limit), external=ai, exact=exact)
    for number, hit in enumerate(hits, 1):
        print(f"{number}. {hit.title}{'' if hit.reviewed else ' (미검토)'}")
        if hit.via:
            print(f"   연결: {' > '.join(hit.via)} > 이 노트")
        for passage in hit.passages:
            text = " ".join(excerpt(passage.text, query, 160).split())
            print(f"   {passage.section + ': ' if passage.section else ''}{text}")
        print(f"   {hit.path}{f':{hit.passages[0].line}' if hit.passages else ''}")
    if not hits:
        print("찾은 노트가 없습니다" + (". AI 앱에는 ai가 external인 노트만 보입니다" if ai else ""))
    return 0


def concepts(store: Store, args: argparse.Namespace) -> int:
    if args.action == "list":
        with Registry(store) as registry:
            found = concept.describe(concept.concepts(Vault(store.vault), registry, external=args.ai))
        if args.json:
            print(json.dumps(found, ensure_ascii=False, indent=2))
            return 0
        titles = {item["id"]: item["title"] for item in found}
        for item in found:
            names = f" ({', '.join(item['aliases'])})" if item["aliases"] else ""
            above = f" · 상위 {titles[item['parent']]}" if item["parent"] else ""
            print(f"{item['status']} {item['title']}{names} · {', '.join(item['domains']) or '대분류 없음'}{above} · {item['id']}")
        print(f"개념 {len(found)}개")
        return 0
    failed = False
    with exclusive(store) if args.apply else nullcontext(), Registry(store, write=args.apply) as registry:
        if args.action == "add":
            note_id, made = concept.add(store, registry, args.name, args.alias, args.domain, args.part_of, args.apply)
            above = f" · 상위 {args.part_of}" if args.part_of else ""
            print(f"{'등록함' if args.apply else '등록 예정'} {made.title} · {', '.join(made.domains) or '대분류 없음'}{above}")
            if args.apply:
                print(f"{concept.FOLDER}/n-{note_id}.md")
        else:
            for found, reasons in concept.register(store, registry, args.names, args.apply):
                failed |= bool(reasons)
                action = "보류" if reasons else "등록함" if args.apply else "등록 예정"
                print("\n  ".join([f"{action} {found.structure.title} ({found.id})", *reasons]))
    if not args.apply:
        print("아직 저장하지 않았습니다. 사용자가 확인한 뒤 --apply를 붙여 다시 실행하세요")
    return 1 if failed else 0


def propose_links(store: Store) -> int:
    try:
        value = json.load(sys.stdin)
    except ValueError as error:
        raise ProposeError("표준 입력에 JSON이 필요합니다") from error
    with exclusive(store), Registry(store, write=True) as registry:
        results = propose.propose(store, registry, *propose.parse(value))
    for result in results:
        print(f"{result.action} {result.item}" + (f": {result.detail}" if result.detail else ""))
    return 1 if any(result.action == propose.HELD for result in results) else 0


def review_changes(store: Store, done: list[str] | None) -> int:
    with closing(State(store)) as state:
        with Registry(store) as registry:
            found = review.changed(Vault(store.vault), state, registry)
        # AI가 명령을 대신 실행하면 출력이 터미널이 아니다. 그때는 숨긴 노트의 제목을 보여 주지 않는다.
        items = [item for item in found.items if item.visible or sys.stdout.isatty()]
        if done is not None:
            chosen = [item for item in items if not done or {item.key, item.note.relative} & set(done)]
            if done and len(chosen) != len(set(done)):
                raise StoreError("바뀐 노트 목록에 없는 노트가 있습니다. kg review로 다시 확인해 주세요")
            for item in chosen:
                state.save_seen(item.key, review.fingerprint(item.note))
            print(f"본 것으로 표시함 {len(chosen)}개")
            return 0
    for item in items:
        print(f"{item.note.doc.title or '(제목 없음)'}{'' if item.visible else ' · AI에 숨김'}\n  {item.note.relative}")
        for missing in item.missing:
            print(f"  - {missing.detail}")
        if item.blanks:
            print(f"  내 기록의 빈 칸: {', '.join(item.blanks)}")
    print(f"바뀐 노트 {len(items)}개 · 빠진 것이 있는 노트 {sum(bool(item.missing) for item in items)}개")
    if found.hidden and not sys.stdout.isatty():
        print(f"AI에 숨긴 노트 중 빠진 것이 있는 노트 {found.hidden}개. 제목은 터미널에서 직접 실행하면 보입니다")
    if found.writing:
        print(f"방금 고친 노트 {found.writing}개는 마지막 저장 뒤 10분이 지나면 봅니다")
    return 0


def serve(store: Store, propose: bool) -> int:
    try:
        from kgclient.mcp_server import build
    except ModuleNotFoundError:
        print("AI 앱 연결에는 Python 3.11 이상과 추가 설치가 필요합니다: pip install -e '.[mcp]'", file=sys.stderr)
        return 2
    build(store, propose).run(transport="stdio")
    return 0


def _connect(url: str) -> Server:
    token = os.environ.get("KG_TOKEN") or keychain_token()
    if not token:
        raise ServerError("기기 토큰이 없습니다. Keychain 또는 KG_TOKEN에 저장해 주세요")
    return Server(url, token)


def pull_changes(store: Store, url: str, interval: int | None) -> int:
    server = _connect(url)
    if interval is not None and interval < 1:
        raise ServerError("--watch 간격은 1초 이상이어야 합니다")
    last_error = None
    while True:
        try:
            with exclusive(store):
                state = State(store)
                try:
                    outcomes = pull(store, state, server)
                finally:
                    state.close()
        except (ServerError, StoreError) as error:
            if interval is None:
                raise
            if str(error) != last_error:  # 서버가 꺼져 있는 동안 같은 줄이 쌓이지 않게 한다
                print(f"다음 차례에 다시 시도합니다: {error}", file=sys.stderr, flush=True)
            last_error = str(error)
            time.sleep(interval)
            continue
        last_error = None
        for outcome in outcomes:
            print(f"{outcome.action} {outcome.note_id} {outcome.detail}", flush=True)
        waiting = sum(outcome.action == "보류" for outcome in outcomes)
        if interval is None:
            print(f"변경 {len(outcomes)}건 · 보류 {waiting}건" + (" (kg held로 확인)" if waiting else ""))
            return 1 if waiting else 0
        time.sleep(interval)


def chats(store: Store, args: argparse.Namespace) -> int:
    if args.action == "hook":
        return chat_hook(store, args.tool)
    if args.action == "status":
        waiting, counts, failed = chat_writer.status(store)
        print(" · ".join([f"기다림 {waiting}개", *(f"{action} {count}개" for action, count in sorted(counts.items()))]))
        for name, reason in failed:
            print(f"실패, 다시 시도함 {name}: {reason}")
        unread = chat_files.problems(store)
        for name, reason in unread.items():
            print(f"대화 파일을 읽지 못함 {name}: {reason}")
        return 1 if failed or unread else 0
    last_publish_error = None
    while True:
        if args.watch is not None:
            try:
                if publish.enabled(store):
                    result = publish.run(store, push=True)
                    if result != "공개 변경 없음":
                        print(result, flush=True)
                last_publish_error = None
            except publish.ERRORS as error:
                if last_publish_error != str(error):
                    print(f"공개 반영 보류: {error}", file=sys.stderr, flush=True)
                last_publish_error = str(error)
        with exclusive(store, "chat.lock"):
            for line in chat_files.catch_up(store, args.idle):
                print(line, flush=True)
            for outcome in chat_writer.write(store, args.idle):
                print(f"{outcome.action} {outcome.session} {outcome.detail}", flush=True)
        if args.watch is None:
            return 0
        time.sleep(max(60, args.watch))


def chat_hook(store: Store, tool: str) -> int:
    """기록에 실패해도 대화를 막지 않는다. 이유는 로그에만 남긴다."""
    output = {}
    try:
        event = json.load(sys.stdin)
        related = chat.receive(store, tool, event)
        if related:
            output = {"hookSpecificOutput": {"hookEventName": event["hook_event_name"], "additionalContext": related}}
    except Exception as error:
        with open(chat.spool(store) / "hook.log", "a", encoding="utf-8") as log:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {tool} {type(error).__name__}: {error}", file=log)
    print(json.dumps(output, ensure_ascii=False))
    return 0


def learn(store: Store, args: argparse.Namespace) -> int:
    if args.action == "send":
        return send_learning(store, args)
    if args.action == "open":
        link = _connect(args.server).login_link()
        if not webbrowser.open(link):
            print(f"브라우저를 열지 못했습니다. 5분 안에 이 주소를 직접 열어 주세요: {link}")
        return 0
    if args.action == "status":
        return learning_status(store, args.server)
    kind = {"log": coach.WORKED, "done": coach.DONE, "skip": coach.SKIPPED}[args.action]
    current = coach.record(store, kind, " ".join(args.text), date.today())
    print(f"{coach.WORDS[kind]} 기록함: {current.title}\n  {current.note.relative}")
    return 0


def send_learning(store: Store, args: argparse.Namespace) -> int:
    server = _connect(args.server)
    last_error = None
    while True:
        try:
            for line in learning.send(store, server, args.coach, always=args.watch is None):
                print(line, flush=True)
            last_error = None
        except (ServerError, StoreError) as error:
            if args.watch is None:
                raise
            if str(error) != last_error:  # 서버가 꺼져 있는 동안 같은 줄이 쌓이지 않게 한다
                print(f"다음 차례에 다시 보냅니다: {error}", file=sys.stderr, flush=True)
            last_error = str(error)
        if args.watch is None:
            return 0
        time.sleep(max(60, args.watch))


def learning_status(store: Store, url: str) -> int:
    with closing(State(store)) as state:
        sent, tried = state.learning(f"sent:{url.rstrip('/')}"), state.learning("coach")
    found = learning.collect(store, date.today())
    current = next((c for c in found.coachings if c.is_open), None)
    if current:
        print(f"지금 코칭: {current.title} · {coach.STATUS[current.status]} · {current.picked_on}에 받음\n  {current.note.relative}")
    else:
        print("지금 코칭: 없음")
    chats = sum(bool(record.tool) for record in found.records)
    print(f"등록한 개념 {len(found.topics)}개 · 목표 {len(found.goals)}개 · 센 노트 {len(found.records) - chats}개 · AI 대화 {chats}개 · 코칭 {len(found.coachings)}개")
    print(f"마지막으로 보냄: {sent.get('at', '없음')} ({url})")
    problems = []
    if "problem" in sent:
        problems.append(f"보내지 못함 ({sent['tried_at']}): {sent['problem']}")
    if "problem" in tried:
        problems.append(f"추천을 고르지 못함 ({tried['tried_at']}): {tried['problem']}")
    if found.unknown_goals:
        problems.append(f"{GOALS}에 있지만 등록하지 않은 이름: {', '.join(found.unknown_goals)}")
    if len(found.sendable) != len(found.coachings):
        problems.append(f"보내지 않는 코칭 {len(found.coachings) - len(found.sendable)}개: 주제의 등록이 풀렸거나, 추천 칸을 지웠거나, sync: false를 적은 노트")
    print("\n".join(problems) or "문제 없음")
    return 1 if problems else 0


def held(store: Store, take: str | None, drop: str | None) -> int:
    with exclusive(store):
        state = State(store)
        try:
            items = {item.note_id: (item, reason) for item, reason in state.held()}
            chosen = take or drop
            if chosen and chosen not in items:
                raise StoreError(f"보류한 변경이 없습니다: {chosen}")
            if take:
                outcome = apply(Vault(store.vault), store, state, items[take][0], force=True)
                print(f"{outcome.action} {outcome.note_id} {outcome.detail}")
            elif drop:
                state.release(drop)
                print(f"받은 원문을 버렸습니다: {drop}")
            else:
                for item, reason in items.values():
                    print(f"{item.note_id} {item.title or '(제목 없음)'}\n  이유: {reason}\n  받은 원문:")
                    print("\n".join(f"    {line}" for line in item.text.split("\n")))
                print(f"보류 {len(items)}건")
        finally:
            state.close()
    return 0


def switch(action: str) -> int:
    if action == "uninstall":
        service.uninstall()
        print("껐습니다. 이제 로그인해도 자동으로 켜지지 않습니다")
        return 0
    if action == "stop":
        service.stop()
        print("껐습니다. 다음에 로그인하면 다시 켜집니다")
        return 0
    if action == "start":
        service.start()
    return show_status()


def show_status() -> int:
    labels = service.installed()
    if not labels:
        print("자동 실행이 등록돼 있지 않습니다")
        return 1
    healthy = True
    for label in labels:
        now = service.status(label)
        if not now.loaded:
            text = "꺼짐"
        elif now.pid is None:
            text = f"멈춤 (종료 코드 {now.exit_code}). 로그를 확인해 주세요"
        elif label == service.SERVER and not service.server_responds():
            text = "켜는 중"
        elif label == service.TUNNEL and not service.tunnel_responds():
            text = "연결하는 중. 계속 이러면 로그를 확인해 주세요"
        else:
            text = "켜짐"
        healthy &= now.pid is not None
        print(f"{service.NAMES[label]}: {text}\n  로그: {service.log_file(label)}")
    return 0 if healthy else 1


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
