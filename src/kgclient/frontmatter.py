"""최상단 YAML 속성을 읽고, 기존 글자를 유지한 채 빠진 속성만 넣는다."""
from __future__ import annotations

import re

import yaml

from kgclient.markdown import split_lines


class FrontmatterError(ValueError):
    def __init__(self, message: str, line: int = 1):
        super().__init__(message)
        self.line = line


class _Loader(yaml.SafeLoader):
    """YAML 1.1의 off=False, 날짜 자동 변환을 끈 로더. Obsidian이 저장한 값과 뜻이 같아진다."""


_Loader.yaml_implicit_resolvers = {}
for _tag, _pattern, _first in (
    ("bool", r"^(?:true|True|TRUE|false|False|FALSE)$", "tTfF"),
    ("int", r"^[-+]?(?:0|[1-9][0-9]*)$", "-+0123456789"),
    ("float", r"^[-+]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?$", "-+.0123456789"),
    ("null", r"^(?:~|null|Null|NULL|)$", ["~", "n", "N", ""]),
):
    _Loader.add_implicit_resolver(f"tag:yaml.org,2002:{_tag}", re.compile(_pattern), list(_first))


def _mapping(loader: _Loader, node: yaml.MappingNode, deep: bool = False) -> dict:
    result: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        line = key_node.start_mark.line + 2  # 여는 --- 다음 줄부터 센다
        if not isinstance(key, str):
            raise FrontmatterError("속성 이름은 문자열이어야 합니다", line)
        if key in result:
            raise FrontmatterError(f"속성 '{key}'이(가) 두 번 나옵니다", line)
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_Loader.add_constructor("tag:yaml.org,2002:map", _mapping)


def split(text: str) -> tuple[list[str] | None, list[str]]:
    """(속성 줄, 본문 줄). 속성이 없으면 첫 값은 None이다."""
    lines = split_lines(text)
    if lines[0].rstrip() != "---":
        return None, lines
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return lines[1:i], lines[i + 1 :]
    raise FrontmatterError("맨 위에 ---가 있지만 닫는 ---가 없습니다. 구분선이라면 그 위에 빈 줄을 넣어 주세요")


def parse(lines: list[str]) -> dict:
    try:
        value = yaml.load("\n".join(lines), Loader=_Loader)
    except FrontmatterError:
        raise
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        reason = getattr(error, "problem", None) or "형식 오류"
        raise FrontmatterError(f"YAML을 읽을 수 없습니다: {reason}", mark.line + 2 if mark else 1) from error
    except (ValueError, RecursionError) as error:
        raise FrontmatterError(f"YAML 값을 읽을 수 없습니다: {error}") from error
    if value is None:
        if any(line.strip() for line in lines):
            raise FrontmatterError("맨 위 --- 사이에 속성이 없습니다. 구분선이라면 그 위에 빈 줄을 넣어 주세요")
        return {}
    if not isinstance(value, dict):
        raise FrontmatterError("속성은 '이름: 값' 목록이어야 합니다")
    return value


def change(lines: list[str], key: str, literal: str) -> list[str]:
    """이미 있는 속성 하나의 값을 바꾼다. 여러 줄로 적은 목록도 함께 바꾸고 다른 줄은 그대로 둔다."""
    start = next((i for i, line in enumerate(lines) if re.match(rf"{re.escape(key)}[ \t]*:", line)), None)
    if start is None:
        raise FrontmatterError(f"속성 '{key}'을(를) 찾지 못했습니다")
    end = start + 1
    while end < len(lines) and re.match(r"[ \t]+\S|-\s", lines[end]):
        end += 1
    return [*lines[:start], f"{key}: {literal}", *lines[end:]]


def fill(lines: list[str], props: dict, defaults: list[tuple[str, str]]) -> list[str]:
    """빠진 속성을 끝에 더한다. 비어 있는 id는 그 자리에 채운다."""
    result = list(lines)
    for key, literal in defaults:
        if key not in props:
            result.append(f"{key}: {literal}")
        elif key == "id" and props["id"] in ("", None):
            for i, line in enumerate(result):
                if re.match(r"^id[ \t]*:", line):
                    result[i] = f"id: {literal}"
                    break
    return result
