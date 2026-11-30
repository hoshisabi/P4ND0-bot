"""Top 3 ranking rules for the adventure wishlist. Pure functions, no database."""

TOP_PICKS = 3


def reorder_top_picks(current: list[str], adventure: str, rank: int | None) -> list[str]:
    """A player's Top 3, best first, after putting ``adventure`` at ``rank`` (1-based) or unranking it (None).

    Picks at or below ``rank`` move down one; anything pushed past #3 drops out.
    A rank past the end of a short list lands at the end, so ranks stay 1..n.
    """
    picks = [name for name in current if name != adventure]
    if rank is not None:
        if not 1 <= rank <= TOP_PICKS:
            raise ValueError(f"rank must be 1-{TOP_PICKS}, not {rank}")
        picks.insert(min(rank, len(picks) + 1) - 1, adventure)
    return picks[:TOP_PICKS]


def initial_top_picks(entries: list[dict]) -> dict[tuple[int, str], int]:
    """Starting ranks when the Top 3 columns are first added: each player's oldest requests become #1, #2, #3.

    ``entries`` need ``discord_user_id``, ``adventure`` and ``created_at``. Returns ``{(user id, adventure): rank}``.
    """
    by_user: dict[int, list[dict]] = {}
    for entry in entries:
        by_user.setdefault(entry["discord_user_id"], []).append(entry)
    ranks = {}
    for user_id, user_entries in by_user.items():
        oldest = sorted(user_entries, key=lambda e: (e["created_at"] is None, e["created_at"] or 0, e["adventure"].casefold()))
        for rank, entry in enumerate(oldest[:TOP_PICKS], start=1):
            ranks[(user_id, entry["adventure"])] = rank
    return ranks


def merged_rank(old_rank: int | None, new_rank: int | None) -> int | None:
    """Rank to keep when one player's request for ``old`` merges into their request for ``new``: the better one."""
    ranks = [rank for rank in (old_rank, new_rank) if rank is not None]
    return min(ranks) if ranks else None
