"""The rewards SQL against a real MariaDB. Skipped unless a throwaway local server is running:

    REWARDS_TEST_DB=1 DATABASE_HOST=127.0.0.1 DATABASE_USER=root DATABASE_NAME=rewards_test pytest tests/test_rewards_db.py
"""
import os
from datetime import date
from decimal import Decimal

import pytest

from scripts.backfill_rewards import apply
from utils import db

pytestmark = pytest.mark.skipif(
    os.getenv("REWARDS_TEST_DB") != "1" or os.getenv("DATABASE_HOST") != "127.0.0.1",
    reason="needs a throwaway local MariaDB",
)


def query(sql):
    conn = db._connect()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(sql)
        return cursor.fetchall()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def tables():
    assert os.getenv("DATABASE_NAME") == "rewards_test"
    conn = db._connect()
    cursor = conn.cursor()
    for table in ("session_rewards", "session_reward_items", "session_reward_recipients"):
        cursor.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()
    conn.close()
    db.init_schema()
    db.init_schema()  # running it again is harmless


def reward(message_id, adventure="AB-1 One", session_id=None, day=date(2026, 7, 8)):
    return {"session_id": session_id, "session_date": day, "adventure": adventure, "rewards_text": "5gp ❖",
            "gold_gp": Decimal("416.67"), "discord_message_id": message_id, "source": "rewards_command",
            "recipients_known": True}


ANN = {"discord_user_id": 11, "player_name": "Ann", "character_name": "Axe"}


def test_second_run_supersedes_the_same_session_only():
    first = db.save_session_rewards(reward(1, session_id=3), ["Wand"], [ANN])
    other = db.save_session_rewards(reward(2, "AB-2 Two"), [], [])
    last_week = db.save_session_rewards(reward(3, session_id=3, day=date(2026, 7, 1)), [], [])
    again = db.save_session_rewards(reward(4, session_id=3), ["Hat", "Wand"], [ANN])
    assert other["others"] == [{"id": first["id"], "adventure": "AB-1 One"}] and last_week["others"] == []
    assert again["replaced"] == ["AB-1 One"] and [o["id"] for o in again["others"]] == [other["id"]]
    current = {r["id"] for r in query("SELECT id FROM session_rewards WHERE superseded_by IS NULL")}
    assert current == {other["id"], last_week["id"], again["id"]}
    db.supersede_session_rewards([other["id"]], again["id"])
    assert query(f"SELECT superseded_by s FROM session_rewards WHERE id={other['id']}")[0]["s"] == again["id"]
    assert [r["item_name"] for r in query(
        f"SELECT item_name FROM session_reward_items WHERE reward_id={again['id']} ORDER BY position")] == ["Hat", "Wand"]
    assert query("SELECT gold_gp FROM session_rewards LIMIT 1")[0]["gold_gp"] == Decimal("416.67")


def test_changing_recipients_keeps_characters_of_those_who_stay():
    saved = db.save_session_rewards(reward(1), [], [ANN, {"discord_user_id": 12, "player_name": "Bo"}])
    db.set_reward_recipients(saved["id"], [{"discord_user_id": 11, "player_name": "Ann2"},
                                           {"discord_user_id": 13, "player_name": "Cy"}])
    rows = query("SELECT discord_user_id, character_name FROM session_reward_recipients ORDER BY discord_user_id")
    assert rows == [{"discord_user_id": 11, "character_name": "Axe"}, {"discord_user_id": 13, "character_name": None}]


def test_backfill_apply_runs_once_and_links_replaced_posts():
    records = [
        {"message_id": "1", "replaced_by": "2", "reward": reward(1), "items": ["Wand"], "recipients": []},
        {"message_id": "2", "replaced_by": None, "reward": reward(2), "items": [],
         "recipients": [{"discord_user_id": None, "player_name": n} for n in ("X", "Y")]},
    ]
    assert apply(db, records, create_tables=True) == 2
    assert apply(db, records, create_tables=False) == 0
    rows = query("SELECT id, superseded_by FROM session_rewards ORDER BY id")
    assert rows[0]["superseded_by"] == rows[1]["id"] and rows[1]["superseded_by"] is None
    assert len(query("SELECT id FROM session_reward_recipients")) == 2
