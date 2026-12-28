"""Two people editing the same notes."""

from app.ideamerge import merge_notes

BASE = "One.\n\nTwo.\n\nThree."


def test_edits_in_different_places_both_survive():
    ours, theirs = BASE.replace("One", "Uno"), BASE.replace("Three", "Tres")
    assert merge_notes(BASE, ours, theirs) == "Uno.\n\nTwo.\n\nTres."


def test_the_same_place_keeps_both_rather_than_dropping_one():
    merged = merge_notes(BASE, BASE.replace("Two", "Deux"), BASE.replace("Two", "Dos"))
    assert "Deux." in merged and "Dos." in merged


def test_one_side_untouched_is_the_other():
    assert merge_notes(BASE, BASE, "new") == "new"
    assert merge_notes(BASE, "new", BASE) == "new"
    assert merge_notes("", "mine", "") == "mine"
