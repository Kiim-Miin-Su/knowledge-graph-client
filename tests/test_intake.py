import json
from pathlib import Path

import pytest

from kgclient import markdown
from kgclient.intake import convert, suggest_title
from kgclient.rules import read, validate

SHARED = json.loads((Path(__file__).parent / "cases/intake.json").read_text(encoding="utf-8"))
NOTE_ID = SHARED["note_id"]


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda c: c["name"])
def test_shared_cases(case):
    result = convert(case["input"].encode(), NOTE_ID)
    assert result.problems == []
    assert result.data.decode() == case["expected"]


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda c: c["name"])
def test_second_run_changes_nothing(case):
    again = convert(case["expected"].encode(), "99999999-0000-4000-8000-000000000000")
    assert (again.data, again.problems) == (None, [])


@pytest.mark.parametrize(
    "memo",
    [
        "수식 $a_b$ 와 $$\n\\frac{1}{2}\n$$\n",
        "| 항목 | 값 |\n|---|---|\n| [[결제\\|취소]] | `[[코드]]` |\n",
        "- 목록\n    - 중첩\n\n      ```java\n      # 제목 아님\n      ```\n",
        "줄 분리 문자\u2028와 \x0b 가 있는 메모\n",
        "끝에 줄바꿈 없음",
        "~~~\n```\n# 코드 안\n~~~\n뒤 문단",
        "###### 가장 낮은 제목\n본문",
        "https://example.com/a?b=1 읽기",
    ],
)
def test_every_original_line_survives(memo):
    result = convert(memo.encode(), NOTE_ID)
    assert result.problems == []
    output = result.data.decode().split("\n")
    start = output.index("## 원문") + 2
    original = memo.rstrip("\n").split("\n")
    assert [line.lstrip("# ") for line in output[start : start + len(original)]] == [
        line.lstrip("# ") for line in original
    ]


def test_crlf_file_keeps_crlf():
    result = convert("첫 줄\r\n둘째 줄\r\n".encode(), NOTE_ID)
    text = result.data.decode()
    assert "첫 줄\r\n둘째 줄\r\n" in text
    assert text.count("\n") == text.count("\r\n")


def test_underlined_headings_do_not_break_the_envelope():
    result = convert("제목\n===\n내용\n\n소제목\n---\n가\n나\n---\n끝\n".encode(), NOTE_ID)
    doc = read(result.data)
    assert validate(doc) == []
    text = result.data.decode()
    assert "### 제목\n내용\n\n#### 소제목\n가\n나\n\n---\n끝\n" in text


@pytest.mark.parametrize(
    ("memo", "code"),
    [
        ("---\ntitle: [깨짐\n---\n본문\n", "YAML"),
        ("---\nai: off\nai: local\n---\n본문\n", "YAML"),
        ("---\n닫는 줄이 없는 메모\n", "YAML"),
        ("---\n# 구분선 사이의 제목\n---\n본문\n", "YAML"),
        ("---\nvalue: !!python/object:os.system {}\n---\n본문\n", "YAML"),
        ("---\ntype: record\nkind: diary\n---\n본문\n", "KIND"),
        ("---\naliases: 결제\n---\n본문\n", "PROPERTY"),
        ('---\npublication_candidate: "false"\n---\n본문\n', "PROPERTY"),
        ("---\nschema_version: 1\ntype: record\nkind: study\n---\n본문\n", "LOST_ID"),
        ("```\n닫지 않은 코드\n", "CODE_FENCE"),
        ("# 제목\n\n## 내 기록\n내 판단\n", "SECTIONS"),
        (" \n\n", "EMPTY"),
    ],
)
def test_ambiguous_memo_is_held(memo, code):
    result = convert(memo.encode(), NOTE_ID)
    assert result.data is None
    assert code in [p.code for p in result.problems]


def test_non_utf8_is_held():
    result = convert("결제".encode("cp949"), NOTE_ID)
    assert result.data is None
    assert [p.code for p in result.problems] == ["ENCODING"]


@pytest.mark.parametrize(
    ("line", "title"),
    [
        ("- [ ] [[n-1|보상 트랜잭션]] 복습하기", "보상 트랜잭션 복습하기"),
        ("취소는 가능할까? 환불과 다른가?", "취소는 가능할까?"),
        ("## 소제목 ##", "소제목"),
        ("가" * 200, "가" * 79 + "…"),
        ("---", "제목 미정"),
    ],
)
def test_title(line, title):
    assert suggest_title([line]) == title


def test_heading_reader():
    lines = ["# 하나 #", "#태그", "    # 들여쓴 코드", "#", "- 목록", "---", "글", "---"]
    found = [(h.level, h.text) for h in markdown.headings(lines)]
    assert found == [(1, "하나"), (1, ""), (2, "글")]
