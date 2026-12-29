import pytest
from check_public import find

HEX = "0123456789abcdef" * 2


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("Notes/Inbox/a.md", ""),
        ("Local/Inbox/a.md", ""),
        ("docs/n-a1.md", ""),
        (".env", ""),
        ("a.md", "https://app.notion." + "com/p/title-" + HEX),
        ("a.py", "TOKEN = 'ntn" + "_" + "a1" * 20 + "'"),
        ("a.md", "/Users" + "/someone/notes"),
    ],
)
def test_private_content_is_found(path, text):
    assert find(path, text)


def test_ordinary_code_passes():
    assert find("src/a.py", "https://developers.notion.com/reference/intro") == []
