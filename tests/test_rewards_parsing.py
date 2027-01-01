from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from utils.rewards import (
    adventure_code,
    game_night,
    parse_downtime,
    parse_gold_and_items,
    parse_streaming,
    same_adventure,
)


@pytest.mark.parametrize(
    ("text", "gold", "items"),
    [
        ("116.67gp each, ring of protection (guardian), scroll of tongues", "116.67",
         ["ring of protection (guardian)", "scroll of tongues"]),
        ("375g each, Flame tongue whip", "375", ["Flame tongue whip"]),
        ("1,000 gp each", "1000", []),
        ("500gp each (2500gp total), OIL OF SLIPPERINESS", "500", ["OIL OF SLIPPERINESS"]),
        ("33.33, Ouen’s badge trinket worth 20gp", "33.33", ["Ouen’s badge trinket worth 20gp"]),
        ("2, Flame tongue whip, 375g", "375", ["Flame tongue whip"]),
        ("40 gold + a trinket (bronze star), Candle", "40", ["a trinket (bronze star)", "Candle"]),
        ("2 hours streaming 357.14, Potion of Healing", "357.14", ["Potion of Healing"]),
        ("26.83, Spell Scrolls of Sleep, Magic Missile, and Mage Armor", "26.83",
         ["Spell Scrolls of Sleep, Magic Missile, and Mage Armor"]),
        ("10 downtime, level if you want it, gold 410 each, Greataxe +2", "410", ["Greataxe +2"]),
        ("ORB (IOUN STONE, FORTITUDE), 3 potions of healing", None,
         ["ORB (IOUN STONE, FORTITUDE)", "3 potions of healing"]),
    ],
)
def test_parse_gold_and_items(text, gold, items):
    assert parse_gold_and_items(text) == (Decimal(gold) if gold else None, items)


def test_parse_streaming_and_downtime():
    assert parse_streaming("2 hours streaming") == 2
    assert parse_streaming("~3 hours of streaming") == 3
    assert parse_streaming("2") == 2
    assert parse_streaming("none tonight") is None
    assert parse_downtime("x, 10 downtime, y") == 10
    assert parse_downtime("10 days downtime") == 10
    assert parse_downtime("no mention") is None


def test_adventure_code_and_same_adventure():
    assert adventure_code("PS-DC-PUB-02 Endless Glory") == "PS-DC-PUB-02"
    assert adventure_code("The Watcher in the Attic (DC-PoA-PND-3)") == "DC-POA-PND-3"
    assert adventure_code("DDAL00-05 Winter's Splendor") == "DDAL00-05"
    assert adventure_code("Snake-Eye Satellite") is None
    assert same_adventure("PS-DC-PUB-02", "PS-DC-PUB-02 Endless Glory")
    assert same_adventure("endless glory", "PS-DC-PUB-02 Endless Glory")
    assert not same_adventure("PS-DC-PUB-08 Unremembered Things", "PS-DC-PUB-10 Absent without Leave")
    assert not same_adventure("", "PS-DC-PUB-02 Endless Glory")


def test_game_night_counts_early_morning_as_the_night_before():
    assert game_night(datetime(2026, 6, 11, 0, 56, tzinfo=timezone.utc)) == date(2026, 6, 10)
    assert game_night(datetime(2026, 6, 11, 5, 0, tzinfo=timezone.utc)) == date(2026, 6, 10)
    assert game_night(datetime(2026, 6, 11, 16, 0, tzinfo=timezone.utc)) == date(2026, 6, 11)
