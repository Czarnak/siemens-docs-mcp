"""Version labels as Siemens writes them, compared by meaning instead of spelling."""
import pytest

from siemens_docs_mcp.versions import version_key


@pytest.mark.parametrize("a, b", [
    ("V21.1", "21.1"),
    ("v3.2.1", "V3.2.1"),
    ("V21", "21.00.00.00"),
    ("V21.1", "21.01.00.00"),
    (" V21 ", "V21"),
    ("V8.2 Upd5", "v8.2 upd 5"),
])
def test_same_version_spelled_differently(a, b):
    assert version_key(a) == version_key(b) is not None


@pytest.mark.parametrize("a, b", [("V21", "V21.1"), ("V21", "V21 Update 1"), ("V21", "V2.1"), ("V21 Update 1", "V21.1")])
def test_different_versions_stay_separate(a, b):
    assert version_key(a) != version_key(b)


def test_sorts_by_number_not_text():
    labels = ["V21.1", "V9", "V21 Update 10", "V21", "V20", "V21 Update 2"]
    assert sorted(labels, key=version_key) == ["V9", "V20", "V21", "V21 Update 2", "V21 Update 10", "V21.1"]


@pytest.mark.parametrize("label", ["", "-", "latest", "V", "V21 (preview build)", "V21..1"])
def test_label_that_is_not_a_version(label):
    assert version_key(label) is None
