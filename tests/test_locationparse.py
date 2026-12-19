import pytest

from afriend.locationparse import Location, parse_location

NONE = Location(None, None, None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("src/a.py:38", ("src/a.py", 38, None)),
        ("src/a.py:34-45", ("src/a.py", 34, 45)),
        ("src/a.py:34-45,178", ("src/a.py", 34, 45)),
        ("src/a.py#L34-L45", ("src/a.py", 34, 45)),
        ("src/a.py:L34", ("src/a.py", 34, None)),
        ("src/a.py", ("src/a.py", None, None)),
        ("src/a.py:34 (in foo())", ("src/a.py", 34, None)),
        ("a.py:38, b.py:12", ("a.py", 38, None)),
        ("./src/a.py:3", ("src/a.py", 3, None)),
        ("src/Makefile:3", ("src/Makefile", 3, None)),
        (".gitignore", (".gitignore", None, None)),
        (".github/workflows/ci.yml:7", (".github/workflows/ci.yml", 7, None)),
        ("src/a.py:34; src/b.py:2", ("src/a.py", 34, None)),
        ("src/a.py:34;src/b.py:2", ("src/a.py", 34, None)),
        ("`src/a.py:34`", ("src/a.py", 34, None)),
        ("`src/a.py`:34", None),
        ("src/a.py:34:", ("src/a.py", 34, None)),
        ("src/a.py:34.", ("src/a.py", 34, None)),
        ("src/a.py:34)", ("src/a.py", 34, None)),
        ("`src/a.py:34`.", ("src/a.py", 34, None)),
        ("`src/a.py:34-45`,", ("src/a.py", 34, 45)),
        ("src/a.py.", ("src/a.py", None, None)),
        ("src/a.py:34-45).", ("src/a.py", 34, 45)),
        ("src/a.py:", ("src/a.py", None, None)),
    ],
)
def test_parse_location(raw, expected):
    assert parse_location(raw) == (NONE if expected is None else Location(*expected))


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "/etc/passwd:1",
        "../x.py:1",
        "src/../x.py:1",
        "src\\a.py:1",
        "https://x/y.py:1",
        "a.py:0",
        "a.py:9-3",
        "Section 3.2",
        "Section 4",
        "Line 34",
        "N/A",
        "lines 34-45 of src/a.py",
        "**src/a.py**",
        "Overall",
        "and/or",
        "yes/no",
        "e.g.",
        "e.g.)",
        "i.e.,",
        "a.py.",
        "3.2",
        "Makefile",
        "src/Makefile",
        "`/etc/passwd`:1",
        "`/etc/passwd:1`",
        "(../x.py:1)",
        "`../x.py:1`.",
        "`src\\a.py:1`",
        "`https://x/y.py:1`",
        "https://x/y.py:1).",
        "`**src/a.py**`",
        "`Section 4`",
        "`Overall`.",
        "`a.py:0`",
        "``",
        "`",
        ";",
        "  ;  src/a.py:3",
    ],
)
def test_rejects_unsafe_or_invalid(raw):
    assert parse_location(raw) == NONE
