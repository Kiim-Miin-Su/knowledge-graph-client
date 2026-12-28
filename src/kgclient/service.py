"""macOS에 로그인하면 서버와 kg pull이 켜지도록 launchd에 등록하고, 켜고 끈다."""
from __future__ import annotations

import os
import plistlib
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

SERVER = "dev.knowledgegraph.server"
PULL = "dev.knowledgegraph.pull"
CHAT = "dev.knowledgegraph.chat"
LEARNING = "dev.knowledgegraph.learning"
NAMES = {SERVER: "서버", PULL: "메모 받기", CHAT: "대화 정리", LEARNING: "학습 현황"}
_SERVER_PORT = 8080
_STOP_SECONDS = 120
# 로그인할 때는 터미널 설정을 읽지 않으므로 docker와 java를 찾는 데 필요한 값을 적어 둔다. 비밀값은 넣지 않는다.
_ENVIRONMENT = ("PATH", "JAVA_HOME", "LANG", "KG_SERVER")


class ServiceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Status:
    label: str
    loaded: bool
    pid: int | None
    exit_code: int | None


def _agents() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _file(label: str) -> Path:
    return _agents() / f"{label}.plist"


def log_file(label: str) -> Path:
    return Path.home() / "Library" / "Logs" / "knowledge-graph" / f"{label.rsplit('.', 1)[1]}.log"


def installed() -> list[str]:
    """켜는 순서. 끌 때는 거꾸로 한다."""
    _require_macos()
    return [label for label in NAMES if _file(label).exists()]


def install(vault: Path, state: Path, server_folder: Path | None, chat: bool = False, learning: bool = False) -> None:
    _require_macos()
    kg = [sys.executable, "-m", "kgclient", "--vault", str(vault), "--state", str(state)]
    commands = {PULL: [*kg, "pull", "--watch", "30"]}
    if chat:
        commands[CHAT] = [*kg, "chat", "write", "--watch", "600"]
    if learning:
        commands[LEARNING] = [*kg, "learning", "send", "--coach", "--watch", "600"]
    if server_folder:
        script = server_folder.expanduser().resolve() / "run-local.sh"
        if not os.access(script, os.X_OK):
            raise ServiceError(f"실행할 수 있는 run-local.sh가 없습니다: {script}")
        commands[SERVER] = [str(script)]
    uninstall()
    if server_folder and server_responds():
        raise ServiceError("서버가 이미 켜져 있습니다. 그 터미널에서 Ctrl+C로 끈 뒤 다시 실행해 주세요")
    environment = {name: os.environ[name] for name in _ENVIRONMENT if os.environ.get(name)}
    environment.setdefault("LANG", "en_US.UTF-8")
    for label, command in commands.items():
        log = log_file(label)
        log.parent.mkdir(parents=True, exist_ok=True)
        _agents().mkdir(parents=True, exist_ok=True)
        _file(label).write_bytes(
            plistlib.dumps(
                {
                    "Label": label,
                    "ProgramArguments": command,
                    "EnvironmentVariables": environment,
                    "RunAtLoad": True,
                    "KeepAlive": {"SuccessfulExit": False},  # 오류로 끝났을 때만 다시 켠다
                    "ThrottleInterval": 300,
                    "ExitTimeOut": 90,  # 서버가 DB까지 멈출 시간
                    "StandardOutPath": str(log),
                    "StandardErrorPath": str(log),
                }
            )
        )
    start()


def uninstall() -> None:
    stop()
    for label in installed():
        _file(label).unlink()


def start() -> None:
    if not installed():
        raise ServiceError("자동 실행이 등록돼 있지 않습니다. 먼저 kg service install을 실행해 주세요")
    for label in installed():
        now = status(label)
        if not now.loaded:
            _launchctl("bootstrap", _domain(), str(_file(label)))
        elif now.pid is None:
            _launchctl("kickstart", f"{_domain()}/{label}")


def stop() -> None:
    for label in reversed(installed()):
        if not status(label).loaded:
            continue
        _launchctl("bootout", f"{_domain()}/{label}", check=False)
        deadline = time.monotonic() + _STOP_SECONDS
        while status(label).loaded:
            if time.monotonic() > deadline:
                raise ServiceError(f"{NAMES[label]}를 끄지 못했습니다. 로그를 확인해 주세요: {log_file(label)}")
            time.sleep(0.5)


def status(label: str) -> Status:
    """launchctl list의 줄은 PID, 마지막 종료 코드, 이름이다. 꺼진 작업의 PID는 -다."""
    for line in _launchctl("list").splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[2] == label:
            pid = int(fields[0]) if fields[0].isdigit() else None
            return Status(label, True, pid, None if pid else int(fields[1]))
    return Status(label, False, None, None)


def server_responds() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", _SERVER_PORT), timeout=2):
            return True
    except OSError:
        return False


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str, check: bool = True) -> str:
    result = subprocess.run(["launchctl", *args], capture_output=True, text=True)
    if check and result.returncode:
        raise ServiceError(f"launchctl {args[0]} 실패: {(result.stderr or result.stdout).strip()}")
    return result.stdout


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise ServiceError("자동 실행은 macOS에서만 쓸 수 있습니다")
