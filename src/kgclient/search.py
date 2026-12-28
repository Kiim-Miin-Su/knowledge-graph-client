"""직접 맞는 노트를 찾고 연결을 두 단계까지 따라간 뒤 관련도 순으로 합친다."""
from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field

from kgclient.index import Index, tokens
from kgclient.vault import normalize

_CANDIDATES = 200
_STARTS = 10
_NEIGHBORS = 200
_PASSAGES = 2
_RRF = 60
_MIN_TITLE = 0.7  # 제목의 조각이 이만큼 글에 나와야 그 노트를 말한 것으로 본다
_PARTICLES = "은는이가을를의에와과으로만"
_MIN_COVERAGE = 0.1  # 긴 질문에서 흔한 글자 한 조각만 겹친 노트는 뺀다


@dataclass(frozen=True)
class Passage:
    line: int
    section: str
    text: str


@dataclass
class Hit:
    path: str
    id: str | None
    title: str
    reviewed: bool
    passages: list[Passage] = field(default_factory=list)
    via: list[str] = field(default_factory=list)  # 직접 맞지 않고 연결로 찾았을 때 지나온 노트와 관계


def search(index: Index, query: str, limit: int, external: bool = False, exact: bool = False) -> list[Hit]:
    """external이면 AI에 보여도 되는 노트만 본다. 연결을 따라갈 때도 그 밖의 노트는 지나지 않는다."""
    index.refresh()
    words = [normalize(query).strip()] if exact else _words(query)
    if not any(words):
        return []
    literal = _literal(index, words, external)
    wanted = _query_tokens(query)
    if exact:
        order, chunks, via = list(literal), literal, {}
    else:
        ranked = _ranked(index, wanted, external)
        chunks = {path: _unique(literal.get(path, []) + ranked.get(path, [])) for path in [*literal, *ranked]}
        direct = _merge([list(literal), list(ranked)])
        starts = direct[:_STARTS]
        via = _neighbors(index, starts, external)
        covered = _by_coverage(index, wanted, [*direct, *(path for path in via if path not in chunks)])
        # 출발 노트를 연결 목록의 맨 앞에 두지 않으면, 연결된 약한 노트가 가장 잘 맞는 노트를 앞지른다.
        order = _merge([list(literal), list(ranked), covered, [*starts, *via]])
    hits = []
    for path in order[:limit]:
        note_id, title, reviewed = index.db.execute("SELECT id, title, reviewed FROM note WHERE path = ?", (path,)).fetchone()
        connection = [] if path in chunks else via[path]
        hits.append(Hit(path, note_id, title, bool(reviewed), _passages(index, path, chunks.get(path), wanted), connection))
    return hits


def named_in(index: Index, text: str, external: bool = False) -> list[Hit]:
    """글에 제목이나 별칭이 나온 노트. 묻지 않은 노트를 보여 주게 되므로 낱말 몇 개만 겹친 노트는 뺀다."""
    index.refresh()
    present = set(tokens(text))
    # 한 글자 낱말에 조사가 붙으면 "락은"처럼 다른 조각이 되므로, 조사를 뗀 "락"도 나온 것으로 본다.
    present |= {token[0] for token in present if len(token) == 2 and "가" <= token[0] <= "힣" and token[1] in _PARTICLES}
    scores = {}
    for path, title, aliases in index.db.execute("SELECT path, title, aliases FROM note WHERE ? OR external", (not external,)):
        names = [_coverage(_unique(tokens(name)), " ".join(present)) for name in [title, *aliases.split("\n")]]
        if names[0] >= _MIN_TITLE or 1.0 in names:
            scores[path] = max(names)
    wanted = _query_tokens(text)
    found = []
    for path in sorted(scores, key=lambda path: (-scores[path], path)):
        note_id, title, reviewed = index.db.execute("SELECT id, title, reviewed FROM note WHERE path = ?", (path,)).fetchone()
        found.append(Hit(path, note_id, title, bool(reviewed), _passages(index, path, None, wanted)))
    return found


