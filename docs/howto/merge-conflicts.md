# When changes clash

Two agents, or an agent and you, changed the same lines. Git cannot know which version is right, so
the merge stops and waits. Nothing is lost: both versions are there.

## Where it happens

- **Between steps of a run.** Agents on separate copies changed the same lines. The step waits; press
  **Resolve the conflict** on it, or **Resolve** on Home.
- **At the end of a run or a plan,** when it is merged into a branch that has moved on. The window opens by itself.

A merge from a chat is different: it is called off and your files stay as they were. Ask the agent to
merge your current branch into its copy and settle the clash there, then merge again.

## Read the window

| Column | What it holds |
|---|---|
| **Ours** | the branch that receives the changes |
| **Result** | what the file will hold |
| **Theirs** | the changes coming in |

Take a side with the arrows, keep both, or edit the lines yourself.

## How Propose decides

It decides by what the changes were **for**, not by how the lines look. It is told:

1. what you wrote in *What should the result be?* This comes first,
2. the goal of the flow and what the run was started with,
3. the tasks and the summaries of the steps that changed this file,
4. the commits of both sides.

Two additions in one place usually both stay. When one side rewrote what the other changed, the change
is carried into the new version. Under each conflict you read one sentence why.

*Propose* works on the conflicts that are still open. What you decided yourself is kept.

## When it asks you

**You decide** appears when the two purposes exclude each other, for example a limit of 20 on one side
and 50 on the other. Pick a side, or write what you want and press *Propose* again. A very long conflict
is left to you too.

## What it will not do

- It writes nothing to disk. **Save file & stage** does, and **Complete merge** ends the merge.
- It does not touch lines outside of conflicts, and the rest of the file is not sent to the model.
- It does not run your tests. Run them after the merge: a file without conflicts can still be wrong.

One **Undo** takes back the whole proposal. **Abort merge** takes back everything.

## Fewer conflicts, better proposals

- Say in the prompt of a step what it is *for*: "limit the page to 50 orders, the phone app needs it" helps
  more than "change the limit".
- Give steps that run side by side different files.
- Merge often. Small changes clash less.
