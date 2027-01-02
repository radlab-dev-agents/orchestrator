# Draft flow

Describe the work in your own words and get a flow: steps, arrows and who does what. It works best
after a conversation, when the agent already knows what you are after.

## Talk first, then draft

1. Open a chat and talk about the work as usual: what is wrong, what the choices are, what you prefer.
   Ask the agent not to change anything yet.
2. When you agree on what to do, switch on **Draft flow** under the message box. Stay in the same chat.
3. Ask for the flow: *"Make a flow of this. One agent for each of the three fixes, all at the same time.
   Then one agent reviews everything together and I approve."*
4. Look at the drawing, ask for corrections, then press **Save as flow**.

In Draft flow the agent does not ask questions. It fills gaps with a sensible choice and writes its assumptions
under the drawing. So settle open questions in the conversation, before you draft.

If you already know what you want, skip the talking: **Draft a flow** on Home does the same in one go.

## How a message becomes a graph

1. **Your message is sent with a catalog**: the agents, commands, flows, machines and sets of variables that fit
   the chosen place. In a chat, the agent also has the conversation so far.
2. **The agent picks a shape**: a line, side by side, a choice, a repeat.
3. **It writes the graph**: steps, arrows, a full task for each agent and what one step hands to the next.
4. **Syqenza checks it**: every arrow leads somewhere, every agent exists, no loop runs forever.
5. **You see the drawing.** Nothing is saved yet.

## What your words turn into

| You write | You get |
|---|---|
| "then", "after that" | an arrow from one step to the next |
| "at the same time", "independently" | steps with no arrow between them, so they run side by side |
| "when all are done" | one step that the arrows of all of them lead to |
| "until the tests pass" | an agent step that repeats until a command passes |
| "if it is critical … otherwise …" | a decision with a road for each case |
| "for each file on the list" | a repeat for each, with a flow of its own for one item |
| "ask me before…" | an approval |
| "use high effort", "no step limit", "at most $5" | the setting itself, shown on the card before you save |
| "on the branch feature/x" | the branch of the flow |
| "I give the address when I run it" | a field to fill in when you press Run |

## Environments and effort

- **A new agent gets its environments by name.** A set named after the engine (*Claude envs* for Claude Code) or after
  the agent (*Backend dev keys* for the agent *Backend dev*) is ticked for you, here and in the form of a new agent.
  The card lists all sets under each new agent: tick or untick before you save. When two ticked sets hold the same
  variable, the card says which one wins.
- **Effort**, next to the project, applies to the whole flow. You can still change it on the card, for everything or
  for one new agent. What you ask for one step or one agent goes before it.
- An agent you already have is never changed: it keeps its environments, and a chosen effort is set on the step.

## Agents side by side

Say which parts do not depend on each other and who puts them together. That is what makes the graph parallel.
Name the files or areas each one works on: the less they overlap, the less they clash.

Before you run it:

- In the **Run** window open **Safe copy and merging** and tick **Give every agent its own copy**. Without it they
  work in one folder and can overwrite each other.
- **Settings → General → Parallel work** says how many agents work at once. It is three until you change it; the
  others wait in a queue.

When each part is checked and repaired in a loop, the step that joins them waits until every loop is over.

To give *the same* task to several agents and keep the best answer, see [Several agents on one step](several-agents.md).

## Correct it

Write what should change: *"add a security review next to the code review"*, *"ask me before the merge, not after"*.
Each answer is a complete new draft; the card lists what changed. **Tidy** fixes common things without the agent, for
example **Parallelize independent steps**. What is left you can change in the flow editor after saving.

## When it asks you

- A draft that cannot work shows its problems and cannot be saved. **Ask model to fix** sends them back, up to three times.
- An agent or a command you do not have yet is shown as new. It is created only when you save.

## What it will not do

- It saves nothing and runs nothing by itself.
- It does not show your secrets to the model: of a set of variables it knows the names only.
- The steps do not remember your conversation. Each agent gets only the task written in its step and the results you
  pass on, so open a step and check that the important things are there.
- It should not ask you for things you already agreed on. If the card lists such a thing under *You will be asked
  for these when you press Run*, write: *"Put it into the tasks of the steps"*. Leave a field empty and the
  **Run** window warns you first.
- **Draft with model** (with a Helper) does not read the conversation, only the message you typed.

Do you see code instead of a drawing? Switch on **Draft flow** in that chat and the drawing is back.

## Three ways to ask

```
Make a flow of what we agreed. One agent for each part, at the same time,
each on different files. Then run all tests and let another agent review the whole.
```

```
Let three agents check this project at the same time:
security, speed and missing tests. They only read. Then one agent joins the findings into one list, the worst first.
```

```
Update the outdated packages, one commit for each.
Run pytest. If it fails, let the agent repair it and test again.
Show me the changes before anything is merged.
```
