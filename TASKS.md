# P4ND0 Bot - Tasks & Roadmap

Open work first, then features with recorded decisions, then what's finished. Checked against the code and the live
database 2026-12-26.

## Waiting on Dan
- [ ] Click Interested on a Warhorn event in Discord and confirm the DM with the signup link arrives.
- [ ] **Verify DM watch updates:** Run `/watch` in a DM with the bot, send a message in that DM to push the schedule off
      the bottom, wait up to 10 minutes, and confirm the bot reposts the schedule. Report back pass/fail.
- [ ] Choose the wishlist domain. See "Hosted player page (Render)".

## Open work

### Announcements (`cogs/announcements.py`)
- [ ] **Two sessions on one day:** only the first session of the day that Warhorn returns gets the noon post and
      reminders. Each session should get its own.
- [ ] Optional: a 30-minute reminder (noon, 1 hour, 10 minutes and start time exist).
- [ ] Optional: use the Warhorn scenario image in the "starting now" post. Depends on "Scenario images" below.

### Schedule (`cogs/warhorn.py`)
- [ ] **`/schedule` "Full Details" option:** it returns the same embed as the summary, because
      `get_warhorn_embed_and_data` doesn't use its `full` argument. Both views already show the waitlist when a session
      is full. Decide what full should add, or remove the option.
- [ ] **`/notify` says what changed:** the DM lists the next 6 sessions, not the difference (added, cancelled, seat
      opened). Aim for a short summary, one DM per check even if several sessions changed. No subscribers 2026-12-26.
- [ ] Optional: `/notify status`. `/notify` is a toggle, so today the only way to see your state is to change it.
- [ ] **Scenario images:** look for GraphQL fields or a separate query, then add images to the embeds.
- [ ] Open: is pinning the schedule message still wanted? `/watch` keeps it at the bottom by reposting; nothing pins it.
- [ ] (LOW PRIORITY) **Multi-slug support:** let `/watch` take a slug or URL for other Warhorn events.

### Configuration
- [ ] **Move hardcoded IDs and slugs to one place** (`config.py` or a per-server table): `#dan-text` and
      `#dan-session-logs` channel ids, and the `pandodnd` slug, are repeated across cogs. A per-server table would also
      cover choosing the announcement channel with a command.

