"""Obsidian의 공개 원고만 Quartz의 전용 디렉터리와 배포 저장소에 반영한다."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path

from kgclient import frontmatter
from kgclient.pull import exclusive
from kgclient.secrets import mask
from kgclient.store import Store, StoreError, digest
from kgclient.vault import PUBLISH, ROOT, normalize

REMOTE = "git@github.com:Kiim-Miin-Su/backend-study-notes.git"
BRANCH = "main"
DESTINATION = Path("content/obsidian")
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


def collect(folder: Path) -> tuple[dict[str, bytes], dict[str, str]]:
    """(올릴 사본, 기다리는 원고와 그 이유). 기다리는 원고는 전에 올린 판을 그대로 둔다."""
    files: dict[str, bytes] = {}
    pending: dict[str, str] = {}
    for path in sorted(folder.glob("*.md")):
        if path.is_symlink() or not path.is_file() or path.name.startswith("."):
            continue
        _, _, props, body = source(path)
        if props.get("publish") is not True or not any(line.strip() for line in body):
            continue
        if props.get("title") == "{{title}}":
            continue
        name = unicodedata.normalize("NFC", path.name)  # Git에 저장되는 이름과 맞춘다
        if props.get("authored_by") not in ("user", "ai"):
            raise PublishError(f"작성 주체를 확인할 수 없는 공개 원고: {name}")
        if any(normalize(other) == normalize(name) for other in (*files, *pending)):
            raise PublishError(f"공개 원고 파일명이 겹칩니다: {name}")
        if props["authored_by"] == "ai" and props.get("approved_sha256") != digest(public_copy(props, body, name)):
            pending[name] = "승인 대기"
        elif props["authored_by"] == "user" and time.time() - path.stat().st_mtime < QUIET_SECONDS:
            pending[name] = "쓰는 중"
        else:
            files[name] = safe_copy(props, body, name)
    return files, pending


def approve(store: Store, filename: str) -> None:
    if Path(filename).name != filename or not filename.endswith(".md"):
        raise PublishError("공개 폴더 안 원고의 파일명 한 개를 지정하세요")
    path = publication_folder(store.vault) / filename
    if path.is_symlink():
        raise PublishError("심볼릭 링크로 연결된 원고는 승인할 수 없습니다")
    before, raw, props, body = source(path)
    if props.get("authored_by") != "ai" or not any(line.strip() for line in body):
        raise PublishError("승인할 AI 작성 원고가 아닙니다")
    approval = digest(safe_copy(props, body, unicodedata.normalize("NFC", filename)))
    if "publish" in props:
        raw = frontmatter.change(raw, "publish", "true")
    if "approved_sha256" in props:
        raw = frontmatter.change(raw, "approved_sha256", f'"{approval}"')
    raw = frontmatter.fill(raw, props, [("publish", "true"), ("approved_sha256", f'"{approval}"')])
    after = "\n".join(["---", *raw, "---", *body]).encode("utf-8")
    store.replace(path.relative_to(store.vault).as_posix(), before, after, "")


def mirror(folder: Path, files: dict[str, bytes], preserve: dict[str, str]) -> bool:
    if folder.resolve() != folder:
        raise PublishError("자동 생성 경로에는 심볼릭 링크를 사용할 수 없습니다")
    current = {}
    if folder.exists():
        for path in folder.iterdir():
            if path.name.startswith("."):  # Finder가 만드는 .DS_Store
                continue
            if path.is_symlink() or not path.is_file() or path.suffix != ".md":
                raise PublishError(f"자동 생성 경로에 수동 파일이 있습니다: {path.name}")
            current[path.name] = path.read_bytes()
    wanted = {**{name: data for name, data in current.items() if name in preserve}, **files}
    if current == wanted:
        return False
    folder.mkdir(parents=True, exist_ok=True)
    for name in current.keys() - wanted.keys():  # macOS는 대소문자만 다른 이름을 같은 파일로 보므로 먼저 지운다
        (folder / name).unlink()
    for name, data in files.items():
        if current.get(name) != data:
            atomic_write(folder / name, data)
    return True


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
    files, pending = collect(folder)
    changed = mirror(quartz / DESTINATION, files, pending)
    if not push:
        return f"로컬 사본 {'갱신' if changed else '그대로'} · {report(files, pending)}"
    state = state_path(store, "version")
    fingerprint = digest(json.dumps([{name: digest(data) for name, data in files.items()}, sorted(pending)], sort_keys=True).encode())
    previous = state.read_text() if state.exists() else None
    if previous == fingerprint or (previous is None and not files):
        return "공개 변경 없음"
    with tempfile.TemporaryDirectory(prefix="kg-quartz-") as directory:
        checkout = Path(directory).resolve() / "pages"  # macOS의 임시 폴더는 심볼릭 링크 아래에 있다
        git(checkout.parent, "clone", "--quiet", "--depth", "1", "--branch", BRANCH, REMOTE, str(checkout))
        if mirror(checkout / DESTINATION, files, pending):
            git(checkout, "add", "-A", "--", DESTINATION.as_posix())
            if git(checkout, "diff", "--cached", "--name-only"):  # 대소문자만 바뀐 이름은 Git이 변경으로 보지 않는다
                git(checkout, "commit", "-m", "[docs] 승인된 Obsidian 공개 원고 동기화")
                if collect(folder) != (files, pending):
                    raise PublishError("빌드 동기화 중 원고가 변경됐습니다. 다음 주기에 다시 확인합니다")
                git(checkout, "push", "origin", f"HEAD:{BRANCH}")
    atomic_write(state, fingerprint.encode())
    return report(files, pending)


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
