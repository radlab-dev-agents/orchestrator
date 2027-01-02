# Start on its own

A flow can start without you: at a set time, when another flow ends, or when another program calls it.

## How it works

Open the flow and choose **⋯ → Start automatically…**

| Start | What you give |
|---|---|
| **when another flow finishes** | the flow to wait for, and whether it has to succeed or to fail |
| **cron (schedule)** | a time: `0 2 * * *` is every day at 2:00, by the clock of this computer unless you pick another zone |
| **webhook (HTTP)** | nothing. You get an address and a secret, shown once |

A run that ends twice, because you ran a step again or finished without a failed one, starts the next flow once. The trigger's
history then says *not started again*. If you cancelled a start that followed a failure and the run then ends well, the next
flow does start.

The flow works on the branch from its settings. When it should see the changes of the flow before it, those changes must be
on that branch first: turn on **Merge the result when the run succeeds** there, or start the second flow by hand after the merge.

To run several flows one after another, make a plan in
**Flows → Schedule**.

## When it asks you

The flow stops at the same places as when you start it: approvals, limits on money, clashing changes. Turn on
notifications in **Settings → Notifications**, so that it does not wait until the morning.

## What it will not do

- It does not start while Syqenza is off or the computer sleeps. Missed starts are marked in **Schedule** and are
  not made up for: open the trigger and press **Run now**.
- It does not work on a separate copy unless you tick its own git worktree in the trigger. Do it for flows that change files.

## Before the first night

Run the flow by hand once, and set a limit in **Settings → General → Spending**.
