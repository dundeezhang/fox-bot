# Our server's knowledge base

What the bot knows about this server and its people. It reads this repo and writes to it as people talk to it: one commit
per change, straight to `main`. You can read and edit every file here on GitHub like any other; the bot picks up your edits
within two minutes. Git keeps every old version.

**Keep this repo private.** The bot checks before every read and every write, and stops remembering anything while it is public.

| Path | What |
|---|---|
| `group.md` | The group: who is who, shared history, running jokes, plans |
| `people/<name>.md` | One page per person. The bot finds a page by the `Discord id:` line, so names can change |
| `rules.md` | "Whenever somebody says X, send Y" |
| `links/`, `clips/`, `images/`, `people/faces/` | Made by the bot: saved links, clipped messages, the photo album, profile pictures |
