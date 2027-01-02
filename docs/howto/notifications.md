# Notifications

Syqenza can write to your phone or a team chat when something waits for you, starts or ends. You choose what, and where.

## Set up a channel

1. Install the free **ntfy** app on your phone and subscribe to a topic with a long random name.
   Whoever knows the name can read it, so make it hard to guess.
2. Open **Settings → Notifications → Add a channel** and paste the address, for example `https://ntfy.sh/your-long-name`.
3. Press **Send a test**, then **Add**.

Incoming webhooks of Slack and Discord work the same way, and so does any address that takes JSON. Add as many channels as you
like. When a message does not go out, the reason is shown next to the channel.

**A topic that needs a login?** Under *To send there it needs* pick **An access token** and paste it (on ntfy it starts with `tk_`),
or pick a login and a password. Your own webhook can also get a header such as `X-Api-Key`. Slack and Discord need nothing more:
their address already holds the token. When you move the channel to another server, enter the token again. Use an `https://`
address with a token, because over `http://` it travels unencrypted.

To open links on the phone, set `SYQENZA_PUBLIC_URL` in `.env` to an address the phone can reach.

## What is sent

| What | At first |
|---|---|
| Something waits for your decision, or a cost limit is used up | always, to every channel |
| A run or a plan ends | on |
| A run or a plan starts | off; suggested when you pick **Start later** |
| Each step starts or ends | off |
| An answer in a chat is ready | off |

Steps that start or end within a few seconds share one message. A flow inside another flow sends
only its questions: the whole is told once. In a plan you hear about the plan and, as the flow or its block says, about each
of its flows. Messages never contain what an agent wrote.

## Choose for one thing only

The setting closest to the run wins. Each place says only what it wants different:

**Settings → project → flow → plan → trigger → this run**

- **One run**: the **Notifications** section of the Run window, or **Notifications…** in the "⋯" menu while it runs.
- **A flow**: also in **Settings of the flow** (the gear in the editor), saved together with the flow. The Run window then
  starts from these settings, and what you change there holds for that run only.
- **A project, flow, plan, trigger or chat**: **Notifications…** in its "⋯" menu. **As in …** there takes your changes back.
- **One flow of a plan**: click its block in the plan and open **Notifications**. What you do not change is as in the flow.
- **One step**: click it in the flow editor and open **More options**. This wins over the run.
  An approval step can choose the channel it asks through.

For example: all runs tell your phone when they end, the nightly flow also writes to the team channel, and only its *Deploy* step
tells when it starts.

## Answer from the message

A message about a decision opens a page with what is asked and two buttons, without logging in.
Whoever has the link can answer. So for a channel many people read, leave **Can answer from the message** off;
its messages then link to the app. New Slack and Discord channels start that way.

On ntfy you can also switch on **Approve and Reject right in the message**: one tap, without the page.

## Merge from the phone

When a run on a separate copy succeeds and has changes, the message says **Review & merge**. The page shows the changed files
and the branch they go to, and has one button. If the changes clash, or the project folder has unsaved
changes, nothing is merged and you finish it on the computer.
