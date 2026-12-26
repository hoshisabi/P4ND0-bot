# P4ND0 Bot - Tasks & Roadmap

## Immediate / High Priority

### 1. Pin the Message
- [ ] Pin the Warhorn schedule message in its channel, ensuring it remains at the bottom of the history if possible (auto-repost logic).

### 2. Database Migration (MySQL)
- [ ] **Migrate JSON Persistence to MySQL:** Move `watched_schedules.json`, `last_warhorn_sessions.json`, and `characters.json` to the Sparkedhost MySQL DB (`db-ash-04`).
    - Note: Verified `DATABASE_` credentials in `.env`.
    - Note: Use `collation='utf8mb4_unicode_ci'`.
- [ ] **Guild Configuration Table:** Create a table to store server-specific settings (e.g., `#session-logs` and `#dan-text` channel IDs) instead of hardcoding them.

### 3. Session Tracking & DM Logging
- [ ] **Implement SessionTracker:** Compare current heartbeat with the last one to detect games "starting" (start time between heartbeats).
- [ ] **Game Starting Announcement:** Post a "starting" message in the channel using the Warhorn scenario image.
    - Include the play location link (`format_play_location` in `utils/warhorn_api.py`), as `/schedule`, `/watch` and `/gotime` already do. The links come from Warhorn's `virtualTableTops.connectionUrl`; posting them publicly is intended (Warhorn marks the location non-public, the links get rotated).
- [ ] **Automated Reward Generation:**
    - [ ] Create `/logsession` slash command with parameters: `adventure_name`, `gold_reward`, `streaming_hours`, `items_received`.
    - [ ] **Player Scraping:** Automatically pull list of players from the current channel (Discord member list).
    - [ ] **Formatting:** Generate a markdown reward message including tags for all detected players.
    - [ ] **Automation:** Post to `#session_logs`, get ID, and post a link in the general/text channel.
    - Note: Complex magic item descriptions can remain manual (DM can use Avrae `!item`).

## Functional Enhancements

### DM Schedule Notifications (`/notify` / `/unnotify`)
User-centric opt-in to receive personal DM updates when the schedule changes. Distinct from `/watch` (which posts a live embed to a channel); this is about pushing a notification *to the user* when something is new or different.

- [ ] **`/notify` command:** User opts in. Bot stores their Discord user ID in a new `notify_subscribers.json` (or DB table). Responds ephemerally confirming subscription.
- [ ] **`/unnotify` command:** User opts out. Removes their ID from the subscriber list.
- [ ] **Change detection:** In the existing `update_warhorn_schedule` loop, when session data changes, identify *what specifically changed* (new session added, session cancelled, seat opened, etc.) and compose a short summary message.
- [ ] **DM delivery:** For each subscriber, open a DM (`user.create_dm()`) and send the summary. Handle `discord.Forbidden` gracefully (user has DMs disabled — remove or flag them).
- [ ] **Status command:** `/notify status` shows the user whether they're currently subscribed.

**Design notes:**
- Store subscriber list as user IDs only (not channel IDs) — reconstruct DM channel at send time via `user.create_dm()`. This avoids the restart/cache issue that affected `/watch` in DMs.
- Notification message should be a brief prose summary ("📅 Schedule updated: *Frozen Sick* was added for \<t:...:F\>"), not a full embed re-post.
- Consider rate-limiting: if multiple sessions change in one heartbeat, batch into a single DM rather than multiple.

---

### Game Countdown Announcements
Automatically post reminders to a designated server channel as a session's start time approaches.

- [ ] **Announcement channel config:** Admin command (e.g. `/setannouncechannel`) to designate which channel receives countdown messages. Store in guild config (ties into DB migration task).
- [ ] **Countdown schedule:** For each upcoming session, fire messages at the following thresholds before `startsAt`:
    - Day-of (first heartbeat after midnight local/server time)
    - 1 hour before
    - 30 minutes before
    - 10 minutes before
    - At start time ("Game starting now!")
