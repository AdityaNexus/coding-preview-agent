import pytest

from skill_reviewer import report
from skill_reviewer.agents import initial_state
from skill_reviewer.tools import Toolbox, code_matches, extract_tool_call, locate_lines


def test_quote_threshold():
    assert code_matches(" 3| bcdefg", "abcdefghij")
    assert not code_matches("bcdef", "abcdefghij")
    assert not code_matches("xxxxxx", "abcdefghij")
    assert code_matches("a = 1", "  a   =  1")


@pytest.mark.parametrize("text, expected", [
    ("finish", ("finish", {})),
    ('text {"name":"load_skill","arguments":{"name":"python"}}', ("load_skill", {"name": "python"})),
    ('{"name":"unknown"}', None),
    ('{"name":[]}', None),
    ("load_skill", None),
    ("Let me finish this file", None),
])
def test_recovery(text, expected):
    assert extract_tool_call(text) == expected


def test_snapping_and_duplicates(tmp_path):
    lines = ["value = 1", "", "", "value = 1"]
    (tmp_path / "a.py").write_text("\n".join(lines))
    assert locate_lines(lines, "value = 1", 3) == [4, 1]
    state = initial_state(["a.py"])
    state["skills_loaded"] = ["skill:python"]
    add = Toolbox(tmp_path, {}).tool_add_finding
    for issue in ("first", "second", "first"):
        add(state, "", 3, "low", issue, "fix", "value =")
    assert [(f["line"], f["issue"]) for f in state["findings"]] == [(4, "first"), (4, "second")]
    assert state["findings"][0]["code"] == "value = 1"


@pytest.mark.parametrize("code, accepted", [("x =+ 1", 0), ("x =", 1)])
def test_syntax_and_report(tmp_path, code, accepted):
    (tmp_path / "a.py").write_text(code)
    state = initial_state(["a.py"])
    state["skills_loaded"] = ["skill:python"]
    Toolbox(tmp_path, {}).tool_add_finding(state, "", 1, "high", "Invalid SYNTAX", "fix", code)
    md, data = report.build(tmp_path, state["files"], {}, state, 0)
    assert len(data["findings"]) == data["files"][0]["findings"] == accepted
    assert f"## Findings ({accepted})" in md
    assert len(data["rejected"]) == 1 - accepted
    if not accepted:
        assert data["rejected"][0]["status"] == "rejected: the file parses"
        assert "## Rejected claims" in md and "No high-severity issues found." in md