def excerpt(text: str, query: str, width: int) -> str:
    """검색어가 처음 나오는 곳 둘레를 잘라 낸다."""
    text = unicodedata.normalize("NFC", text).strip()
    if len(text) <= width:
        return text
    lowered = text.lower()
    places = [lowered.find(word) for word in _words(query)]
    first = min((place for place in places if place >= 0), default=0)
    start = max(0, min(first - width // 4, len(text) - width))
    return ("…" if start else "") + text[start : start + width].strip() + ("…" if start + width < len(text) else "")


def _words(query: str) -> list[str]:
    words = normalize(query).split()
    return [word.strip("?!.,\"'“”‘’()") or word for word in words]


def _query_tokens(query: str) -> list[str]:
    found = _unique(tokens(query))
    longer = [token for token in found if len(token) > 1 or not "가" <= token <= "힣"]
    return longer or found  # 조사처럼 홀로 남은 한 글자는 다른 말이 있으면 뺀다


def _literal(index: Index, words: list[str], external: bool) -> dict[str, list[int]]:
    """적은 그대로의 말이 한 문단에 모두 있는 노트. 기호나 짧은 말도 빠뜨리지 않는다."""
    phrase = " ".join(words)
    everywhere = " AND ".join("instr(chunk.plain, ?) > 0" for _ in words)
    in_title = " AND ".join("instr(note.plain_title, ?) > 0" for _ in words)
    rows = index.db.execute(
        f"SELECT note.path, chunk.id FROM chunk JOIN note USING (path)"
        f" WHERE (? OR note.external) AND {everywhere}"
        f" ORDER BY instr(note.plain_title, ?) > 0 DESC, ({in_title}) DESC, instr(chunk.plain, ?) > 0 DESC,"
        f" chunk.path, chunk.id LIMIT {_CANDIDATES}",
        (not external, *words, phrase, *words, phrase),
    )
    return _group(rows)


def _ranked(index: Index, wanted: list[str], external: bool) -> dict[str, list[int]]:
    """글자 조각이 겹치는 정도로 순위를 매긴다. 제목, 별칭, 소제목, 본문 순으로 무겁게 본다."""
    if not wanted:
        return {}
    match = " OR ".join(f'"{token}"*' if token.isascii() and len(token) > 2 else f'"{token}"' for token in wanted)
    rows = index.db.execute(
        "SELECT note.path, chunk.id, terms.title || ' ' || terms.names || ' ' || terms.heading || ' ' || terms.body"
        " FROM terms JOIN chunk ON chunk.id = terms.rowid JOIN note USING (path)"
        f" WHERE terms MATCH ? AND (? OR note.external) ORDER BY bm25(terms, 8, 4, 3, 1), chunk.id LIMIT {_CANDIDATES}",
        (match, not external),
    )
    return _group((path, chunk) for path, chunk, text in rows if _coverage(wanted, text) >= _MIN_COVERAGE)


def _neighbors(index: Index, starts: list[str], external: bool) -> dict[str, list[str]]:
    """가까운 순, 출발 노트의 순위 순으로 이웃을 모은다. 값은 출발 노트부터 지나온 제목과 관계다."""
    found: dict[str, tuple[int, int, list[str]]] = {}
    for rank, start in enumerate(starts):
        seen = {start}
        frontier = {start: [_title(index, start)]}
        for distance in (1, 2):
            following: dict[str, list[str]] = {}
            for here, other, relation in index.db.execute(
                "WITH here AS (SELECT value AS path FROM json_each(?)), pair AS ("
                " SELECT source AS a, target AS b, relation FROM edge WHERE source IN (SELECT path FROM here)"
                " UNION SELECT target, source, relation FROM edge WHERE target IN (SELECT path FROM here))"
                " SELECT a, b, relation FROM pair JOIN note ON note.path = b WHERE ? OR note.external ORDER BY a, b, relation DESC",
                (json.dumps(list(frontier)), not external),
            ).fetchall():
                if other in seen:
                    continue
                seen.add(other)
                following[other] = [*frontier[here], relation or "링크", _title(index, other)]
                if other not in found or (distance, rank) < found[other][:2]:
                    found[other] = (distance, rank, following[other][:-1])
            frontier = following
    order = sorted(found, key=lambda path: (*found[path][:2], path))[:_NEIGHBORS]
    return {path: found[path][2] for path in order if path not in starts}


def _by_coverage(index: Index, wanted: list[str], paths: list[str]) -> list[str]:
    scores = {}
    for path in paths:
        rows = index.db.execute(
            "SELECT terms.title || ' ' || terms.names || ' ' || terms.heading || ' ' || terms.body"
            " FROM terms JOIN chunk ON chunk.id = terms.rowid WHERE chunk.path = ?",
            (path,),
        )
        scores[path] = _coverage(wanted, " ".join(text for (text,) in rows))
    return sorted((path for path in paths if scores[path] > 0), key=lambda path: -scores[path])


def _coverage(wanted: list[str], text: str) -> float:
    present = set(text.split())
    return sum(token in present for token in wanted) / len(wanted) if wanted else 0.0


def _merge(lists: list[list[str]]) -> list[str]:
    """점수의 단위가 서로 다르므로 순위만 더한다(RRF)."""
    scores: dict[str, float] = {}
    for paths in lists:
        for rank, path in enumerate(paths, 1):
            scores[path] = scores.get(path, 0.0) + 1 / (_RRF + rank)
    return sorted(scores, key=lambda path: (-scores[path], path))


def _passages(index: Index, path: str, chunks: list[int] | None, wanted: list[str]) -> list[Passage]:
    """질문과 겹치는 문단을 고른다. 제목만 맞았거나 연결로 찾았으면 첫 문단을 보여 준다."""
    rows = index.db.execute("SELECT id, line, section, text FROM chunk WHERE path = ? ORDER BY id", (path,)).fetchall()
    rows = {row[0]: Passage(*row[1:]) for row in rows if row[3].strip()}
    matched = [rows[chunk] for chunk in chunks or () if chunk in rows and _coverage(wanted, " ".join(tokens(rows[chunk].text)))]
    return matched[:_PASSAGES] or list(rows.values())[:1]


def _title(index: Index, path: str) -> str:
    return index.db.execute("SELECT title FROM note WHERE path = ?", (path,)).fetchone()[0]


def _group(rows) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for path, chunk in rows:
        found.setdefault(path, []).append(chunk)
    return found


def _unique(values: list) -> list:
    return list(dict.fromkeys(values))
