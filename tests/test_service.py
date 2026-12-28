import plistlib
import sys

import pytest

from kgclient import service
from kgclient.cli import main
from kgclient.server import ServerError


class Launchd:
    """launchctl을 흉내 낸다. 등록된 작업마다 (PID, 마지막 종료 코드)를 둔다."""

    def __init__(self):
        self.jobs = {}
        self.calls = []

    def __call__(self, *args, check=True):
        self.calls.append(args)
        if args[0] == "bootstrap":
            self.jobs[plistlib.loads(open(args[2], "rb").read())["Label"]] = ("41", "0")
        elif args[0] == "bootout":
            del self.jobs[args[1].rsplit("/", 1)[1]]
        elif args[0] == "kickstart":
            self.jobs[args[1].rsplit("/", 1)[1]] = ("42", "0")
        elif args[0] == "list":
            rows = [("PID", "Status", "Label"), ("-", "0", "com.apple.other")]
            rows += [(pid, code, label) for label, (pid, code) in self.jobs.items()]
            return "\n".join("\t".join(row) for row in rows) + "\n"
        return ""


@pytest.fixture
def launchd(tmp_path, monkeypatch):
    fake = Launchd()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(service, "_launchctl", fake)
    monkeypatch.setattr(service, "server_responds", lambda: service.SERVER in fake.jobs)
    monkeypatch.setattr(service, "tunnel_responds", lambda: service.TUNNEL in fake.jobs)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KG_TOKEN", "secret-token")
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin")
    monkeypatch.delenv("KG_SERVER", raising=False)
    return fake


@pytest.fixture
def install(launchd, vault, tmp_path):
    folder = tmp_path / "server 폴더"
    folder.mkdir()
    script = folder / "run-local.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)

    def run(*extra):
        options = extra or ("--server-dir", str(folder))
        return main(["--vault", str(vault), "--state", str(tmp_path / "state"), "service", "install", *options])

    return run


def plist(tmp_path, label):
    return plistlib.loads((tmp_path / "home/Library/LaunchAgents" / f"{label}.plist").read_bytes())


def test_install_registers_and_starts_both(install, launchd, vault, tmp_path, capsys):
    assert install() == 0
    assert list(launchd.jobs) == [service.SERVER, service.PULL]
    server, pull = plist(tmp_path, service.SERVER), plist(tmp_path, service.PULL)
    assert server["ProgramArguments"] == [str(tmp_path / "server 폴더" / "run-local.sh")]
    assert pull["ProgramArguments"][:3] == [sys.executable, "-m", "kgclient"]
    assert pull["ProgramArguments"][-3:] == ["pull", "--watch", "30"]
    assert str(vault) in pull["ProgramArguments"]
    assert server["RunAtLoad"] and pull["RunAtLoad"]
    assert server["EnvironmentVariables"]["PATH"] == "/opt/homebrew/bin:/usr/bin"
    assert "서버: 켜짐" in capsys.readouterr().out


def test_chat_is_registered_only_when_asked(install, launchd, tmp_path):
    folder = tmp_path / "server 폴더"
    assert install("--server-dir", str(folder), "--chat") == 0
    assert set(launchd.jobs) == {service.SERVER, service.PULL, service.CHAT}
    assert plist(tmp_path, service.CHAT)["ProgramArguments"][-4:] == ["chat", "write", "--watch", "600"]
    assert install("--server-dir", str(folder)) == 0
    assert service.CHAT not in launchd.jobs


def test_learning_is_registered_only_when_asked(install, launchd, tmp_path):
    folder = tmp_path / "server 폴더"
    assert install("--server-dir", str(folder), "--learning") == 0
    assert set(launchd.jobs) == {service.SERVER, service.PULL, service.LEARNING}
    assert plist(tmp_path, service.LEARNING)["ProgramArguments"][-5:] == ["learning", "send", "--coach", "--watch", "600"]