### Characters
- [ ] **Import requests:** an "Import Needed" option on `/character add`, and a way for GMs to mark a character imported.
      (Posting a D&D Beyond link already saves the character and selects it; it doesn't flag it for import.)
- [ ] **DM permissions:** give the Discord user matching the Warhorn GM (`gmSignups`) DM permissions for the session.
      Needs a Discord-to-Warhorn user link, which doesn't exist yet.

### Encore
Let players ask for an adventure they missed (or know they'll miss) the next time it runs. *Wishlist* = "I want to play
this someday"; *encore* = "I want to play this the next time it's scheduled."

- [ ] **Slash command:** ask whether they mean (a) "I'm going to miss an upcoming session" or (b) "I already missed one".
- [ ] **Encore queue:** surface the requesters when the adventure is next scheduled.
- [x] Past sessions to choose from: `warhorn_sessions` keeps every session the bot has seen, and nothing prunes it.

**Design questions:**
- Shared data model with wishlist (flag on same record) or a separate list?
- Should encore requests get higher scheduling priority than wishlist entries?
- Does the system need to distinguish preemptive vs. retrospective, or is "next occurrence" sufficient?

### Wishlist
- [ ] **Ownership flag:** record which adventures Dan owns. Only "prepped" is recorded now (`prepped_adventures.json`).
      Open: a flag in the catalog, or a separate file?
- Web page items are under "Wishlist web app", "Hosted player page (Render)" and "Wishlist Top 3" below.

### General
- [ ] Friendlier messages for API failures: some replies include the raw error text (for example `/schedule`).

## Features with recorded decisions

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
      in-memory DB (`tests/test_discord_events_cog.py`).
- [x] Turned on 2026-12-26: the bot role has Create Events and Manage Events, and `EVENTS_GUILD_ID` is set in Sparked's
      variables section. The first sync created the one upcoming session; name, start and link match Warhorn.
- [ ] Not yet seen live: the Interested DM, and the event starting and ending by itself (first due 2026-12-30, 7 PM ET).
- [ ] Open: post somewhere for people whose DMs are closed, if that turns out to matter.

### Session rewards table
Rewards were only recorded as Discord posts, so "did this player ever get rewards for that adventure?" had nothing to
query. Tables and an example query are in `AGENTS.md` under "Session rewards". Code: `utils/rewards.py`, `utils/db.py`,
`cogs/sessions.py`, `scripts/backfill_rewards.py`.

**Decisions (2027-01-01):**
- A second `/rewards` for the same session or adventure on the same night fully replaces the first. The old row is kept
  and marked with `superseded_by`; both Discord posts stay. A different adventure that night is saved separately, and
  the private reply has a Replace button for when it was a correction.
- The DM has a column of their own (`dm_user_id`) and isn't a recipient. `/rewards` still tags them.
- Recipients start as the players `/gotime` logged. The private reply has a player picker to change the saved list, because
  someone in voice may only be listening. It works for 14 minutes and doesn't change the post.
- If the save fails, the post still goes out and the private reply says it wasn't saved.
- With no `/gotime` session, the row is saved by date and adventure with unknown recipients.
- `/rewards` no longer picks a past session just because `/gotime` touched its row while clearing character picks.
- Backfill: the `#dan-session-logs` post is the source for what was awarded, because it goes back to 2025-01-01 and
  scrollcase only to 2026-05-13. The scrollcase page is the source for who played. With no page, the players tagged
  on the post are used; with neither, recipients are unknown.
- The name-to-id mapping and per-post corrections are in `backfill_data/`, which is gitignored because this repo is public.

**Found while comparing sources:**
- `/gotime` on 2026-06-10 logged that night's players against the 2026-06-17 session, so that `sessions` row lists both
  nights' players. The backfill uses the page's roster. The `session_players` rows are unchanged.
- The pages for 2026-07-08, 07-15 and 07-22 say 5 days of downtime; the posts say 10. The backfill keeps 10.
- `sessions.session_starts_at` holds Pacific local time (16:00 for a 7 PM Eastern start), while
  `warhorn_sessions.session_starts_at` holds UTC. The dates agree, so rewards aren't affected.

**Tasks:**
- [x] Tables, `/rewards` saving, recipient picker. Tested with fakes, and the SQL against a local MariaDB 11.1.6.
- [x] Backfill script with a dry run. Rehearsed on a local MariaDB: 111 records, 34 with recipients, no duplicates when
      run again.
- [x] Ran the backfill on the live database 2027-01-01: 111 records, 313 items, 199 recipients.
- [ ] Deploy the bot, then check the picker and a second `/rewards` in Discord.
- [x] One player was tagged on the 2026-12-02 post but isn't on the page. Left out: the page decides (Dan, 2027-01-01).
- [ ] Open: fix the two `sessions` findings above?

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
- [x] Player view: players sign in with Discord and edit their own list. See "Hosted player page (Render)".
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
- The admin page (`web.app`) stays local (changed the same day, see "Hosted admin page" below). The player page is a
  separate app, and takes the Discord id from the signed-in session, never from the form or URL.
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
- [x] `/wishlist` replies about your own list link to the page. Bot deployed 2026-12-26. The `/help` link came
      after that deploy, so it needs the next one.
- [x] Hosted admin page at `/admin/` on the same site. Only Dan's Discord account, fixed in code; no list or setting.
      Asks for a new sign-in after 12 hours. The bot token stays off Render, so the player picker offers people on the
      wishlist or in a logged session, not every server member. The local page still works and has the full list.
- [x] Deployed the hosted admin page 2026-12-26. Signed-out requests to every admin route are refused on Render; Dan
      checked it with a real sign-in. Needed a manual deploy in Render: a push alone didn't start one.
- [x] Rate limits (2026-12-29): Discord answered `429` to `oauth2/token` from Render while the same client id and secret
      worked from another address. Render's outbound addresses are shared, so that is the likely source. The page now
      says how long to wait, and the log has `Retry-After`, the scope and the start of the response.
- [x] Sign-in links from the bot (`utils/wishlist_link.py`), so signing in doesn't need Discord to answer Render:
      - `/wishlist` replies about your own list carry a link signed with `WISHLIST_LINK_SECRET`, good for 10 minutes.
      - It works once. `used_signin_links` holds only ids of used links, which can't sign anyone in, so the unencrypted
        database connection is acceptable for it.
      - Opening the link shows "Sign in as ...?" first, so a link preview can't use it up.
      - The link names the server it was made in; the page accepts only `WEB_GUILD_ID`.
      - It signs in the same player as the Discord button, so Dan's link also opens `/admin/`.
- [x] Links turned on 2026-12-29; Dan signed in with a real one from Discord. The page and the bot read
      `WISHLIST_LINK_SECRET` only at startup, and it must be one value, generated once and pasted in both places.
      `Sign-in link refused: bad signature` in Render's log means the two differ.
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
- "Run next" lives on the admin page (Plan tab), not in Discord. The Discord views stay as the player-facing list.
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

## Finished
- [x] **JSON files moved to MySQL:** characters, feeds, RSS history, watched schedules and last sessions. `utils/db.py`
      imports any leftover JSON file at startup and renames it `.migrated`.
- [x] **Schedule stays at the bottom:** `/watch` reposts it when newer messages push it up (every 10 minutes).
- [x] **Session announcements** in `#dan-text`: noon on the day, 1 hour, 10 minutes, and starting now, with the play
      location. `announcement_log` stops repeats after a restart. Warhorn is read again each time, so a session removed
      from it gets no more reminders. Posting play links publicly is intended: Warhorn marks the location non-public,
      and the links get rotated.
- [x] **Rewards:** `/rewards` posts to `#dan-session-logs`, mentions the players `/gotime` logged, and links it in
      `#dan-text`. Replaces the planned `/logsession`. Magic item descriptions stay manual (Avrae `!item`).
- [x] **`/notify`:** toggles DMs when the Warhorn schedule changes. Stores user ids and reopens the DM each time.
- [x] **Waitlist names** in the schedule and the daily announcement.
- [x] **Adventure catalog:** loaded daily from hoshisabi.com; wishlist names are matched to it when shown or added, so
      entries store the name, not a catalog id. Suggestions favor adventures that fit 2 hours; other names are allowed.
- [x] **`bot.py` split into cogs.**
- [x] **`/watch` in DMs:** fixed the `AttributeError` on `channel.name`.
- [x] **Startup logging** shows channel names and timestamps.
- [x] **Automated tests:** `pytest` covers the wishlist, web pages, events, announcements, rewards, `/gotime`, RSS and
      saved data. Add tests with each change.
- [x] **Python environment** recreated with `uv`.
