# Limits on money

A limit stops new work, not work in progress.

## How it works

In **Settings → General → Spending** set a limit for a calendar month, for one run of a flow, or both. The month
counts chats and flows together. A flow can have its own limit in its settings; 0 there means none.

A run counts with everything it started: flows inside it, repeated steps and attempts that failed.

## When it asks you

At the limit the steps in progress finish and the next ones wait. You are asked on Home, on the run and by
notification: allow as much again, or stop. So the sum can end a little above the limit.

## What it will not do

It cannot count what it is not told:

| Who | What the limit sees |
|---|---|
| Claude Code, OpenCode | the cost they report |
| Codex, Gemini, Qwen | an estimate, once you enter the price of tokens in the same card; until then $0 |
| Copilot, your own command | nothing |
| The Helper, chats with a model | nothing |

For those, set a limit at your provider as well.
