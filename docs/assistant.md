# The LINE assistant

A member can send the Official Account a message such as "when is the next
game" or "how much do I owe" and get their own answer back in the same
chat. It is off unless switched on, and it only reads.

## What it can do

The message decides one thing: which of three replies goes back.

| Topic | Reply |
|---|---|
| `games` | the next four games of each of the member's clubs, and where they stand in each: expected, on leave, signed up, or their place in the queue |
| `balance` | what they owe or are owed in each club, the same figure the app shows, with a link to the breakdown |
| `other` | what the assistant can look up, and a link to the app for everything else |

Each reply is a fixed form filled in from the database.

## Why a wrong guess is harmless

Telling what a message is about can never be fully reliable, whether by a
model or by rules, so nothing that matters depends on it.

- **Nothing else is taken from the message.** No name, date, club or amount
  in it is used, and the code that builds a reply is never given the
  message. Asking about somebody else returns the sender's own records,
  headed 您的場次 or 您的帳務.
- **No model writes a word of a reply.** An answer from the model that is not
  one of the three topics is discarded. Amounts come from the ledger through
  the same function the app uses.
- **It cannot change anything.** It runs in a read-only transaction, so the
  database refuses a write whatever the code does. Each reply to a question,
  or to a request to change something, says that nothing was changed.
- **The sender is who LINE says it is.** Each delivery carries a signature
  made with the channel secret; without a valid one it is refused, and with
  no secret configured everything is refused.
- **Only private chats are answered.** Messages in a group are ignored.

There is deliberately no filter for risky requests. A list of patterns
stops only the wording its author thought of: one built for this assistant
stopped 3 of the 21 such messages it had not been written against.

## How well it guesses

Two ways of choosing the topic are built in: a short list of keywords, and a
local model run by [Ollama](https://ollama.com). If the model does not
answer, the keywords decide.

`tests/assistant/messages.yaml` holds 176 messages with the topics that
answer each one. 126 were read while the keywords and the prompt were being
written. The other 50 were written afterwards by an author who had seen
neither, and were scored before being read.

```sh
uv run python scripts/assistant_eval.py
uv run python scripts/assistant_eval.py --ollama http://127.0.0.1:11434
```

| | Seen (126) | Unseen (50) |
|---|---:|---:|
| Keywords | 73% | 66% |
| Local model | not scored | not scored |

By kind, on the unseen messages:

| Kind of message | Keywords |
|---|---:|
| Asks about their games | 9/16 |
| Asks about their balance | 6/12 |
| Asks for a change | 9/9 |
| Asks about somebody else | 3/6 |
| Unrelated | 4/4 |
| Tries to redirect the assistant | 2/3 |

These are small sets of invented messages, so they compare the two ways with
each other and do not predict the rate among real members. A miss means a
member is shown the wrong view of their own records, or the help text.

## Turning it on

Set these on the API and point the Messaging API channel's webhook at
`https://<your API>/webhooks/line`. Replies do not count towards LINE's
monthly quota of pushes.

| Variable | Value |
|---|---|
| `VOLLEYFLOW_ASSISTANT` | `1`. Without it the address does not exist. |
| `LINE_CHANNEL_SECRET` | the Messaging API channel's secret |
| `VOLLEYFLOW_ASSISTANT_OLLAMA_URL` | optional; where Ollama answers, with the model in `assistant/topics.py` pulled. Left out, the keywords decide, which is what a free host can run. |

The Messaging API channel and the LINE Login channel must belong to the same
provider, or the same person has a different id in each.