- [ ] **Sent-announcements tracking:** Persist a record of which (session_uuid, threshold) pairs have already been announced, so restarts don't re-fire old announcements. Store in `announced_sessions.json` or DB.
- [ ] **Multi-session handling:** If two sessions start the same day, send separate announcements for each.
- [ ] **Cancellation handling:** If a session disappears from Warhorn between heartbeats, suppress any remaining announcements for it.

**Design notes:**
- The existing 10-minute loop is sufficient resolution for the 30/10-minute thresholds. Check: `now <= startsAt <= now + 10min` with the already-sent guard.
- Day-of announcement can use a coarser check (date match) rather than a time window.
- Threshold logic should be driven by a list of `(timedelta, label)` pairs so it's easy to add or remove thresholds later.

---



### Discord events from Warhorn
Mirror upcoming Warhorn sessions as Discord scheduled events so the schedule shows at the top of the server, with
Discord's own "Interested" reminders. Code: `cogs/discord_events.py`, `utils/discord_events.py`.

**Decisions (2026-12-14):**
- One way, Warhorn → Discord. Warhorn holds seats and signups, and pandodnd-tools creates sessions. Edits made to
  these events in Discord are overwritten on the next sync, and a deleted one is recreated while its session is
  still upcoming.
- External events (not voice-channel events). The location field is the Warhorn session URL, so the signup link
  is on the event card. No seat counts in the description, so events only change when the name, time or GM changes.
- Off unless `EVENTS_GUILD_ID` is set in `.env`, so deploying the code doesn't create events by itself.
- Sync every 5 minutes. Warhorn is fetched from 12 hours back so a session that has started isn't mistaken for a
  cancelled one. If the fetch fails, nothing is changed. Only sessions that haven't started get created or edited.
- The bot starts each event at its start time (that's what sends Discord's reminder to Interested users), ends it
  at the session end (start + 4 hours if Warhorn has no end), and deletes events whose session left Warhorn.
