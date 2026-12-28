"""서버에서 노트 변경을 읽어 온다. 보내는 내용은 없다."""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from kgclient.rules import ID

KEYCHAIN_SERVICE = "knowledge-graph"
KEYCHAIN_ACCOUNT = "device-token"
_LOOPBACK = ("127.0.0.1", "::1", "localhost")


class ServerError(RuntimeError):
    pass


class CursorExpired(ServerError):
    pass


@dataclass(frozen=True)
class Incoming:
    note_id: str
    revision: int
    source_id: str
    source_url: str
    title: str
    text: str
    domains: tuple[str, ...]
    record_type: str = ""  # Notion의 기록 유형. 예전 서버는 보내지 않는다

    @classmethod
    def parse(cls, value: dict) -> Incoming:
        """note_id는 파일명에 쓰이므로 경로로 해석될 수 있는 글자를 받지 않는다."""
        try:
            item = cls(
                value["noteId"], value["revision"], value["sourceId"], value["sourceUrl"],
                value["title"], value["text"], tuple(value["domains"]), value.get("recordType", ""),
            )  # fmt: skip
        except (KeyError, TypeError) as error:
            raise ServerError(f"서버 응답에 필요한 값이 없습니다: {error}") from error
        texts = (item.note_id, item.source_id, item.source_url, item.title, item.text, item.record_type, *item.domains)
        if not all(isinstance(text, str) for text in texts) or type(item.revision) is not int or not ID.match(item.note_id):
            raise ServerError("서버 응답의 형식이 잘못됐습니다")
        return item


@dataclass(frozen=True)
class Page:
    items: list[Incoming]
    next_cursor: str
    has_more: bool


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 다른 주소로 토큰이 따라가지 않게 한다.


class Server:
    def __init__(self, url: str, token: str):
        parts = urllib.parse.urlsplit(url)
        local = parts.hostname in _LOOPBACK
        if parts.scheme != "https" and not (parts.scheme == "http" and local):
            raise ServerError("서버 주소는 https여야 합니다. http는 이 Mac 안의 주소에만 쓸 수 있습니다")
        self.url = url.rstrip("/")
        self._token = token
        handlers = [_NoRedirect()] + ([urllib.request.ProxyHandler({})] if local else [])
        self._opener = urllib.request.build_opener(*handlers)

    def changes(self, after: str | None) -> Page:
        query = "?" + urllib.parse.urlencode({"after": after}) if after else ""
        request = urllib.request.Request(
            f"{self.url}/api/v1/sync/changes{query}", headers={"Authorization": f"Bearer {self._token}"}
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                value = json.load(response)
            return Page([Incoming.parse(item) for item in value["items"]], value["nextCursor"], value["hasMore"])
        except urllib.error.HTTPError as error:
            if error.code == 410:
                raise CursorExpired("서버의 변경 기록이 새로 시작됐습니다") from error
            hint = ". 기기 토큰을 확인해 주세요" if error.code == 401 else ""
            raise ServerError(f"서버가 HTTP {error.code}로 답했습니다{hint}") from error
        except (KeyError, TypeError, ValueError) as error:
            raise ServerError("서버 응답을 읽을 수 없습니다") from error
        except OSError as error:
            raise ServerError(f"서버에 연결하지 못했습니다: {self.url}") from error


def keychain_token() -> str | None:
    if sys.platform != "darwin":
        return None
    command = ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"]
    result = subprocess.run(command, capture_output=True, text=True)
    return result.stdout.strip() or None if result.returncode == 0 else None
