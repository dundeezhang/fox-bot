# Work mode: the queen and her knights

The chat part is quick and has no web. Anything long or hard goes to the queen, in a thread of its own. The code is
`foxbot/court.py`.

| | Who | Model | Does |
|---|---|---|---|
| **Chat** | whoever may chat, in the bot's channels | Sonnet, medium effort | talks, remembers, decides who takes a message |
| **Queen** | one conversation a thread | Opus, high effort | anything long or hard; answers in the thread |
| **Knight 1, Knight 2** | the queen | Opus, high effort | one piece of work each: the web, data, numbers. Report to her only |

## How it goes

1. The chat part hands the message over (`hand_over`); the bot opens a thread on it, and the chat's one line is the first thing in it.
   `/work <what>` does the same without the chat part.
2. The queen answers what she can herself. The rest she cuts into pieces (`assign`); two given at once run at once, a third waits for a free knight.
3. One message in the thread shows what's going on and is edited while it happens ("♞ Knight 1, Trains: searching ...").
4. Her answer comes as a message of its own, with the files she made. Simple and short unless somebody asks for more.
5. Anybody who may chat can go on in the thread, no tag needed, also while she works: it reaches her at the next step.
6. `/stop` in the thread ends it (somebody who wrote there, or an owner). The next message goes on from there. `/clear` starts her conversation over.

## Who can reach what

- They are calls to the Claude API from the bot, not sessions: **no repo, server, shell on this machine or key**. Code runs in Anthropic's
  container, without internet.
- **A knight has the web and knows only its brief.** No pages about people, not the thread. Code takes emails and ids out of a brief, and sends it
  back if it names somebody from the knowledge base whom nobody named in the thread.
- **The queen has the knowledge base and no web.** So a web page that gives orders finds nobody who both reads it and knows something.
- Her answers go through the same filters as the chat's (the privacy pattern, contact details).

## Money and limits

- **No daily limit** unless the admin page sets one (`work_daily_usd`): when that is used up the thread says so, and the work goes on by itself after
  midnight. `/cost` shows "General work" on its own line.
- Past $5 in one request the knights report with what they have and the queen finishes. Files are deleted at Anthropic once they're sent. Four
  threads at once, the others wait.
- The kill switch holds everything; it goes on when the bot is back.

## Restarts

Everything said and done is in the database before the next step (`tasks`, `quests`, `court_messages`), so a restart loses at most the call that was
running. Finished reports aren't done again, and the progress message stays the same one.

## Trying it

`foxbotctl work-trial` (pretend people, real models): `routes` is who takes which of a set of messages (a few cents), `work` is three real jobs
(a dollar or two). Results are in the chat's search, so "what did you find about X" works anywhere.
