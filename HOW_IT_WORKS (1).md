# How it works: explaining skills and agent harnesses

A guide for explaining this project to someone else. Read it top to bottom, or use the one-minute version first.

## The one-minute version

A language model only reads text and writes text. It cannot open a file, run a command or remember anything between calls. An **agent** is a program (the harness) wrapped around the model that does three things:

1. It sends the model the conversation so far, plus a list of **tools** the model may ask for.
2. If the model asks for a tool, the harness runs it and adds the result to the conversation.
3. It repeats until the task is done.

A **skill** is a folder with a `SKILL.md` file containing instructions for one kind of task. The model does not carry skills inside it. It sees only a short catalog (name and description) and can ask the harness to load a skill's full text through a tool, at the moment it is needed.

So the model does not "learn" a skill. It reads one, on demand, into its context.

## Five ideas, in order

### 1. The model is stateless

Every call starts from nothing. The harness resends the whole conversation each time. Whatever is not in that message list does not exist for the model.

This is why context management matters: the message list is the model's only memory, and it has a size limit.

### 2. A tool call is just text

The model is told, through its chat template, which tools exist and what arguments they take. When it wants one, it writes a structured piece of text such as:

```json
{"name": "load_skill", "arguments": {"name": "python-review"}}
```

The server (llama.cpp) tries to recognise that text and turn it into a structured `tool_calls` field. Your code then does the real work. The model never touches your disk. It only asks.

### 3. Skills are files, and the catalog is the index

```text
skills/
  code-review/SKILL.md
  python-review/SKILL.md
  security-review/SKILL.md  +  fixes.md
```

Each `SKILL.md` starts with a name and description:

```markdown
---
name: python-review
description: Python-specific pitfalls. Use when any file ends in .py.
---
# Python review
Look for: mutable default arguments, bare except, open() without with ...
```

Only the name and description go into the prompt. This is **progressive disclosure**, in three levels:

| Level | What | When it enters the context |
|---|---|---|
| 1 | name and description | always, at the start (about 280 characters for three skills here) |
| 2 | the `SKILL.md` body | only when the model calls `load_skill` |
| 3 | extra files such as `fixes.md` | only if the body points to them and the model asks |

The description is the trigger. The model matches it against the task and the file list. If the description is vague, the skill will not be chosen.

### 4. The harness decides, the model only asks

| The model | The harness |
|---|---|
| reads the catalog and the task | builds the prompt and the catalog |
| decides which tool to call | runs the tool, or refuses |
| writes arguments | validates them against a schema |
| says "I'm done" | checks whether that is true |
| writes findings | verifies each against the real file |

Everything you want to be reliable belongs in the right-hand column. A small model's promises are not enough.

### 5. Context engineering is editing the message list

| Technique | What it does here |
|---|---|
| Progressive disclosure | skill text enters only when asked |
| Paged reads | a file is read 120 lines at a time, so one call cannot flood the window |
| Compaction | when over budget, old file dumps are replaced by a one-line stub |
| Findings kept outside the messages | they survive when file text is removed |
| Cleaning the history | silent replies and old nudges are deleted so the model does not copy them |
| Errors as text | a failed tool call returns a message the model can act on |
| Report built by code | no tokens spent and nothing made up |

## One real run, step by step

This is from an actual run on `sample/app.py`, shortened.

| Step | What happened |
|---|---|
| 1 | the model sees the catalog and the file list. It calls `load_skill("python-review")` |
| 2 | it calls `read_file("app.py")`. The harness answers with an error: **load all skills first** |
| 3 and 4 | it loads `code-review` and `security-review` |
| 5 | it reads the file: 17 numbered lines |
| 6 and on | it calls `add_finding` with a line number and the quoted line. The harness checks the quote against the real file before saving |
| last | `finish`. The harness checks every file was read, then builds the report |

You can see each of these as `.review_trace/step_N.json`: the exact messages sent and the exact reply.

## A useful measurement

At step 1 our own estimate of the prompt was about 200 tokens. The server counted about 620 to 660. The difference, roughly 400 tokens, is the tool schemas and chat template that the server adds. Tools cost context too.

## What counts as "learning" here

- The model's **weights never change**. Nothing is trained or stored in the model.
- What changes is the **context**: after `load_skill`, the skill text sits in the conversation, so the next reply can use it.
- The knowledge disappears when the conversation ends, and is reloaded in the next run only if the model asks for it again.

If you say "the model learned the skill", say "the model read the skill into its context".

## Questions people ask

**Why not paste all the skills into the prompt?**
You can, with three tiny skills. With hundreds of skills it would not fit, would cost tokens on every call and would bury the relevant instructions. The catalog plus loading keeps each call small.

**How does the model choose?**
By matching descriptions against the task. That is why descriptions are written as "Use when ...". A clear trigger gets picked, a vague one does not.

**Can it choose wrongly?**
Yes. In our runs the small model sometimes loaded only one skill. We added a rule in code: reading is refused until all skills are loaded. Whether skills should be forced or left to the model is a design choice with a trade-off: forcing is reliable, leaving it free shows the model's own judgement.

**Why did we need so much code around the model?**
Because a 7B quantized model on CPU is unreliable at details: tool-call format, quoting the right line, knowing when to stop. Each safeguard in the code came from a failure we saw in a trace. The story is in [`JOURNEY.md`](JOURNEY.md).

**Would a bigger model remove the problems?**
Probably many of them, but this project has not tested that. Larger models are generally more reliable at tool-call format and at following a checklist item by item. The harness safeguards would still be useful: schema validation, evidence checks, stop conditions and step limits are standard in real agents, because even strong models occasionally break a rule.

## A five-minute demo script

1. Show `skills/python-review/SKILL.md` and say: "this is the whole skill. A text file."
2. Show the system prompt in `.review_trace/step_01.json`: "the model only sees these three lines".
3. Show the first `tool_calls` entry: "it decided to load a skill from the description alone".
4. Show the next step's `messages`: "now the skill text is in its context".
5. Show an error returned by `add_finding` and the following step: "the harness checked the claim against the file and the model corrected itself".
6. Show `review_report.md` and `tests/score.py` output: "and here is how well a small model did".
