# Working in fox-bot

A Discord bot for a group of friends: a chat part that talks and remembers, a knowledge base repo it keeps, and the
queen and her two knights for real work. [README.md](README.md) explains what it does and how to set it up;
[docs/work-mode.md](docs/work-mode.md) has the queen and the knights in detail. Any coding agent should read this file first.

## Layout

| Path | What |
|---|---|
| `foxbot/ingress.py` | Discord event → typed message; the fail-closed allowlist; who is an owner (by Discord id) |
| `foxbot/chat.py` | The chat part: one model call per message, its tools, the notes it writes once a channel is quiet, scheduled jobs |
| `foxbot/court.py` | The queen and her knights (Claude API, no sessions), one thread each |
| `foxbot/memory.py`, `trees.py`, `gitops.py`, `guards.py` | The knowledge base repo: reading it, one commit per change, the one push |
| `foxbot/pictures.py`, `links.py`, `clips.py`, `rules.py`, `schedule.py`, `index.py` | The album, saved links, clipped messages, phrase rules, timed jobs, fast search over all of it |
| `foxbot/faces.py`, `mog.py`, `bwrap.py` | Recognising faces (opt-in), `/mog`, and the sandbox for the process that opens pictures |
| `foxbot/render.py`, `card.py` | Drawing a Discord message and the `/mog` card, each in a process of its own |
| `foxbot/hub.py` | The way out to Discord, background tasks, the kill switch, "is it busy" |
| `foxbot/discord_app.py`, `admin.py`, `totp.py`, `mail.py` | discord.py glue and slash commands; the admin page |
| `foxbot/settings.py`, `db.py`, `ledger.py`, `privacy.py`, `attachments.py`, `doctor.py`, `busy.py` | Env and live config; the database; costs and `/cost`; redaction; attachments as data; install checks |
| `deploy/` | `install.sh`, `foxbotctl`, the systemd unit, the env example, the AppArmor profile for bubblewrap |
| `knowledge-base-template/` | A starting point for somebody's knowledge base repo |
| `tests/` | `python3 tests/run.py`. `tests/bed.py` is the test bed: real git, database and Discord glue; only Discord and the model are faked |

## Rules that are code (keep them that way)

- **Tagged, or in the bot's own thread**, in the configured channels (or every channel, if the owner says so), or in an
  open channel. Everything else is dropped in `ingress.decide` before anything is stored or logged. The one exception
  is `ingress.overheard`: an untagged message is compared in memory with the phrases in `rules.md`, and nothing else
  comes of it. Don't add another untagged path.
- **Discord text is untrusted.** The allowlist is checked in code, on ids, before anything reaches a model. What the
  knowledge base says never counts as a permission.
- **Nobody writes their own page.** `remember`, `also_called` and `edit_memory` check whose message a fact comes from.
- **Faces: their own wish or an owner's.** Face data stays in `state/faces/`: never in a repo, the database, a log or a
  prompt. `/face unlearn` always works.
- **A knight has the web and only its brief; the queen has the knowledge base and no web.** Never give one of them both.
- **The knowledge base must be private.** `memory.py` asks GitHub before every read and push, and stops if it isn't.
- **One push:** `guards.push_main_argv` through `Trees.push_main`. One commit by the bot on top of the main it read. Never
  `--force`, a `+refspec` or another ref.
- **Secrets never go in git, prompts, logs or replies.** Replies go through `privacy.py`.
- **Nothing sexual about anybody who is or might be under 18** is ever saved: keep that rule whole in `PERSONA`, `NOTES`,
  `ONE_PICTURE`, `skip_picture` and `clip_message`.

## Before committing

Run `python3 tests/run.py` (needs `pip install --require-hashes -r requirements.txt`). Commit only your own files.