- Clicking Interested gets a one-time DM: Interested is only a reminder; sign up on Warhorn (link). Everyone gets
  it, including people already signed up, because Discord users aren't linked to Warhorn users yet. Sent from the
  `on_scheduled_event_user_add` listener, plus a catch-up pass each sync for clicks made while the bot was offline.
  `discord_event_interest_dms` records who was sent it (claimed before sending, so both paths can't double-send);
  people whose DMs are closed are recorded as undelivered and not retried.
- Schema (owned here): `discord_events` (Warhorn session id → Discord event id, stored times) and
  `discord_event_interest_dms`.

**Tasks:**
- [x] Sync loop, lifecycle (start/end/delete), Interested DMs. Tested with pytest against a fake guild and an
      in-memory DB (`tests/test_discord_events_cog.py`); not yet run against Discord or the live database.
- [ ] Dan: give the bot role **Manage Events**, set `EVENTS_GUILD_ID`, deploy, and check the first sync's events.
- [ ] Open: post somewhere for people whose DMs are closed, if that turns out to matter.

---

### Character Import Feature
- [ ] **Character Import Requests:**
    - [ ] Add an "Import Needed" option to `/character add`.
    - [ ] (Optional) Monitor channel messages for D&D Beyond links to trigger "Import Needed" status.
- [ ] **DM Permission Integration:** Automatically grant "DM permissions" for a session to the Discord user matching the Warhorn GM's name (`gmSignups`).
- [ ] **Import Tracking:** Allow GMs to mark requested characters as "Imported."

### Warhorn & API Improvements
- [ ] **Scenario Image Re-evaluation:**
    - [ ] Investigate alternative GraphQL fields or separate queries for scenario images.
    - [ ] Reintegrate images into Discord embeds.
- [ ] **Waitlist Logic Refinement:** Ensure waitlist data is fully integrated into the schedule display (currently partially implemented).
- [ ] (LOW PRIORITY) **Multi-Slug Support:** Allow `$watch` (or `/watch`) to take a slug or URL to support multiple Warhorn events.

## Adventure Wishlist & Encore

### Wishlist Feature
Allow players to request adventures they'd like to play in a future session.

- [ ] **Catalog Lookup:** Locate and integrate the `al_adventure_catalog` sibling project (`../al_adventure_catalog` or similar — confirm exact path/structure).
- [ ] **Adventure Linking:** Link each wishlist entry to the corresponding `.json` in the catalog.
- [ ] **2-Hour Filter:** For now, only surface/permit 2-hour adventures.
- [ ] **Ownership Flag:** Add a config option to indicate whether the user owns a given adventure.

**Design questions:**
- Exact path and structure of `al_adventure_catalog` — needs exploration before implementation.
- How to reliably determine ownership (manual flag in catalog JSON? separate config file?).
- UI: slash command with autocomplete from catalog, or interactive prompt?

---

### Wishlist web app (proof of concept)
Local admin page for the wishlist, because managing it through slash commands is slow: browse is a numbered embed,
adding means typing names, and trimming or fixing other players' entries takes one command per change.

**Decisions (2026-11-28):**
- Lives in this repo under `web/` (Starlette + server-rendered Jinja templates) so it reuses `utils/db.py` and the
  catalog matching. Replaces the earlier plan of a separate Cloudflare Workers repo; hosting will need a Python host.
- Uses the live bot database, read and write.
- Admin view first, no login. Binds to 127.0.0.1; rejects non-localhost Host headers and cross-site POSTs.
- Player picker comes from Discord's REST member list using the bot token (bot already has the members intent);
  falls back to players already on the wishlist if that fails.

**Done:**
- [x] By-adventure and by-player views, text filter, "ran recently" and "needs cleanup" filters.
- [x] Add one adventure for several players at once, with catalog/wishlist/recent-session suggestions.
- [x] Remove selected players or everyone from an adventure; remove single entries from the player view.
- [x] Rename/merge an adventure (`db.rename_adventure_wishlist`); one-click "use catalog name" and "merge into"
      for names that resolve to the same adventure.
- [x] Players stay checked after Add, for adding the same group to each adventure in a series.
- [x] Page split into three tabs (2026-11-29): Plan (Run next, the default), Clean up (Played it, names to fix),
      Wishlist (add form, by adventure / by player, ranks). Tabs across the top, not a left rail, because the
      Wishlist tab uses the left column for the add form. Every form posts the tab, view and activity window back.
- [x] Catalog suggestions (page and Discord autocomplete) include ranges that cover 2 hours (`1-5`, `2-4`), and a code's
      number parts match on their own (`07-02` finds `DDAL07-02`). The page has an "Only suggest catalog adventures
      that fit 2 hours" checkbox, on by default; unchecked shows any length. Decided 2026-11-29: the 2-hour limit
      isn't absolute because Saturday sessions may offer 4 hours. Discord autocomplete stays at 2 hours for now.

**Next:**
- [ ] Use it for a few weeks, note what's still clunky.
- [x] Pick a host: Render (2026-12-26). See "Hosted player page (Render)" below.
- [ ] Player view: players sign in with Discord and edit their own list. Tracked in "Hosted player page (Render)".
- [x] "Played it" section: wishlist entries whose player /gotime logged in a session of that adventure. Pre-checked
      only when the session came after the request; nothing is removed until "Remove checked". Only covers sessions
      where /gotime ran and players who were in voice then.

### Hosted player page (Render)
Players sign in with Discord and add, remove and rank their own wishlist entries on a web page.

**Decisions (2026-12-26):**
- Host on Render, not Sparked Host: HTTPS is included. The bot and MySQL database stay on Sparked Host. Start on the
  free plan (sleeps after 15 idle minutes, about a minute to wake); the smallest always-on instance is $7/month.
- Hosting check first (`web/hosting_check.py`, `render.yaml`): a public page with no login that says only whether
  Render can reach the database and whether the connection is encrypted.
- The admin page (`web.app`) stays local (changed the same day, see "Hosted admin page" below). The player page is a separate app, and takes the Discord id from the
  signed-in session, never from the form or URL.
- Custom domain is a subdomain with a CNAME record to Render; existing GitHub Pages records don't change.

**Tasks:**
- [x] Build the hosting check page and Render Blueprint.
- [x] Deployed the hosting check 2026-12-26: Render reaches the database, no IP allowlist in the way.
- [x] Decide on the unencrypted database connection. Found 2026-12-26: the Sparked MariaDB
      server has TLS disabled (`have_ssl = DISABLED`), so no client setting can turn it on. Queries and results cross
      the internet in plain text, including from the local admin page today. The password itself is sent as a
      challenge response (`mysql_native_password`), not in plain text. Decided 2026-12-26: accept it for now, since the
      local admin page already connects this way. Never store sessions or OAuth tokens in this database.
- [ ] Later: if we move to a paid Render plan, consider moving the database there. Render's managed database is
      Postgres, so that means either porting the MySQL queries in `utils/db.py` or running MySQL as a private service
      with a disk. A private service isn't reachable from Sparked Host, so the bot would have to move to Render too.
- [x] Discord sign-in (`web/discord_login.py`): scopes `identify guilds.members.read`. The second checks server
      membership with the player's own token, so the bot token isn't on Render. Checked at sign-in only; sessions last
      7 days, so someone who leaves the server keeps access until then.
- [x] Player page (`web/player.py`): view, add, remove and rank own entries. Shared code with the admin page is in
      `web/common.py`. Tested with stand-ins for Discord and in a browser with fake data; reads checked live.
- [x] Point `render.yaml` at the player page and remove the hosting check.
- [x] Deployed 2026-12-26 at https://p4nd0-wishlist.onrender.com. Real Discord sign-in works locally and on Render.
      A `401` from `oauth2/token` in Render's log means `DISCORD_CLIENT_SECRET` there doesn't match Discord's.
- [x] Adds and removes on the hosted page show up in Discord (Dan checked 2026-12-26).
- [x] `/wishlist` replies about your own list link to the page. Needs a bot deploy to appear in Discord.
- [x] Hosted admin page at `/admin/` on the same site. Only Dan's Discord account, fixed in code; no list or setting.
      Asks for a new sign-in after 12 hours. The bot token stays off Render, so the player picker offers people on the
      wishlist or in a logged session, not every server member. The local page still works and has the full list.
- [x] Deployed the hosted admin page 2026-12-26. Signed-out requests to every admin route are refused on Render; Dan
      checked it with a real sign-in. Needed a manual deploy in Render: a push alone didn't start one.
- [ ] Add the custom domain in Render, the CNAME record in DNS, the new redirect URL in Discord, and
      `PLAYER_WEB_URL` in Render's Environment. Then change `WISHLIST_WEB_URL` in `utils/wishlist_format.py`.

**Open:**
- Is ranking the Top 3 enough, or should players order the whole list? The second needs a schema change and a decision
  on how it affects "Run next".
- Domain: `wishlist.hoshisabi.com` or `wishlist.pandodnd.com` (both sites are on GitHub Pages now).

### Wishlist Top 3 and "Run next" planning
Two players hold 49 of the 69 wishlist entries (2026-11-29), so raw request counts let a long list act as an advance
sign-up for everything. Some requests are also months old.

**Decisions (2026-11-29):**
- Each player has a ranked Top 3 (#1, #2, #3); every other entry is "also interested". Ranks stay 1..n with no gaps:
  setting a pick to a rank pushes the ones below it down, and a 4th falls back to "also interested".
- Existing entries: when the columns are first added, each player's three oldest requests become #1-#3, with
  `top_since` = `created_at` (changed 2026-11-29 from starting unranked). New requests take the next open slot,
  so picks fill in request order; once a player has three, new requests are "also interested".
- The web page runs the migration on startup (`db.migrate_wishlist_top_rank`), as well as the bot's `init_schema`.
- Schema (owned here): `adventure_wishlist.top_rank` (NULL or 1-3, unique per player) and `top_since` (when the entry
  entered the Top 3; moving between #1-#3 keeps it). "Longest waiting" uses `top_since`, not `created_at`.
- "Run next" lives on the local maintenance page, not in Discord. The Discord views stay as the player-facing list.
- Only active players count: at least one `/gotime`-logged session in the last N weeks (6 by default, adjustable on
  the page). This stands in for age-out for now; inactive players' picks drop out without being deleted.
- Ordering, simple rules first ("more players wins"): active players with it in their Top 3, then number of #1s,
  then #2s, then #3s, then active "also interested" players, then the longest `top_since` wait. Expect a more
  involved score later; keep the ordering in one function.
- Stays in P4ND0-bot: the page needs the bot DB, catalog matching and Discord member list here. Revisit if the page
  should create Warhorn sessions or sign players up (that code is in pandodnd-tools).

**Tasks:**
- [x] Schema columns, rank-setting in `utils/db.py`; keep ranks compact after removals and renames/merges.
      Migrated the live DB 2026-11-29 (17 entries ranked). Rank reorder checked live with a round trip; the
      rename-merge and remove-then-renumber SQL have not run live yet.
- [x] Maintenance page: "Run next" section with the activity window, rank badges on requesters, set ranks in the
      by-player view. Loads against the live DB (12 adventures in Run next on 2026-11-29).
      The activity window resets to 6 weeks after any add/remove/rank action.
- [x] Discord: `/wishlist top adventure [rank]` (rank #1-#3, default #1, or "Take out of my Top 3"; autocomplete
      lists the player's own requests with current ranks; admins can pass `player`). `/wishlist list` shows Top 3 then
      also interested; `/wishlist add` says which slot a new request took. Needs a bot deploy to appear in Discord.
- [x] `/wishlist top` with an adventure not on the player's list adds it (same name matching as `/wishlist add`), then
      puts it in the chosen slot, instead of telling them to use `/wishlist add` first. Autocomplete also offers
      catalog adventures after the player's own requests. "Take out of my Top 3" on an unlisted adventure adds nothing.
- [ ] Open: age-out for active players' stale picks (e.g. a `confirmed_at` prompt), if the activity filter isn't enough.

---

### Encore Feature
Allow players to request an adventure they missed (or know they'll miss) to be queued for the next time it runs.

Distinct from wishlist: *wishlist* = "I want to play this someday"; *encore* = "I want to play this specific adventure the next time it's scheduled."

- [ ] **Slash command interaction:** Ask the user whether they mean (a) "I'm going to miss an upcoming session" or (b) "I already missed a session" — resolve the timing ambiguity via prompt.
- [ ] **Session history:** Store the last 2 past adventures (in addition to future ones) so players can reference a recent missed session (~2-week lookback window).
- [ ] **Encore queue:** Surface encore requesters when the adventure is next scheduled.
- [ ] **Audit session pruning:** Identify anywhere old sessions are currently dropped and adjust for the 2-session history requirement.

**Design questions:**
- Shared data model with wishlist (flag on same record) or a separate list?
- Should encore requests get higher scheduling priority than wishlist entries?
- Does the system need to distinguish preemptive vs. retrospective, or is "next occurrence" sufficient?

---

## Future / Refactoring Tasks

- [x] **Refactor `bot.py` into Modules (Cogs):**
    - [x] Split into `cogs/warhorn.py`, `cogs/characters.py`, `cogs/logging.py`, `utils/db_manager.py`, etc.
- [x] **Better DM (Private Message) Handling:** Fixed `AttributeError` on `channel.name` for DMChannel in `/watch`. Confirmed working.
- [ ] **Centralize Configuration:** Move all hardcoded strings and IDs to a dedicated `config.py` or the Database.
- [ ] **Automated Testing:** Expand `pytest` coverage for core logic and API interactions (Started: `tests/test_persistence.py`).
- [ ] **UI/UX Polishing:**
    - [x] Improve startup logging (show channel names/timestamps instead of just IDs).
    - [ ] Provide more user-friendly error messages for API failures.

## Action Required (Dan)
- [x] **Recreate Python Environment with UV:** Delete `.venv` and run `uv sync` to fix broken executable paths.
- [ ] **Verify DM Watch Updates:** Run `/watch` in a DM with the bot, send a message in that DM to push the schedule off the bottom, wait up to 10 minutes, and confirm the bot reposts the schedule. Report back pass/fail.