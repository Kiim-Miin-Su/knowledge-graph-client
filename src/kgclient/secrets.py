"""저장하거나 AI에 보내기 전에 비밀값을 가린다. 모양이 정해진 값만 찾으므로 이름이나 회사 내용은 걸러지지 않는다."""
from __future__ import annotations

import re

_PATTERNS = [
    ("개인 키", r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"),
    ("토큰", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?"),
    ("토큰", r"\b(?:gh[pousr]_|github_pat_|ntn_|secret_|glpat-|npm_|xox[abeprs]-|sk-|hf_)[A-Za-z0-9_-]{16,}"),
    ("토큰", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_-]{30,}"),
    ("토큰", r"(?i)(?<=bearer )[A-Za-z0-9._~+/=-]{12,}"),
    ("비밀번호", r"(?<=://)[^\s:/@]+:[^\s@]+(?=@)"),
    (
        "비밀값",
        r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|비밀번호|암호)"
        r"(?:[_-][A-Za-z0-9]+)*[\"']?\s*(?:=|:(?!//))\s*"
        r"(?!(?:string|number|boolean|undefined|required|optional|process\.env|os\.environ|\$\{)(?![A-Za-z0-9]))"
        r"(?P<value>\"[^\"\n]{4,}\"|'[^'\n]{4,}'|[^\s\"',;(){}\[\]<>]{6,}(?=[\s\"',;)}\]]|\Z))",
    ),
    ("이메일", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"),
    ("주민등록번호", r"\b\d{6}-[1-8]\d{6}\b"),
    ("전화번호", r"(?<!\d)(?:\+82[- ]?|0)1[016789][- ]?\d{3,4}[- ]?\d{4}(?!\d)"),
    ("카드번호", r"(?<!\d)(?:\d{4}[- ]){3}\d{4}(?!\d)"),
]
_COMPILED = [(name, re.compile(pattern, re.S)) for name, pattern in _PATTERNS]


def mask(text: str) -> str:
    for name, pattern in _COMPILED:
        text = pattern.sub(lambda found: _replace(found, name), text)
    return text


def _replace(found: re.Match, name: str) -> str:
    if "value" not in found.re.groupindex:
        return f"[가림: {name}]"
    start, end = (place - found.start() for place in found.span("value"))
    return f"{found[0][:start]}[가림: {name}]{found[0][end:]}"