def test_ssh_registers_the_tunnel_and_points_the_jobs_to_it(install, launchd, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KG_SERVER", "http://127.0.0.1:8080")
    assert install("--ssh", "my-server", "--learning") == 0
    assert list(launchd.jobs) == [service.TUNNEL, service.PULL, service.LEARNING]
    tunnel = plist(tmp_path, service.TUNNEL)
    assert tunnel["ProgramArguments"][0] == "/usr/bin/ssh"
    assert tunnel["ProgramArguments"][-4:] == ["-L", "127.0.0.1:18080:127.0.0.1:8080", "--", "my-server"]
    assert "ExitOnForwardFailure=yes" in tunnel["ProgramArguments"]
    assert tunnel["ThrottleInterval"] < plist(tmp_path, service.PULL)["ThrottleInterval"]
    for label in (service.PULL, service.LEARNING):
        assert plist(tmp_path, label)["EnvironmentVariables"]["KG_SERVER"] == "http://127.0.0.1:18080"
    assert "SSH 통로: 켜짐" in capsys.readouterr().out


def test_status_tells_when_the_tunnel_is_not_connected(install, monkeypatch, capsys):
    monkeypatch.setattr(service, "tunnel_responds", lambda: False)
    assert install("--ssh", "my-server") == 0
    assert "SSH 통로: 연결하는 중" in capsys.readouterr().out


def test_tunnel_opened_by_hand_is_not_doubled(install, launchd, monkeypatch, capsys):
    monkeypatch.setattr(service, "tunnel_responds", lambda: True)
    assert install("--ssh", "my-server") == 2
    assert "18080" in capsys.readouterr().err
    assert launchd.jobs == {}


def test_local_server_and_tunnel_are_not_used_together(install, tmp_path):
    with pytest.raises(SystemExit):
        install("--server-dir", str(tmp_path / "server 폴더"), "--ssh", "my-server")


def test_switching_between_local_server_and_tunnel(install, launchd, tmp_path):
    install()
    assert install("--ssh", "my-server") == 0
    assert set(launchd.jobs) == {service.TUNNEL, service.PULL}
    assert install("--server-dir", str(tmp_path / "server 폴더")) == 0
    assert set(launchd.jobs) == {service.SERVER, service.PULL}
    assert "KG_SERVER" not in plist(tmp_path, service.PULL)["EnvironmentVariables"]


def test_token_is_not_written_to_the_registration(install, tmp_path):
    install()
    for file in (tmp_path / "home/Library/LaunchAgents").iterdir():
        assert b"secret-token" not in file.read_bytes()


def test_stop_keeps_the_registration_and_uninstall_removes_it(install, launchd, tmp_path, capsys):
    install()
    launchd.calls.clear()
    assert main(["service", "stop"]) == 0
    stopped = [args[1].rsplit("/", 1)[1] for args in launchd.calls if args[0] == "bootout"]
    assert stopped == [service.PULL, service.SERVER]
    assert launchd.jobs == {}
    assert main(["service", "status"]) == 1
    assert "서버: 꺼짐" in capsys.readouterr().out

    assert main(["service", "start"]) == 0
    assert list(launchd.jobs) == [service.SERVER, service.PULL]

    assert main(["service", "uninstall"]) == 0
    assert launchd.jobs == {}
    assert list((tmp_path / "home/Library/LaunchAgents").iterdir()) == []
    assert main(["service", "start"]) == 2


def test_start_leaves_running_jobs_and_revives_failed_ones(install, launchd, capsys):
    install()
    launchd.jobs[service.SERVER] = ("-", "1")
    assert main(["service", "status"]) == 1
    assert "멈춤 (종료 코드 1)" in capsys.readouterr().out
    assert main(["service", "start"]) == 0
    assert launchd.jobs == {service.SERVER: ("42", "0"), service.PULL: ("41", "0")}


def test_install_again_replaces_the_registration(install, launchd, tmp_path):
    install()
    assert install("--server-dir", str(tmp_path / "server 폴더")) == 0
    assert set(launchd.jobs) == {service.SERVER, service.PULL}


def test_server_started_by_hand_is_not_doubled(install, launchd, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(service, "server_responds", lambda: True)
    assert install() == 2
    assert "Ctrl+C" in capsys.readouterr().err
    assert launchd.jobs == {}
    assert service.installed() == []


def test_wrong_server_folder_keeps_the_old_registration(install, launchd, tmp_path):
    install()
    assert install("--server-dir", str(tmp_path)) == 2
    assert set(launchd.jobs) == {service.SERVER, service.PULL}


def test_other_systems_are_refused(launchd, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["service", "status"]) == 2
    assert "macOS" in capsys.readouterr().err


def test_watch_does_not_repeat_the_same_error(vault, tmp_path, monkeypatch, capsys):
    answers = iter([ServerError("꺼짐"), ServerError("꺼짐"), [], ServerError("꺼짐"), KeyboardInterrupt()])

    def pull(*args):
        answer = next(answers)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr("kgclient.cli.pull", pull)
    monkeypatch.setattr("kgclient.cli.time.sleep", lambda seconds: None)
    monkeypatch.setenv("KG_TOKEN", "token")
    assert main(["--vault", str(vault), "--state", str(tmp_path / "state"), "pull", "--watch", "1"]) == 0
    assert capsys.readouterr().err.count("다시 시도합니다") == 2
