# AGENTS.md — P4ND0-bot

Discord bot for the PandoDnD community: Warhorn schedule posts, adventure wishlist, characters. See `GEMINI.md` for
tooling conventions (`uv`, PowerShell, secrets in `.env`) and `TASKS.md` for the task list.

## Related repos
| Repo | Role |
|---|---|
| `hoshisabi/P4ND0-bot` (this repo) | The Discord bot |
| `hoshisabi/pandodnd-tools` (private; `~/dev/pandodnd-tools`) | Organizer CLI that creates weekly Warhorn sessions; also holds Warhorn API notes (`API_NOTES.md`) and the cross-repo plan (`TASKS.md`) |
| `web/` (this repo) | Wishlist pages: player page and admin page (hosted), and a local admin page. See "Wishlist web app" in `TASKS.md` |

## Data ownership
- This repo owns the database schema in `utils/db.py`, including `adventure_wishlist` (discord_user_id, adventure,
  display_name, added_by, created_at). Other repos read it; changes to it are made here first.
- The wishlist stores Discord ids only. Linking a Discord user to a Warhorn user is deferred until the web app is hosted.

## Local admin page (`web/app.py`)
- Run: `uv run --group web python -m web` → http://127.0.0.1:8765. Binds to 127.0.0.1 only and has no login.
- It reads and writes the live bot database from `.env`; changes show up in the bot immediately.
- Its packages are in the `web` uv dependency group, so `uv export` (used by `deploy.bat` for the bot host's
  `requirements.txt`) leaves them out.
- Optional `.env` key: `WEB_GUILD_ID` (needed only if the bot is in more than one guild).

## Player page (`web/player.py`, hosted on Render)
- Players sign in with Discord and edit their own wishlist. Run locally: `uv run --group web python -m web.player` →
  http://127.0.0.1:8765 (same port as the admin page, because Discord only accepts registered redirect URLs).
- The Discord id comes from the signed session, never from a form or URL. Keep it that way for new routes.
- `/wishlist` replies about your own list carry a sign-in link (`utils/wishlist_link.py`), so signing in works when Discord
  rate limits Render. Put `web_link_note` only in ephemeral replies. The page asks before it uses a link up.
- `/admin/` is the admin page, for `ADMIN_DISCORD_ID` in `web/app.py` only. New admin routes go in `ADMIN_ROUTES`, which
  `web/player.py` wraps in `admin_only`; every POST form there needs `nav_fields()` for the form token.
- `render.yaml` must never start `web.app`: that is the local admin page, and it has no login.
- Settings: `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `WEB_GUILD_ID`; `WISHLIST_LINK_SECRET` (same value for the bot and
  the page, 32+ characters; without it the links are off); hosted also `SESSION_SECRET`, and
  `PLAYER_WEB_URL` for a custom domain.

## Discord events
- `cogs/discord_events.py` mirrors upcoming Warhorn sessions as Discord scheduled events (one way) and DMs people who
  click Interested. Off unless `.env` has `EVENTS_GUILD_ID`; the bot needs Manage Events in that guild.
  Decisions are in `TASKS.md` under "Discord events from Warhorn".

## Notes
- Never commit `.env`, tokens or database credentials.
