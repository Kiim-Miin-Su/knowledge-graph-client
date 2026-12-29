"""Obsidian의 공개 원고만 주제별 폴더로 나눠 Quartz와 배포 저장소에 반영한다."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path, PurePosixPath

from kgclient import frontmatter
from kgclient.concept import REGISTERED, Registry, concepts
from kgclient.pull import exclusive
from kgclient.secrets import mask
from kgclient.store import Store, StoreError, digest
from kgclient.topics import Topics
from kgclient.vault import PUBLISH, ROOT, Vault, normalize

REMOTE = "git@github.com:Kiim-Miin-Su/backend-study-notes.git"
BRANCH = "main"
CONTENT = "content"
MANIFEST = ".kg-publish.json"  # {파일명: [지금까지의 경로]}. 마지막이 현재 경로다. 여기 없는 글은 건드리지 않는다
FIRST_FOLDER = "obsidian"  # 목록 파일이 없던 때에는 모든 글을 이 폴더에 올렸다
UNSORTED = "etc"
AUTHOR = {
    f"GIT_{role}_{key}": value
    for role in ("AUTHOR", "COMMITTER")
    for key, value in (("NAME", "Kiim-Miin-Su"), ("EMAIL", "181058018+Kiim-Miin-Su@users.noreply.github.com"))
}
PUBLIC_KEYS = ("title", "description", "tags", "date", "created", "updated")
QUIET_SECONDS = 5 * 60  # 쓰는 중인 글이 반쯤 나가지 않게, 이만큼 멈춘 글만 올린다
LOCAL_LINK = re.compile(r"(?:obsidian://|file://|/Users/|\[\[(?:Notes|Chats)/)", re.IGNORECASE)


class PublishError(ValueError):
    pass


ERRORS = (OSError, ValueError, StoreError, subprocess.SubprocessError)


def public_copy(props: dict, body: list[str], name: str) -> bytes:
    metadata = {key: props[key] for key in PUBLIC_KEYS if key in props}
    metadata.setdefault("title", Path(name).stem)
    payload = ["---", "publish: true"]
    payload += [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in metadata.items()]
    payload += ["---", *body]
    return "\n".join(payload).encode("utf-8")


def source(path: Path) -> tuple[bytes, list[str], dict, list[str]]:
    data = path.read_bytes()
    raw, body = frontmatter.split(data.decode("utf-8"))
    return data, raw or [], frontmatter.parse(raw or []), body


def safe_copy(props: dict, body: list[str], name: str) -> bytes:
    if props.get("ai") in ("off", "local") or str(props.get("source_id", "")).startswith("chat:"):
        raise PublishError(f"대화·비공개 원본은 별도 공개 문안으로 정리해야 합니다: {name}")
    data = public_copy(props, body, name)
    text = data.decode("utf-8")
    if LOCAL_LINK.search(text) or mask(text) != text:
        raise PublishError(f"로컬 경로나 가려야 할 정보가 있는 공개 원고: {name}")
    return data


def publication_folder(vault: Path) -> Path:
    folder = vault / ROOT / PUBLISH
    if folder.resolve() != folder or not folder.is_dir():
        raise PublishError("공개 원고 폴더를 확인하세요. 심볼릭 링크는 사용할 수 없습니다")
    return folder


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def visible(folder: Path, pattern: str) -> list[Path]:
    found = sorted(folder.rglob(pattern))
    return [path for path in found if not any(part.startswith(".") for part in path.relative_to(folder).parts)]


def articles(folder: Path) -> list[Path]:
    return [path for path in visible(folder, "*.md") if path.is_file() and not path.is_symlink()]


def home(path: Path, folder: Path) -> str:
    """원고가 든 폴더가 사이트의 폴더다. 맨 위에 남은 글은 주제를 찾지 못한 글이다."""
    return UNSORTED if path.parent == folder else nfc(path.parent.relative_to(folder).as_posix())


def texts(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else [value] if isinstance(value, str) else []


def arrange(store: Store, folder: Path) -> list[str]:
    """맨 위에 둔 글을 주제에 맞는 폴더로 옮긴다. 폴더에 든 글은 다시 정하지 않으므로 본문을 고쳐도 주소가 그대로다."""
    ready, _ = collect(folder)
    loose = [path for path in articles(folder) if path.parent == folder and f"{UNSORTED}/{nfc(path.name)}" in ready]
    if not loose:
        return []
    homes: dict[str, str] = {}
    for path in articles(folder):
        if path.parent != folder:
            homes[str(source(path)[2].get("title") or path.stem)] = homes[nfc(path.stem)] = home(path, folder)
    vault = Vault(store.vault)
    with Registry(store) as registry:  # 공개되는 폴더 이름에 숨긴 개념이 나오지 않게 external만 쓴다
        known = [found for found in concepts(vault, registry, external=True) if found.status == REGISTERED]
    places = [nfc(path.relative_to(folder).as_posix()) for path in visible(folder, "*") if path.is_dir() and path.name != UNSORTED]
    topics = Topics(places, homes, known, vault.domains or [])
    moved = []
    for path in loose:
        data, _, props, body = source(path)
        place = topics.find(str(props.get("title") or path.stem), texts(props.get("tags")), texts(props.get("domains")), body)
        if place and not (folder / place / path.name).exists():
            written = path.stat()
            to = folder / place / path.name
            store.replace(path.relative_to(store.vault).as_posix(), data, data, "", to=to.relative_to(store.vault).as_posix())
            os.utime(to, ns=(written.st_atime_ns, written.st_mtime_ns))  # 방금 고친 글로 보이지 않게 한다
            moved.append(f"폴더를 정함: {path.name} → {place}")
    return moved


def collect(folder: Path) -> tuple[dict[str, bytes], dict[str, str]]:
    """(사이트 경로별 사본, 기다리는 원고와 그 이유). 기다리는 원고는 전에 올린 판을 그대로 둔다."""
    files: dict[str, bytes] = {}
    pending: dict[str, str] = {}
    names: set[str] = set()
    for path in articles(folder):
        _, _, props, body = source(path)
        if props.get("publish") is not True or not any(line.strip() for line in body):
            continue
        if props.get("title") == "{{title}}":
            continue
        name = nfc(path.name)  # Git에 저장되는 이름과 맞춘다
        if props.get("authored_by") not in ("user", "ai"):
            raise PublishError(f"작성 주체를 확인할 수 없는 공개 원고: {name}")
        if normalize(name) in names:  # 글끼리 파일명으로 잇기 때문에 폴더가 달라도 겹치면 안 된다
            raise PublishError(f"공개 원고 파일명이 겹칩니다: {name}")
        names.add(normalize(name))
        if props["authored_by"] == "ai" and props.get("approved_sha256") != digest(public_copy(props, body, name)):
            pending[name] = "승인 대기"
        elif props["authored_by"] == "user" and time.time() - path.stat().st_mtime < QUIET_SECONDS:
            pending[name] = "쓰는 중"
        else:
            files[f"{home(path, folder)}/{name}"] = safe_copy(props, body, name)
    return files, pending


def approve(store: Store, filename: str) -> None:
    if Path(filename).name != filename or not filename.endswith(".md"):
        raise PublishError("공개 폴더 안 원고의 파일명 한 개를 지정하세요")
    found = [path for path in articles(publication_folder(store.vault)) if normalize(path.name) == normalize(filename)]
    if len(found) != 1:
        raise PublishError(f"공개 폴더에서 원고 한 개를 정하지 못했습니다: {filename} ({len(found)}개)")
    path = found[0]
    before, raw, props, body = source(path)
    if props.get("authored_by") != "ai" or not any(line.strip() for line in body):
        raise PublishError("승인할 AI 작성 원고가 아닙니다")
    approval = digest(safe_copy(props, body, nfc(path.name)))
    if "publish" in props:
        raw = frontmatter.change(raw, "publish", "true")
    if "approved_sha256" in props:
        raw = frontmatter.change(raw, "approved_sha256", f'"{approval}"')
    raw = frontmatter.fill(raw, props, [("publish", "true"), ("approved_sha256", f'"{approval}"')])
    after = "\n".join(["---", *raw, "---", *body]).encode("utf-8")
    store.replace(path.relative_to(store.vault).as_posix(), before, after, "")


def published(root: Path) -> dict[str, list[str]]:
    """kg가 올린 글과 지금까지의 경로."""
    manifest = root / MANIFEST
    if manifest.is_file():
        return json.loads(manifest.read_text("utf-8"))
    first = root / CONTENT / FIRST_FOLDER
    return {nfc(path.name): [f"{FIRST_FOLDER}/{nfc(path.name)}"] for path in sorted(first.glob("*.md"))}


def with_aliases(data: bytes, paths: list[str]) -> bytes:
    """지난 주소로 들어온 사람을 현재 글로 보내도록 Quartz에 알린다."""
    if not paths:
        return data
    aliases = json.dumps([path[: -len(".md")] for path in paths], ensure_ascii=False)
    return data.replace(b"---\n", f"---\naliases: {aliases}\n".encode(), 1)


def mirror(root: Path, files: dict[str, bytes], preserve: dict[str, str]) -> bool:
    """kg가 올린 글만 원고와 같게 맞춘다. 직접 만든 글은 옮기거나 지우지 않는다."""
    content = root / CONTENT
    before = published(root)
    after = {name: paths for name, paths in before.items() if name in preserve}
    wanted: dict[str, bytes] = {}
    for path, data in files.items():
        name = PurePosixPath(path).name
        passed = [old for old in before.get(name, []) if old != path]
        after[name] = [*passed, path]
        wanted[path] = with_aliases(data, passed)
    mine = {paths[-1] for paths in before.values()}
    obsolete = mine - {paths[-1] for paths in after.values()}
    for path in (*obsolete, *wanted):
        if (content / path).resolve() != content / path or content not in (content / path).parents:
            raise PublishError("자동 생성 경로에는 심볼릭 링크를 사용할 수 없습니다")
    owned = {normalize(path) for path in mine}
    for path in wanted:
        if (content / path).exists() and normalize(path) not in owned:
            raise PublishError(f"사이트에 직접 만든 글과 경로가 겹칩니다: {path}")
    changed = False
    for path in sorted(obsolete):  # macOS는 대소문자만 다른 이름을 같은 파일로 보므로 먼저 지운다
        (content / path).unlink(missing_ok=True)
        remove_empty((content / path).parent, content)
        changed = True
    record = (json.dumps(after, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
    manifest = root / MANIFEST  # 글보다 먼저 적어야 중간에 멈춰도 다음에 이어서 쓴다
    if (after or before) and (not manifest.is_file() or manifest.read_bytes() != record):
        atomic_write(manifest, record)
        changed = True
    for path, data in wanted.items():
        target = content / path
        if not target.is_file() or target.read_bytes() != data:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(target, data)
            changed = True
    return changed


def remove_empty(folder: Path, stop: Path) -> None:
    while folder != stop and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def atomic_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(prefix=".kg-", dir=path.parent, delete=False) as temp:
        temp.write(data)
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def git(directory: Path, *arguments: str) -> str:
    """실패 문구에 임시 폴더 이름을 넣지 않는다. 그래야 같은 이유가 로그에 한 번만 남는다."""
    environment = dict(os.environ, **AUTHOR, GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND="/usr/bin/ssh -o BatchMode=yes")
    try:
        result = subprocess.run(["git", *arguments], cwd=directory, env=environment, capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired as error:
        raise PublishError(f"git {arguments[0]}이 45초 안에 끝나지 않았습니다") from error
    if result.returncode:
        reason = (result.stderr.strip() or result.stdout.strip() or "이유 없음").splitlines()[0]
        raise PublishError(f"git {arguments[0]} 실패: {reason}")
    return result.stdout


def report(files: dict[str, bytes], pending: dict[str, str]) -> str:
    return "\n".join([f"공개 {len(files)}개", *(f"- {name}" for name in files), *(f"{why}: {name}" for name, why in pending.items())])


def synchronize(store: Store, quartz: Path, push: bool) -> str:
    if not (quartz / "quartz.config.yaml").is_file():
        raise PublishError("Quartz 설정 파일을 찾지 못했습니다")
    folder = publication_folder(store.vault)
    moved = arrange(store, folder)
    files, pending = collect(folder)
    changed = mirror(quartz, files, pending)
    result = "\n".join([*moved, report(files, pending)])
    if not push:
        return f"로컬 사본 {'갱신' if changed else '그대로'} · {result}"
    state = state_path(store, "version")
    fingerprint = digest(json.dumps([{name: digest(data) for name, data in files.items()}, sorted(pending)], sort_keys=True).encode())
    previous = state.read_text() if state.exists() else None
    if previous == fingerprint or (previous is None and not files):
        return "공개 변경 없음"
    with tempfile.TemporaryDirectory(prefix="kg-quartz-") as directory:
        checkout = Path(directory).resolve() / "pages"  # macOS의 임시 폴더는 심볼릭 링크 아래에 있다
        git(checkout.parent, "clone", "--quiet", "--depth", "1", "--branch", BRANCH, REMOTE, str(checkout))
        if mirror(checkout, files, pending):
            git(checkout, "add", "-A", "--", CONTENT, MANIFEST)
            if git(checkout, "diff", "--cached", "--name-only"):  # 대소문자만 바뀐 이름은 Git이 변경으로 보지 않는다
                git(checkout, "commit", "-m", "[docs] 승인된 Obsidian 공개 원고 동기화")
                if collect(folder) != (files, pending):
                    raise PublishError("빌드 동기화 중 원고가 변경됐습니다. 다음 주기에 다시 확인합니다")
                git(checkout, "push", "origin", f"HEAD:{BRANCH}")
    atomic_write(state, fingerprint.encode())
    return result


def state_path(store: Store, name: str) -> Path:
    key = digest(str(store.vault).encode())[:16]
    return store.folder / f"quartz-publish-{key}.{name}"


def enabled(store: Store) -> bool:
    flag = state_path(store, "mode")
    return flag.is_file() and flag.read_text() == "enabled"


def run(store: Store, *, push: bool = False, approval: str | None = None, auto: bool | None = None) -> str:
    with exclusive(store, "quartz-publish.lock"):
        if auto is not None:
            atomic_write(state_path(store, "mode"), b"enabled" if auto else b"disabled")
            return "공개 자동 반영 켬" if auto else "공개 자동 반영 끔"
        if approval:
            approve(store, approval)
        return synchronize(store, store.vault / "quartz-site", push)
