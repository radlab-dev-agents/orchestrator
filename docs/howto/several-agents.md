# Several agents on one step

Give the same step to a few agents and keep the best result. Good for work where the first answer is
rarely the best one: a hard bug, a design, a text.

## How it works

1. Open an agent step in the flow editor and add up to three agents under **Let others try it too**.
2. Fill **Repeat until this command passes**, for example `npm test`. It is optional and worth it.
3. Run the flow. Each agent works on its own copy of the project, so they do not disturb each other.
4. Those that do not pass the check drop out.

## When it asks you

When more than one result is good, the run waits. Compare the answers and the changes on its page and press
**Use this one**. When only one is left, it is taken without asking. When none is, the step fails.

## What it will not do

It does not join the results: one is used, the others are dropped. It is not cheaper either. The step costs
as much as all its agents together.
