"""`gates.street_addresses` and `make ingest-address-report FILE=` (OWNER RULING
2026-09-30: narration never voices a street address unless the story is about it).
The P4 rule is a prompt rule, not a refusing gate, so this is how a real run shows
whether it holds: job-B replay r2 voiced an address in 6 of its story beats. $0.
"""

from __future__ import annotations

import json

import scripts.ingest_address_report as report
from src.ingest import gates
from tests.ingest_helpers import minimal_beat, stamp


def test_street_addresses_finds_numbered_streets_and_avenues_only():
    """[undo: drop the "at/on <n>th Street" alternative → the Met line loses a match]"""
    assert gates.street_addresses(
        "This is 1000 Fifth Avenue, at East 82nd Street. It was founded in 1870."
    ) == ["1000 Fifth Avenue", "at East 82nd Street"]
    assert gates.street_addresses("It moved from its first home on 54th Street.") == [
        "on 54th Street"
    ]
    assert gates.street_addresses("Frick Madison stands at 945 Madison Ave.") == [
        "945 Madison Ave"
    ]
    for clean in (
        "Fifth Avenue was once called Millionaires' Row.",
        "The museum opened in 1959 after 13 years of delay.",
        "Over six million people come through each year.",
    ):
        assert gates.street_addresses(clean) == [], clean


def _beat(slug: str, text: str, beat_type: str = "anecdote") -> dict:
    beat = stamp(minimal_beat(story_slug=slug, beat_id=f"new_york/test-poi/{slug}",
                              beat_type=beat_type))
    beat["narration"]["text"] = text
    return beat


def test_the_report_counts_story_beats_apart_from_practicalities(tmp_path, capsys):
    beats = [
        _beat("met", "This is 1000 Fifth Avenue, at East 82nd Street."),
        _beat("first-home", "The collection first hung on 54th Street."),
        _beat("clean", "The building was finished in 1959."),
        _beat("visiting", "The museum is at 945 Madison Ave.", "practicalities"),
    ]
    path = tmp_path / "beats.json"
    path.write_text(json.dumps(beats), encoding="utf-8")

    assert report.main(["--file", str(path)]) == 0

    out = capsys.readouterr().out
    assert "STORY met: 1000 Fifth Avenue | at East 82nd Street p5=" in out
    assert "STORY first-home: on 54th Street p5=keeps" in out
    assert "PRACTICAL visiting: 945 Madison Ave p5=" in out
    assert "clean" not in out
    assert "beats=4 story_with_address=2 practicalities_with_address=1" in out


ADDRESS_ONLY = (
    "The Guggenheim Museum stands at 1071 Fifth Ave at E 89th St.",
    "The Met Breuer is at 945 Madison Ave at E 75th St.",
    "The Cooper Hewitt is located at 2 E. 91st St. at Fifth Avenue.",
    "The address of the Guggenheim Museum is 1071 Fifth Ave, at E 89th St.",
    "The American Folk Art Museum is located at 2 Lincoln Square, on Columbus Avenue at "
    "66th Street.",
)
STORY_CLAIMS = (
    "Solomon R Guggenheim opened a temporary museum on 54th St called the Museum of "
    "Non-Objective Painting in 1939.",
    "The Frick Collection was housed for decades in Henry Clay Frick's ornate neoclassical "
    "mansion at 70th Street and Fifth Avenue.",
    "The Q train stops at Lexington Ave and 63rd St.",
    "The museum, which is at 1071 Fifth Ave, opened in 1959.",
)


def test_a_claim_that_only_says_where_the_place_stands_is_told_apart_from_a_story():
    """The r3 replay's real claims (2026-09-30). [undo: let any lowercase word through the
    tail check → "which is at 1071 Fifth Ave, opened in 1959" counts → RED]"""
    for text in ADDRESS_ONLY:
        assert gates.address_only_claim(text), text
    for text in STORY_CLAIMS:
        assert not gates.address_only_claim(text), text


def test_a_location_between_two_cross_streets_is_still_address_only():
    """The Moon re-run's real claims (2026-11-30): "between 42nd and 43rd streets" ends on
    the plural, which the street-word list lacked, so all three passed as story and their
    addresses could be narrated. [undo: drop "streets" from _ADDRESS_WORD_TEXT → RED]"""
    for text in (
        "The Chrysler Building stands at 405 Lexington Avenue between 42nd and 43rd streets.",
        "Radio City Music Hall stands at 1260 6th Avenue between 50th and 51st streets.",
        "St. Patrick's Cathedral stands on 5th Avenue between 50th and 51st streets.",
    ):
        assert gates.address_only_claim(text), text


def test_a_sentence_is_flagged_only_for_an_address_an_address_only_claim_gives():
    claims = [ADDRESS_ONLY[0], STORY_CLAIMS[0]]
    told = [
        "Frank Lloyd Wright designed this building.",
        "The museum stands at 1071 Fifth Avenue, at East 89th Street.",
        "In 1939 he opened a temporary museum on 54th Street.",
    ]
    flagged = gates.place_address_sentences(told, claims, "Solomon R. Guggenheim Museum")
    assert [sentence for sentence, _reason in flagged] == [told[1]]
    assert "street address" in flagged[0][1]
    assert gates.place_address_sentences(
        told, list(STORY_CLAIMS), "Solomon R. Guggenheim Museum"
    ) == []


def test_a_building_in_a_story_about_a_whole_neighbourhood_keeps_its_address():
    claims = ["The Scribner House stands at 9 East 66th Street."]
    told = ["The Scribner House stands at 9 East 66th Street."]
    assert gates.place_address_sentences(told, claims, "Upper East Side") == []
    assert gates.place_address_sentences(told, claims, "Scribner House")
