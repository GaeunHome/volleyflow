# The LINE assistant

A member can write to the Official Account the way they would write to the
organizer ("I can't make it next Tuesday, 阿凱 will stand in for me") and
have it done, without opening the app. It is off unless switched on.

## What it can do

| Request | What comes back |
|---|---|
| Their games | the next four games of each of their clubs, and where they stand in each |
| Who is coming | one game's roster: how full it is, who plays, who is away, who is waiting, and a button for their own place in it (請假, 報名, or taking either back) |
| Their balance | what they owe or are owed in each club, the same figure the app shows |
| Leave, or taking leave back | a card to confirm |
| Naming a 代打 | a card to confirm |
| Signing up, or cancelling a signup, for themselves and people already in the club | a card to confirm |
| Anything else | a menu of what can be done |

Answers are cards with buttons rather than text: a game in the list opens its
roster, a finished change offers the roster it left behind.

Settling a season, calling off a game, the fee notice, deleting anything and
removing people are never done by chat.

## How a request becomes a change

1. **The message is read into one request from a fixed list**: an action, one
   of the games listed, and names copied from the message. This is the only
   thing a model does.
2. **The request is tried.** The functions behind the app's own buttons make
   the change, with the app's own permission checks, in a session that
   keeps nothing. What happened is written on a card, and the change is
   undone. A card is therefore an account of what the change does (who takes
   the freed place, who goes back to the queue, what it costs) and not a
   prediction written separately, which could drift from the rules.
3. **The member presses 確認.** The change is made again and kept only if its
   outcome is the one on the card. If the last place went to somebody else
   in between, nothing is kept and a new card is shown.

A card can be confirmed for ten minutes. Nothing is stored for it: the button
carries the request, the time it expires and a digest of the outcome.

## Which game a message means

The card names the club, the date and the day as people say it (下週二), so
that a misreading is visible before anything is confirmed. Where more than
one game could be meant, the member is given them to choose from, and
nothing is guessed:

| The message | What comes back |
|---|---|
| names one game | that game's card |
| names no game, from a member of one club | the next game's card, with 其他場次 for the rest |
| names no game, from a member of several clubs | the coming games of all of them |
| names a day two of their clubs play on | those two games |
| names several games | those that are left to do, one at a time |
| names a day with no game | the coming games |

A game the request cannot apply to is never offered: somebody who is not a
fixed member of a season is not asked about taking leave from it. Choosing a
game brings up its card; only the card's own 確認 changes anything.

A member of several clubs sees their games one club to a card, side by side,
and their balances on one card but never added up, since each is owed to a
different organizer.

## Why a wrong guess is harmless

Reading a message can never be fully reliable, whether by a model or by
rules, so nothing that matters depends on it.

- **A message alone changes nothing.** The most it can do is bring up a card,
  and the card names the club, the game, everybody else it moves and the
  money.
- **No model decides who may do what, or any amount.** The app's rules do
  both, and refuse what they would refuse in the app.
- **No model writes a word of a reply.** Every reply is a fixed form filled
  in from the database.
- **A name must be in the message.** An answer naming somebody the message
  does not is discarded, and so is anything outside the fixed list.
- **The sender is who LINE says it is.** Each delivery carries a signature
  made with the channel secret; without a valid one it is refused, and with
  no secret configured everything is refused. A button acts for the account
  that pressed it, whatever it carries.
- **A question is answered from a read-only transaction**, so the database
  refuses a write whatever the code does.
- **Only private chats are answered.** Messages in a group are ignored.

There is deliberately no filter for risky requests. A list of patterns
stops only the wording its author thought of: one built for this assistant
stopped 3 of the 21 such messages it had not been written against.

## With and without a model

The model is a local one run by [Ollama](https://ollama.com). It is given the
message, today's date and the list of the member's coming games, each marked
今天, 下週二 and so on, because small models are poor at calendar arithmetic.

If no model is configured, or it does not answer, a message can still be one
of the commands said on their own: 場次, 帳務, 名單, 請假, 取消請假, 報名,
取消報名. The menu's buttons say these. Any other message is met by a view
chosen by keywords, or by the menu, and never by a card to confirm.

## How well it reads

`tests/assistant/messages.yaml` holds the messages the reading is scored on,
with what is acceptable for each. Those marked `unseen` were written by an
author who had seen neither the keywords nor the prompt. The model has not
been scored yet.

```sh
uv run python scripts/assistant_eval.py
uv run python scripts/assistant_eval.py --ollama http://127.0.0.1:11434
```

These are invented messages, so they compare ways of reading with each other
and do not predict the rate among real members.

## Trying it without LINE

```sh
uv run python scripts/assistant_chat.py
```

opens a chat window on <http://127.0.0.1:5601> with two made-up clubs in a
temporary database. Everything but LINE itself is the real thing, and the
cards are drawn from the messages LINE would be sent.

## Turning it on

Set these on the API and point the Messaging API channel's webhook at
`https://<your API>/webhooks/line`. Replies do not count towards LINE's
monthly quota of pushes.

| Variable | Value |
|---|---|
| `VOLLEYFLOW_ASSISTANT` | `1`. Without it the address does not exist. |
| `LINE_CHANNEL_SECRET` | the Messaging API channel's secret |
| `VOLLEYFLOW_ASSISTANT_OLLAMA_URL` | optional; where Ollama answers |
| `VOLLEYFLOW_ASSISTANT_MODEL` | optional; which of its models, instead of the default in `assistant/requests.py` |

The Messaging API channel and the LINE Login channel must belong to the same
provider, or the same person has a different id in each.
