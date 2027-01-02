# The Helper

A small model that helps while you work: it writes, explains and proposes. It is not an agent: it
runs no commands and changes no files.

## Turn it on

1. Add a provider in **Settings → Providers**: a model on your own computer, or an external service.
2. Open **Settings → General → Helper model**, pick the provider, press **Fetch models**, pick a model.
3. Save. The ✨ buttons appear. Each has its own switch in the same card.

## Where it helps

| Place | What it does |
|---|---|
| Home and the message box of a chat | rewrites your text, adds details, translates Polish ↔ English |
| Menu of an answer | explains it simply, suggests next steps |
| Flow editor | adds a step from a description, writes and reviews prompts, names things |
| A failed run on Home | **Why?** says what probably went wrong |
| Merge conflicts | **Propose** and **Explain**, see [When changes clash](merge-conflicts.md) |

## When it asks you

When two sides of a merge exclude each other, it leaves the choice to you. A step described too
loosely gets a question back instead of a guess.

## What it will not do

- It does not save a flow, a file or a merge. It proposes, you accept.
- It does not hide its work: *Undo* brings your text back, and *Stop* ends it at once.

Three things it does without a click: it names a new chat after the first answer, suggests next steps
after a reply, and explains an answer that failed. Each has a switch under **Automations**. It writes commit messages only after
you turn that on.

## What it sends

Only what the button is about, to the provider you picked:

- **Your text**, the answer or the chat it should work on.
- **Flow drafts and new steps:** also the names and descriptions of your agents, commands, flows and
  machines, and the names of variables, never their values.
- **Why?:** the task or command of the failed step, the end of its output and the error.
- **Merges:** the conflicts with 30 lines around them, and what each side was for.

If this must not leave your network, pick a provider that runs on your own hardware. What the Helper
uses is not counted to the limits in **Spending**.
