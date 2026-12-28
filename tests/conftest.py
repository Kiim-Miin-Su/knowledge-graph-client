import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))


def note_text(
    note_id, *, title="제목", type_="record", kind="study", aliases="[]", source="", mine="", references="", ai="off"
):
    return (
        f'---\nschema_version: 1\nid: "{note_id}"\ntype: {type_}\nkind: {kind}\ndomains: [Dev]\ncontext_ids: []\n'
        f'aliases: {aliases}\nai: "{ai}"\npublication_candidate: false\n---\n'
        f"# {title}\n\n## 원문\n{source}\n\n## 내 기록\n{mine}\n\n## 참조\n{references}\n\n## AI 제안\n"
    )


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    for name in ("Local/Inbox", "Local/Study", "Sync/Inbox"):
        (root / name).mkdir(parents=True)
    return root


@pytest.fixture
def put(vault):
    def write(relative, text):
        path = vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    return write
