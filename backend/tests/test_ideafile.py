"""Reading and writing the IDEA.md format."""

from __future__ import annotations

from app.ideafile import (
    normalize_site,
    parse_idea_file,
    render_idea_file,
    render_reference_file,
)


def test_render_parse_round_trip():
    text = render_idea_file(
        title="My idea",
        notes="Some notes.\n\nMore notes.",
        status="active",
        progress=60,
        todos=[("set up repo", True), ("build MVP", False)],
    )
    parsed = parse_idea_file(text)
    assert parsed.title == "My idea"
    assert parsed.notes == "Some notes.\n\nMore notes."
    assert parsed.status == "active"
    assert parsed.progress == 60
    assert parsed.todos == [("set up repo", True, None), ("build MVP", False, None)]


def test_rendered_file_documents_its_own_format():
    """A seeded file has to teach its own rules — it's all the next editor sees.

    The two things that silently cost a whole list: guessing the heading name,
    and not knowing the section exists at all. Beyond the format, the file also
    has to say what it is *for*: an agent handed the repo will otherwise track
    its work in a TODO.md or a plan nobody on the board can see.
    """
    text = render_idea_file(
        title="Fresh", notes="", status="idea", progress=0, todos=[]
    )
    assert "## Todos" in text  # present even with nothing in it
    assert "<!--" in text and "-->" in text
    for rule in ("## ToDo", "exact text", "one line", "the board", "(#12)"):
        assert rule in text
    for instruction in ("This file is the to-do list", "TODO.md", "open a real issue"):
        assert instruction in text

    # ...and none of it leaks onto the board or into the list.
    parsed = parse_idea_file(text)
    assert parsed.title == "Fresh"
    assert parsed.notes == ""
    assert parsed.todos == []
    # Re-rendering what we parsed reproduces the file, so guidance doesn't
    # accumulate or churn the sha across pull/push cycles.
    assert (
        render_idea_file(
            title=parsed.title,
            notes=parsed.notes,
            status="idea",
            progress=0,
            todos=parsed.todos,
        )
        == text
    )


def test_comments_are_stripped_not_stored():
    """Comments must vanish wherever they sit — including "- [ ]" inside them."""
    parsed = parse_idea_file(
        "# T\n\n<!-- multi\nline\n- [ ] not a real todo\n-->\n\nreal notes\n"
        "<!-- inline -->\n\n## Todos\n\n<!-- ignore me -->\n- [x] real\n"
    )
    assert parsed.notes == "real notes"
    assert parsed.todos == [("real", True, None)]


def test_parse_lenient():
    # No frontmatter, no title, stray text in the todos section, later section.
    parsed = parse_idea_file(
        "just some notes\n\n## To-Dos\nnot an item\n- [X] shipped\n* [ ] next\n\n## Links\nmore"
    )
    assert parsed.title is None
    assert parsed.status is None
    assert parsed.progress is None
    assert parsed.todos == [("shipped", True, None), ("next", False, None)]
    assert "just some notes" in parsed.notes
    assert "## Links" in parsed.notes


def test_parse_bad_frontmatter_values():
    parsed = parse_idea_file("---\nstatus: bogus\nprogress: lots\n---\nbody")
    assert parsed.status is None
    assert parsed.progress is None
    assert parsed.notes == "body"


def test_issue_reference_round_trips():
    text = render_idea_file(
        title="T",
        notes="",
        status="active",
        progress=0,
        todos=[("plain item", False), ("issue item", True, 12)],
    )
    assert "- [ ] plain item\n" in text
    assert "- [x] issue item (#12)\n" in text
    assert parse_idea_file(text).todos == [
        ("plain item", False, None),
        ("issue item", True, 12),
    ]


def test_issue_reference_parsing_edge_cases():
    parsed = parse_idea_file(
        "## Todos\n"
        "- [ ] no ref\n"
        "- [ ] spaced   (#7)\n"
        "- [ ] (#9)\n"          # nothing but a reference: stays literal text
        "- [ ] mid (#3) text\n"  # only a trailing ref counts
    )
    assert parsed.todos == [
        ("no ref", False, None),
        ("spaced", False, 7),
        ("(#9)", False, None),
        ("mid (#3) text", False, None),
    ]


def test_public_is_off_unless_the_file_says_so():
    assert parse_idea_file("---\nstatus: idea\n---\n\n# A\n").public is False
    assert parse_idea_file("---\npublic: true\n---\n\n# A\n").public is True
    assert parse_idea_file("---\npublic: yes\n---\n\n# A\n").public is True
    # A typo costs the flag, never publishes the tile.
    assert parse_idea_file("---\npublic: ture\n---\n\n# A\n").public is False


def test_a_private_idea_renders_exactly_as_it_did_before_the_flag():
    kwargs = dict(title="A", notes="n", status="idea", progress=0, todos=[], rank="m")

    def frontmatter(text: str) -> str:
        return text.split("---")[1]

    assert "public" not in frontmatter(render_idea_file(**kwargs))
    assert "public: true" in frontmatter(render_idea_file(**kwargs, public=True))
    assert "public" not in render_reference_file(repo="o/r", rank="m", color="#123456")


def test_a_site_is_a_web_address_with_https_assumed():
    assert normalize_site("hydrow.example.net") == "https://hydrow.example.net"
    assert normalize_site("http://x.example/app") == "http://x.example/app"
    assert normalize_site("  ") is None
    assert normalize_site("not a site") is None
    assert normalize_site("javascript:alert(1)") is None


def test_site_keys_round_trip_and_stay_out_of_files_without_them():
    plain = render_idea_file(title="A", notes="", status="idea", progress=0, todos=[])
    assert "site" not in plain.split("---")[1]

    shown = render_idea_file(
        title="A", notes="", status="idea", progress=0, todos=[],
        site="https://a.example", site_public=True,
    )
    parsed = parse_idea_file(shown)
    assert (parsed.site, parsed.site_public) == ("https://a.example", True)

    hidden = parse_idea_file("---\nsite: a.example\n---\n\n# A\n")
    assert (hidden.site, hidden.site_public) == ("https://a.example", False)
    # site_public means nothing without a site.
    assert parse_idea_file("---\nsite_public: true\n---\n\n# A\n").site_public is False


def test_the_guidance_explains_the_public_page():
    from app.ideafile import GUIDANCE
    assert "site_public" in GUIDANCE and "FIRST PARAGRAPH" in GUIDANCE
