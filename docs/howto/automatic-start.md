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

The flow works as **Safe copy and merging** in its settings says: in the project folder, or on a separate copy of its branch.
When it should see the changes of the flow before it, turn on **Merge the result when the run succeeds** in that one, and give
both the same branch.

## Several flows, one after another

Make a plan in **Flows → Schedule**. Click a block to set things for that flow in this plan only:

| Section | What it holds |
|---|---|
| **What it works on** | inputs, [[KEY]] values, more files |
| **Safe copy and merging** | a separate copy, a copy for every agent, merging, the branch |
| **Notifications** | what is told about this flow, and where |

What you do not change is as in the flow, also when you change the flow later. **Back to the settings of the flow** undoes it.
The block holds however its flow starts: with the plan, on a schedule, by a webhook or after the flow before it.
A plan that is already running keeps the settings of its blocks from its start.

Click the name of the plan to choose where its flows work when you run it:

- **every flow works as its block says**: the next flow sees the changes of the one before only when that one merges into the
  branch the next one starts from. The block warns you when it would not.
- **all flows share one separate copy**: each sees what the ones before it changed, and you merge once, at the end.

If two plans start the same flow after the same one, it starts once. When their blocks differ, it starts once for each plan.

## When it asks you

The flow stops at the same places as when you start it: approvals, limits on money, clashing changes. Turn on
notifications in **Settings → Notifications**, so that it does not wait until the morning.

## What it will not do

- It does not start while Syqenza is off or the computer sleeps. Missed starts are marked in **Schedule** and are
  not made up for: open the trigger and press **Run now**.
- It does not work on a separate copy unless the settings of the flow say so. Turn it on for flows that change files.
- It does not stop a plan when a merge was refused. The step then says *Not merged* and why, and the next flow starts without
  those changes.

## Before the first night

Run the flow by hand once, and set a limit in **Settings → General → Spending**.
