# Draft flow

Describe the work in your own words and get a flow: steps, arrows and who does what.

## How it works

1. Choose **Draft a flow** on Home, or switch on **Draft flow** under the message box of a chat.
2. Say what starts the work, what should happen, how to check it and where you want to be asked.
3. Pick where the flow belongs: one project, or all of them.
4. Send. The drawing appears in the chat, built from the agents, commands and machines you have.
5. Ask for corrections in the next message, then open the draft and choose **Save flow**.

With a Helper model there is also **Draft with model**. It asks that model directly, without an agent.

## When it asks you

- A draft that cannot work shows its problems and cannot be saved. **Ask model to fix** sends them back.
- An agent or a command you do not have yet is shown as new. It is created only when you save.

## What it will not do

It saves nothing and runs nothing by itself. It does not show your secrets to the model: of a set of
variables it knows the names only.

## A description that works

```
Update the outdated packages, one commit for each.
Run pytest. If it fails, let the agent repair it and test again.
Show me the changes before anything is merged.
```
