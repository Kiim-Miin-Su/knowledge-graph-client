"""공개 글의 주제를 찾아 놓을 폴더를 정한다. AI를 부르지 않고, 이미 있는 폴더와 등록한 개념의 이름만 견준다."""
from __future__ import annotations

import re
from collections import Counter

from kgclient.concept import Concept
from kgclient.markdown import links, mask_code
from kgclient.vault import name_key, name_pattern, normalize

BROAD = {"dev"}  # 거의 모든 글이 들어가 폴더로 나누는 뜻이 없는 대분류
_RELATION = re.compile(r"^\s*[-*+][ \t]+(?:PART_OF|STUDIES|APPLIES)[ \t]+\[\[([^\]|#\\]+)")


class Topics:
    def __init__(self, places: list[str], homes: dict[str, str], concepts: list[Concept], domains: list[str]):
        """places는 이미 있는 폴더, homes는 폴더에 든 글의 제목과 파일명이 가리키는 폴더다."""
        self._homes = {name_key(name): folder for name, folder in homes.items()}
        self._domains = {name_key(name) for name in domains}
        self._by_id = {found.id: found for found in concepts}
        self._called: dict[str, str] = {}
        for place in sorted(places, key=lambda place: place.count("/"), reverse=True):  # 이름이 같으면 위쪽 폴더가 이긴다
            self._called[name_key(place.rsplit("/", 1)[-1])] = place
        self._names = {place: {place.rsplit("/", 1)[-1]} for place in places}  # 폴더마다 글에서 찾을 이름
        self._firm: dict[str, set[str]] = {}  # 본문에 스치듯 나와도 주제로 볼 만한 이름
        for place in places:
            if "/" not in place and name_key(place) not in self._domains:
                self._firm[place] = {place}
        known = [(found, self._home(found, set())) for found in concepts]
        for found, home in known:
            names = {found.structure.title, *found.structure.aliases}
            place = home or self._new(found)
            self._names.setdefault(place, set()).update(names)
            if home:
                self._firm.setdefault(place, set()).update(names)
            for name in names:
                self._called.setdefault(name_key(name), place)
        self._called.update({name_key(place): place for place in places})  # `msa/saga`처럼 전체 경로로 적은 태그

    def find(self, title: str, tags: list[str], domains: list[str], body: list[str]) -> str | None:
        """태그, 제목, 관계 링크, 본문, 그 밖의 링크, 대분류 순서로 찾는다. 짐작할 근거가 모자라면 None이다."""
        lines = mask_code(body)
        marked = [self._called.get(name_key(tag)) for tag in tags]
        marked += self._in_title(title)
        targets = [match[1].strip() for match in map(_RELATION.match, lines) if match]
        marked += [self._linked(target) for target in targets]
        folders = [folder for folder in marked if folder]
        if folders:
            best = folders[0]
            for folder in folders:  # 같은 갈래라면 더 자세한 폴더로 내려간다
                best = folder if folder.startswith(best + "/") else best
            return best
        near = {folder for link in links(body) if link.wiki and (folder := self._linked(link.target))}
        return self._in_body("\n".join(lines)) or _shared(near) or next(
            (_slug(name) for name in domains if name_key(name) in self._domains and name_key(name) not in BROAD), None
        )

    def _in_title(self, title: str) -> list[str]:
        """제목은 '상위 주제 · 구체 개념'으로 적으므로 앞에 나온 이름이 먼저다."""
        text = normalize(title)
        found = [(match.start(), match.start() - match.end(), place) for place, names in self._names.items() for match in _any(names).finditer(text)]
        return [place for _, _, place in sorted(found)]

    def _in_body(self, text: str) -> str | None:
        """한 주제가 두 번 이상, 다른 주제보다 많이 나올 때만 고른다."""
        text = normalize(text)
        counts = Counter({place: len(_any(names).findall(text)) for place, names in self._firm.items()})
        most = max(counts.values(), default=0)
        return _shared({place for place, count in counts.items() if count == most}) if most >= 2 else None

    def _linked(self, target: str) -> str | None:
        return self._homes.get(name_key(target)) or self._called.get(name_key(target))

    def _home(self, found: Concept, seen: set[str]) -> str | None:
        """이 개념의 글을 둘 폴더. 이름이 같은 폴더, 그 개념의 공개 글이 든 폴더, 상위 개념의 폴더, 대분류 순이다."""
        if found.id in seen:
            return None
        names = [found.structure.title, *found.structure.aliases]
        for known in (self._called, self._homes):
            for name in names:
                if name_key(name) in known:
                    return known[name_key(name)]
        for parent in found.structure.parents:
            home = self._home(self._by_id[parent], seen | {found.id}) if parent in self._by_id else None
            if home:
                return home
        return next((_slug(name) for name in found.structure.domains if name_key(name) not in BROAD), None)

    @staticmethod
    def _new(found: Concept) -> str:
        names = [found.structure.title, *found.structure.aliases]
        return _slug(min((name for name in names if name.isascii()), key=len, default=names[0]))


def _shared(places: set[str]) -> str | None:
    """모두 한 갈래에 있으면 그중 가장 위의 폴더."""
    top = min(places, key=len, default=None)
    return top if top and all(place == top or place.startswith(top + "/") for place in places) else None


def _any(names: set[str]) -> re.Pattern:
    """긴 이름부터 견줘 'DDD (도메인 주도 설계)'를 한 번으로 센다."""
    return re.compile("|".join(name_pattern(name).pattern for name in sorted(names, key=len, reverse=True)))


def _slug(name: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "-", normalize(name)).strip("-")
