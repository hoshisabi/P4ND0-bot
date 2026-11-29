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


def merged_rank(old_rank: int | None, new_rank: int | None) -> int | None:
    """Rank to keep when one player's request for ``old`` merges into their request for ``new``: the better one."""
    ranks = [rank for rank in (old_rank, new_rank) if rank is not None]
    return min(ranks) if ranks else None
