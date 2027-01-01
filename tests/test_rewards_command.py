"""/rewards against fake Discord objects and a fake database."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cogs import sessions as cog
from cogs.sessions import DAN_SESSION_LOGS_CHANNEL_ID, RewardRecipientsView, Sessions

DM = 1
SESSION = {"id": 7, "warhorn_session_id": "wh7", "session_name": "PS-DC-PUB-02 Endless Glory"}
PLAYERS = [
    {"discord_user_id": DM, "player_name": "Dan", "character_name": None},
    {"discord_user_id": 2, "player_name": "Ann", "character_name": "Axe"},
]


class Channel:
    def __init__(self, channel_id):
        self.id, self.mention, self.sent = channel_id, f"<#{channel_id}>", []

    async def send(self, text):
        self.sent.append(text)
        return SimpleNamespace(id=99, channel=self, jump_url="https://discord.test/99")


class Replies:
    def __init__(self):
        self.sent = []

    async def defer(self, **kwargs):
        pass

    async def send(self, text=None, **kwargs):
        self.sent.append((text, kwargs))

    send_message = send


@pytest.fixture
def run(monkeypatch):
    state = SimpleNamespace(saved=[], result={"id": 5, "replaced": [], "others": []}, session=SESSION, players=PLAYERS)
    logs, text = Channel(DAN_SESSION_LOGS_CHANNEL_ID), Channel(2)

    def save(reward, items, recipients):
        if isinstance(state.result, Exception):
            raise state.result
        state.saved.append((reward, items, recipients))
        return state.result

    def lookup():
        if isinstance(state.session, Exception):
            raise state.session
        return state.session

    monkeypatch.setattr(cog.db, "save_session_rewards", save)
    monkeypatch.setattr(cog.db, "get_rewards_session", lookup)
    monkeypatch.setattr(cog.db, "get_session_player_details", lambda session_id: state.players)
    monkeypatch.setattr(Sessions, "_warhorn_current_session_name", lambda self: "From Warhorn")

    def go(rewards="357.14gp, Brass Horn", **options):
        bot = SimpleNamespace(get_channel=lambda cid: logs if cid == DAN_SESSION_LOGS_CHANNEL_ID else text)
        self = Sessions.__new__(Sessions)
        self.bot = bot
        interaction = SimpleNamespace(user=SimpleNamespace(id=DM), response=Replies(), followup=Replies())
        asyncio.run(Sessions.rewards.callback(self, interaction, rewards, **options))
        return interaction.followup.sent[-1]

    return SimpleNamespace(go=go, state=state, logs=logs, text=text)


def test_rewards_are_saved_without_the_dm_as_a_recipient(run):
    reply, kwargs = run.go()
    reward, items, recipients = run.state.saved[0]
    assert "Saved." in reply and isinstance(kwargs["view"], RewardRecipientsView)
    assert (reward["session_id"], reward["dm_user_id"], reward["adventure_code"]) == (7, DM, "PS-DC-PUB-02")
    assert (reward["gold_gp"], reward["downtime_days"], reward["streaming_hours"]) == (Decimal("357.14"), 10, 2)
    assert reward["rewards_text"] == "357.14gp, Brass Horn"
    assert reward["posted_text"] == run.logs.sent[0]
    assert reward["discord_message_id"] == 99 and reward["source"] == "rewards_command"
    assert items == ["Brass Horn"]
    assert [p["discord_user_id"] for p in recipients] == [2]
    assert "<@1>" in run.logs.sent[0]  # the DM is still tagged


def test_failed_save_still_posts_and_says_so(run):
    run.state.result = RuntimeError("down")
    reply, kwargs = run.go()
    assert len(run.logs.sent) == len(run.text.sent) == 1
    assert "not saved" in reply and "https://discord.test/99" in reply and "view" not in kwargs


def test_failed_session_lookup_still_posts(run):
    run.state.session = RuntimeError("down")
    run.go()
    assert run.logs.sent[0].startswith("From Warhorn, 10 downtime")


def test_no_session_saves_with_unknown_recipients(run):
    run.state.session = None
    reply, _ = run.go()
    reward, _, recipients = run.state.saved[0]
    assert reward["session_id"] is None and reward["adventure"] == "From Warhorn"
    assert recipients == [] and reward["recipients_known"] is False
    assert "pick who received rewards" in reply


def test_a_different_adventure_is_not_tied_to_the_logged_session(run):
    run.go(adventure="PS-DC-PUB-10 Absent without Leave")
    reward, _, recipients = run.state.saved[0]
    assert reward["session_id"] is None and reward["warhorn_session_id"] is None
    assert [p["discord_user_id"] for p in recipients] == [2]


def test_second_run_says_what_it_replaced_and_offers_other_adventures(run):
    run.state.result = {"id": 6, "replaced": ["Endless Glory"], "others": []}
    assert "replaces" in run.go()[0]
    run.state.result = {"id": 6, "replaced": [], "others": [{"id": 3, "adventure": "Wrong One"}]}
    reply, kwargs = run.go()
    assert "Wrong One" in reply
    assert [getattr(c, "label", None) for c in kwargs["view"].children][1] == "Replace Wrong One"


def test_full_message_keeps_its_own_adventure_and_streaming(run):
    run.state.session = None
    run.go("PS-DC-PUB-03 Hunters, 10 downtime, level if you want it, 3 hours streaming, 400gp, Bessie")
    reward, items, _ = run.state.saved[0]
    assert reward["adventure"] == "PS-DC-PUB-03 Hunters"
    assert (reward["gold_gp"], reward["streaming_hours"], items) == (400, 3, ["Bessie"])


def test_picker_saves_people_but_not_bots_or_the_dm(monkeypatch):
    calls = []
    monkeypatch.setattr(cog.db, "set_reward_recipients", lambda *args: calls.append(args))

    async def scenario():
        view = RewardRecipientsView(5, [2], DM, [])
        user = lambda i, bot=False: SimpleNamespace(id=i, bot=bot, display_name=f"P{i}")  # noqa: E731
        view.picker = SimpleNamespace(values=[user(DM), user(3), user(4, bot=True)])
        interaction = SimpleNamespace(response=Replies())
        await view.save_recipients(interaction)
        return interaction.response.sent[0][0]

    assert asyncio.run(scenario()) == "Saved recipients: P3."
    assert calls == [(5, [{"discord_user_id": 3, "player_name": "P3"}])]
