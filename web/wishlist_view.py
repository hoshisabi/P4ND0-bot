"""Shape wishlist rows for the web page. No web-framework imports, so it can be unit-tested."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from utils.adventure_catalog import canonical_catalog_name, normalize
from utils.warhorn_api import parse_warhorn_dt
from utils.wishlist_format import build_player_wishlists, build_wishlist_catalog, match_wishlist_adventure

EASTERN = ZoneInfo("America/New_York")


def _player_names(entries: list[dict]) -> dict[int, str]:
    """Newest display name per player, matching ``build_player_wishlists``."""
    return {player["discord_user_id"]: player["display_name"] for player in build_player_wishlists(entries)}


def _last_run_by_adventure(adventures: list[str], recent_sessions: list[dict]) -> dict[str, datetime]:
    catalog = [{"adventure": name} for name in adventures]
    last_run: dict[str, datetime] = {}
    for session in recent_sessions:
        matched = match_wishlist_adventure(catalog, session["name"])
        if not matched:
            continue
        played = parse_warhorn_dt(session["startsAt"]).astimezone(EASTERN)
        if matched not in last_run or played > last_run[matched]:
            last_run[matched] = played
    return last_run


def build_adventure_rows(entries: list[dict], recent_sessions: list[dict], catalog: list[dict]) -> list[dict]:
    """One row per requested adventure, with catalog details and cleanup hints.

    ``suggested_name`` is the catalog spelling when the stored name differs
    from it. ``duplicates`` lists other stored names that resolve to the same
    adventure, so they can be merged.
    """
    names = _player_names(entries)
    by_catalog_name = {entry["name"]: entry for entry in catalog}
    adventures = [item["adventure"] for item in build_wishlist_catalog(entries)]
    last_run = _last_run_by_adventure(adventures, recent_sessions)

    requesters: dict[str, list[dict]] = {}
    first_added: dict[str, datetime] = {}
    for entry in entries:
        adventure = entry["adventure"]
        requesters.setdefault(adventure, []).append({
            "id": entry["discord_user_id"],
            "name": names.get(entry["discord_user_id"]) or f"user {entry['discord_user_id']}",
        })
        created = entry.get("created_at")
        if created and (adventure not in first_added or created < first_added[adventure]):
            first_added[adventure] = created

    canonical: dict[str, str | None] = {}
    groups: dict[str, list[str]] = {}
    for adventure in adventures:
        canonical[adventure] = adventure if adventure in by_catalog_name else canonical_catalog_name(adventure, catalog)
        key = normalize(canonical[adventure] or adventure) or adventure.casefold()
        groups.setdefault(key, []).append(adventure)

    rows = []
    for adventure in adventures:
        catalog_name = canonical[adventure]
        info = by_catalog_name.get(catalog_name) if catalog_name else None
        key = normalize(catalog_name or adventure) or adventure.casefold()
        rows.append({
            "adventure": adventure,
            "requesters": sorted(requesters[adventure], key=lambda r: r["name"].casefold()),
            "in_catalog": info is not None,
            "suggested_name": catalog_name if catalog_name and catalog_name != adventure else None,
            "hours": info["hours"] if info else "",
            "tier": info["tier"] if info else None,
            "prepped": bool(info and info.get("prepped")),
            "last_run": last_run.get(adventure),
            "first_added": first_added.get(adventure),
            "duplicates": [other for other in groups[key] if other != adventure],
        })
    return rows


def find_played_matches(entries: list[dict], logged_players: list[dict]) -> list[dict]:
    """Wishlist entries whose player was logged (by /gotime) in a session of that adventure.

    ``checked`` is True when the latest such session started after the request
    was made; a request made after playing may be a replay request, so it is
    left for the admin to decide. Both timestamps are naive UTC from the DB.
    """
    names = _player_names(entries)
    catalog = build_wishlist_catalog(entries)
    by_key = {(entry["discord_user_id"], entry["adventure"]): entry for entry in entries}

    latest: dict[tuple[int, str], dict] = {}
    for row in logged_players:
        adventure = match_wishlist_adventure(catalog, row["session_name"])
        key = (row["discord_user_id"], adventure)
        if not adventure or key not in by_key:
            continue
        if key not in latest or row["session_starts_at"] > latest[key]["session_starts_at"]:
            latest[key] = row

    matches = []
    for (user_id, adventure), row in latest.items():
        requested = by_key[(user_id, adventure)].get("created_at")
        played = row["session_starts_at"]
        matches.append({
            "user_id": user_id,
            "name": names.get(user_id) or f"user {user_id}",
            "adventure": adventure,
            "session_name": row["session_name"],
            "played_at": played.replace(tzinfo=timezone.utc),
            "requested_at": requested.replace(tzinfo=timezone.utc) if requested else None,
            "checked": requested is None or played > requested,
        })
    matches.sort(key=lambda m: (m["played_at"], m["adventure"].casefold(), m["name"].casefold()), reverse=True)
    return matches


def build_player_rows(entries: list[dict]) -> list[dict]:
    return build_player_wishlists(entries)


def picker_players(members: list[dict] | None, entries: list[dict]) -> list[dict]:
    """Players offered in the add form: Discord members when available, else known wishlist players."""
    if members:
        return sorted(members, key=lambda m: m["name"].casefold())
    return [
        {"id": player["discord_user_id"], "name": player["display_name"]}
        for player in build_player_wishlists(entries)
    ]
