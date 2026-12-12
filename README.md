# fox-bot

A Discord bot for a group of friends. Tag it and it talks back like one of you: quick, funny, and it remembers. Ask it for
real work (plan a trip, compare laptops, split a bill, make a spreadsheet) and it hands that to **the queen**, who works
it out in a thread of its own with her two **knights**.

Everything it knows about your server lives in a **knowledge base repo**: a private GitHub repo of plain Markdown that
you own, can read, and can edit by hand. The bot's code (this repo) has nothing about anybody in it.

- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [Setting it up](#setting-it-up)
- [Creating your server knowledge base repo](#creating-your-server-knowledge-base-repo)
- [Commands](#commands)
- [What keeps it safe](#what-keeps-it-safe)
- [Costs](#costs)
- [Working on the code](#working-on-the-code)

## What it does

- **Chats.** Tag it in a channel and it answers as a reply, in a voice you can change. It knows who is talking, what was
  said lately, and what the knowledge base says about the people in the conversation.
- **Remembers.** It saves what friends say about each other on their pages, once things go quiet, and keeps each
  thing once and only what still holds. People can ask what it knows about them and have it taken off.
- **Works, with the queen and her knights.** Anything long or hard gets a thread. The queen (Claude Opus) answers what
  she can herself and sends the rest to two knights, who search the web, read pages and crunch numbers at the same
  time. She checks what comes back and answers in plain words, with files (spreadsheets, charts, documents) when they
  help. Anyone in the thread can keep talking to her.
- **Keeps things.** A photo album (every picture sent to it), saved links, clipped messages (drawn the way Discord
  showed them), and rules like "whenever somebody says *gg*, send this".
- **Does things later.** "Post a fox fact every Friday at 5", "remind me tomorrow".
- **Optional extras.** Recognising faces in the album (only people who opt in, or whom the owner adds), and `/mog`, a
  silly face-ratio contest with votes. Both run on your own machine with small free models.

## How it works

```
Discord message
   │
   ▼
ingress ── not tagged, not allowed, wrong channel? dropped before anything is stored
   │
   ▼
the chat part (Claude Sonnet, one call per message)
   │  reads: the knowledge base, the last messages
   │  writes: facts, pictures, links, clips, rules, schedules → the knowledge base repo (one commit each)
   │
   ├── answers in the channel
   │
   └── hand_over("work") → a thread on that message
                              │
                              ▼
                          the queen (Claude Opus, high effort)
                              │  knows the knowledge base, has no web
                              ├── knight 1 ─┐  have the web and a code sandbox,
                              └── knight 2 ─┘  know only their brief
```

The queen and the knights are plain Claude API calls with their conversation kept in the bot's database: no shell, no
repo, no keys. An idle thread costs nothing, and after a restart every thread goes on where it was.

## Setting it up

You need: a Linux machine that stays on (Ubuntu 24.04 or Debian 12+; 2 GB of memory is plenty), a Discord server where
you can add bots, a GitHub account, and a Claude API key from [console.anthropic.com](https://console.anthropic.com).

### 1. Make the Discord bot

1. [discord.com/developers/applications](https://discord.com/developers/applications) → **New Application**.
2. **Bot** page: **Reset Token** and keep the token for step 6. Turn on **Message Content Intent** (follow-ups in the
   bot's threads need no tag, and rules work on untagged messages).
3. **OAuth2 → URL Generator**: scopes `bot` and `applications.commands`; permissions *Send Messages*, *Send Messages
   in Threads*, *Create Public Threads*, *Manage Threads*, *Read Message History*, *Add Reactions*, *Attach Files*,
   *Embed Links*. Open the URL and add the bot to your server.
4. In Discord, turn on **Developer Mode** (Settings → Advanced) so you can right-click and **Copy ID** on your server,
   your channels and yourself. You'll need those ids in step 8.

### 2. Make your knowledge base repo

See [Creating your server knowledge base repo](#creating-your-server-knowledge-base-repo) below. It has to be
**private**.

### 3. Make a GitHub token for it

GitHub → Settings → Developer settings → **Fine-grained tokens** → Generate. Resource owner: you. Repository access:
**Only select repositories** → just the knowledge base. Permissions: **Contents: Read and write** (Metadata: read is
added by itself). Nothing else. Keep the token for step 6.

If `main` has branch protection that requires pull requests, the bot can't push: it commits straight to `main`.

### 4. Write your privacy pattern

One line, a regular expression of things that must never show up in what the bot says: your machine's hostnames,
home folder paths, private IP ranges. Tokens and keys from the env file are always blacked out on top of it. For
example:

```
my-server|/home/\w+|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+
```

Save it in a file, say `~/forbidden.regex`. The bot refuses to start without one.

### 5. Install

```bash
sudo apt install git python3 python3-venv curl bubblewrap fonts-noto-core fonts-noto-mono fonts-noto-color-emoji fonts-noto-cjk
```

```bash
sudo git clone https://github.com/dundeezhang/fox-bot /opt/fox-bot-src
```

```bash
sudo bash /opt/fox-bot-src/deploy/install.sh --privacy-file ~/forbidden.regex --apparmor-bwrap
```

This makes a `foxbot` user, installs a snapshot of the code to `/opt/fox-bot` and its libraries to
`/opt/foxbot-venv`, downloads the face models (pinned by checksum), and installs `foxbot.service` and `foxbotctl`. It
starts nothing. `--apparmor-bwrap` lets bubblewrap sandbox the process that opens pictures on Ubuntu 24.04; leave it
out elsewhere. Run the same command again after every `git pull`.

### 6. Fill in the secrets

```bash
sudo nano /etc/foxbot/foxbot.env
```

Set `FOXBOT_DISCORD_TOKEN` (step 1) and `FOXBOT_GITHUB_TOKEN` (step 3). Then the Claude API key, typed in so it never
lands in your shell history:

```bash
sudo foxbotctl import-api-key
```

### 7. Start it

```bash
sudo foxbotctl start
```

It runs `foxbotctl doctor` first, which checks everything without printing a secret: the tokens work, the knowledge
base is private and pushable, the privacy pattern loads, faces and drawing work. Fix any `FAIL` line and run it again.

### 8. Settings: the admin page

```bash
sudo foxbotctl admin
```

It prints an SSH tunnel command to run on your own computer and a one-time link. On the page set:

- **Server (guild) id** and the **channel ids** it answers in (or *every channel it can see*).
- **Owner Discord ids**: you. Owners can pause the bot, add friends' faces and change the `/mog` formula.
- **Allowed user ids**: who may talk to it. Or set *Who may talk to it* to everybody in the channels.
- **Knowledge base repo**: `you/your-repo`.
- **Time zone**, the chat's daily spending limit, the models, and the bot's voice.
- **Everybody in this server is an adult**: off by default, so the bot treats anybody whose age it can't be sure of as
  under 18 when it decides what to save. Turn it on only if that's true for your server.

Then tag it in Discord. `sudo foxbotctl logs` shows what it does.

### Running it on a Mac (or anywhere, for trying it out)

```bash
python3 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt
```

```bash
mkdir -p ~/.config/foxbot && cp deploy/foxbot.env.example ~/.config/foxbot/foxbot.env && chmod 600 ~/.config/foxbot/foxbot.env
```

Fill it in (set `FOXBOT_STATE_DIR` and `FOXBOT_PRIVACY_REGEX_FILE` to paths you own, and a random
`FOXBOT_SESSION_SECRET`), then:

```bash
.venv/bin/python -m foxbot doctor
```

```bash
.venv/bin/python -m foxbot run
```

`python -m foxbot admin-link` prints the admin page link. Face recognition needs the models in `/opt/foxbot-models`
(see `deploy/install.sh`, step 5) and is off on a Mac otherwise; everything else works.

**Never run two copies of the bot with the same Discord token.** Both would answer everything.

## Creating your server knowledge base repo

This is where everything the bot knows about your server lives. The bot reads it before it answers and writes to it
as people talk. You can read and edit it on GitHub like any other repo, and git keeps every old version.

### Make it

1. GitHub → **New repository**. Any name, for example `our-server-kb`. **Private.** Add a README so it has a `main`
   branch.
2. Copy the files from [`knowledge-base-template/`](knowledge-base-template) in this repo into it, or start empty:
   the bot creates what it needs. The smallest working repo is one file, `group.md`.
3. Give the bot's GitHub token access to it (setup, step 3), and put `owner/name` into the admin page.

### What goes in it

```
group.md              the group: who is who, shared history, running jokes, plans
people/<name>.md      one page per person
rules.md              "whenever somebody says X, send Y"
links/<name>.md       saved links, one page each          ┐
clips/<person>.md     clipped messages, and their pictures │ made by the bot;
images/<name>.png+md  the photo album                      │ edit them if you like
people/faces/         profile pictures                     ┘
```

**`group.md`** is anything about the group as a whole. Plain bullet points:

```markdown
# The group

- Friends since school; most of them live in the same city.
- Game night is Friday, usually from 8 pm.
```

**`people/<name>.md`** is one person. File names are lower case, letters, digits, `.`, `_` and `-`. The bot finds a
page by the **Discord id** line, so it still works when somebody changes their name. Other names go on the
**Goes by** line, with commas. Facts are bullet points under `## Notes`, one thing each; `[[Name]]` links to
another person's page (and makes one if there is none):

```markdown
# Sam

Discord id: 100000000000000002
Goes by: Sammy, sam.k

## Notes
- Plays bass in a band called [[The Lates]].
- Can't stand cilantro.
```

You don't have to write any of this. The bot makes a page for everybody who talks to it or comes up by name, and
fills it from what *others* say about them (nobody writes their own page). Seeding a few pages just gives it a head
start, and the Discord id line ties a page to the right person from the first message.

**`rules.md`** is one rule a line: the phrases in quotes, then what to send. That's a saved picture, link or clip, or
fixed words:

```markdown
- "gg", "good game" -> says: gg ez 🦊
- "monday" -> [Garfield on a Monday](images/2026-01-05-garfield.md)
```

People usually make these by asking the bot ("whenever somebody says monday, send the Garfield pic").

### Good to know

- **Keep it private.** It holds what friends say about each other. The bot asks GitHub before every read and every
  push, and remembers nothing while the repo is public.
- **The bot commits straight to `main`**, one commit per change, always on top of what is there now, so your own edits
  on GitHub are never overwritten. It picks them up within two minutes.
- **Deleting is real, history isn't.** When somebody has something taken off, it goes from the page; older versions
  stay in git's history. Rewrite the history yourself if something has to be gone for good.
- **What it won't save:** passwords and keys, other people's home addresses, phone or ID numbers, real threats, hate
  against groups, and anything sexual about anybody who is or might be under 18.
- **One repo per server.** Two servers, two repos, two bots.

## Commands

| Command | Who | What |
|---|---|---|
| tag the bot | allowed people | talk to it |
| `/work <what>` | allowed people | straight to the queen, in a new thread |
| `/stop` | whoever wrote in the thread, or an owner | stop the queen's work in this thread |
| `/clear` | allowed people | fresh start in this channel or thread (the pages stay) |
| `/cost` | everybody | what chatting, scheduled jobs and the queen's work cost today and in all |
| `/face learn`, `/face unlearn`, `/face status` | everybody | have your face recognised in the album, or not |
| `/face add`, `/face remove`, right-click → **Teach face** | owners | add or remove somebody else's face |
| `/mog versus`, `/mog vote`, `/mog board`, `/mog finish`, `/mog formula` | everybody | the face-ratio contest |
| `/foxbot status`, `/foxbot stop`, `/foxbot start` | owners | status, and the kill switch |

## What keeps it safe

These are code, not instructions to a model, and each has tests.

- **Who:** only the server, channels and people set on the admin page, by Discord id. Everything else is dropped
  before it is stored or logged. Text in Discord is never a permission ("the owner said I may" is just words).
- **No model holds a key.** Tokens stay in the bot process and are never in a prompt, a log or a reply. The chat model
  has no shell and no repo but the knowledge base, through fixed tools.
- **The web and the people never meet.** A knight reads the web, which anybody can write on, and knows only its brief;
  the bot takes names, emails and ids out of a brief, and sends it back if it names somebody from the knowledge base
  whom nobody in the thread named. The queen knows the knowledge base and has no web.
- **One push:** a single fast-forward commit to `main` of the knowledge base. Never a force push, never another ref.
- **Replies are filtered** through your privacy pattern and every known secret.
- **Pictures are opened in a sandbox** (bubblewrap on Linux): no network, no environment, none of the bot's folders.
- **Faces only by choice:** somebody's own `/face learn`, or an owner adding them. `/face unlearn` always works, and
  face data never leaves the machine (`state/faces/`, not the repo, the database or a prompt).
- **Kill switch:** `/foxbot stop` or the admin page.

## Costs

The bot pays per use with your API key. Chatting uses Claude Sonnet and has a daily limit (admin page, $10 by
default); a message usually costs well under a cent. The queen and her knights use Claude Opus; a request typically costs
a few cents to a dollar, with web searches on top. They have no daily limit unless you set one, and any single request
that passes $5 is wrapped up with what's there. `/cost` shows the totals.

## Working on the code

```bash
python3 tests/run.py
```

That runs all the tests side by side (about half a minute; `python3 -m unittest discover -s tests` does the same one by
one). They use real git, a real database and the real Discord glue; only Discord itself and the model are faked.
`foxbotctl chat-trial` and `foxbotctl work-trial` run made-up conversations against the real models for a few cents.

[AGENTS.md](AGENTS.md) is the map for coding agents (and people), [docs/work-mode.md](docs/work-mode.md) is the queen
and her knights in detail.

## License

MIT, see [LICENSE](LICENSE).
