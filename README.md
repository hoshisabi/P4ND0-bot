# P4ND0-bot

A bot for the PandoDnD server

More information here: http://hoshisabi.com

If you need to access the sparkedhost site, the url is (billing and
info): https://billing.sparkedhost.com/clientarea.php

To directly access the panel, the url is: https://control.sparkedhost.us/server/21d23a9f

## Wishlist admin page

A local web page for managing the adventure wishlist (add for several players at once, rename/merge, Top 3,
"played it" cleanup). Dan can use it at https://p4nd0-wishlist.onrender.com/admin/ after signing in with Discord. To
run it on your own machine instead, with no login:

1. Make sure `.env` in the repo root has the bot's database and Discord settings (`DATABASE_HOST`, `DATABASE_USER`,
   `DATABASE_PASS`, `DATABASE_NAME`, `DISCORD_TOKEN`).
2. From the repo root, run:

   ```powershell
   uv run --group web python -m web
   ```

3. Open http://127.0.0.1:8765 in a browser. Press `Ctrl+C` in the terminal to stop it.

Options: `--port 9000` to use another port, `--reload` to restart on code changes.

Things to know:

- It reads and writes the **live** bot database. Changes show up in the bot immediately.
- It listens on 127.0.0.1 only and has no login, so only this machine can reach it.
- Optional `.env` key: `WEB_GUILD_ID` (needed only if the bot is in more than one server).

## Player wishlist page

Players sign in with Discord, or with the link in the bot's `/wishlist` replies, and add, remove and rank their own
wishlist. Hosted on Render from `render.yaml`.

To run it on your own machine, set `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET` and `WEB_GUILD_ID` in `.env`, stop the
admin page if it's running (they share a port), then run `uv run --group web python -m web.player` and open
http://127.0.0.1:8765. It edits the **live** database.

## Troubleshooting

### Missing Slash Commands

If you recently authorized or updated the bot and the `/` commands are not appearing in your client:

1. Discord heavily caches application commands locally to save bandwidth. Press `Ctrl+R` while Discord is focused to
   hard refresh the client.
2. If refreshing does not work, ensure the bot was invited to the server with the `applications.commands` scope checked
   in addition to the standard `bot` scope in the Developer Portal's OAuth2 URL generator.
