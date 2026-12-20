# skill-reviewer

**A small, readable agent that shows how an LLM discovers and loads "skills" on demand, built with LangGraph, llama.cpp and a quantized model running on CPU.**

![python](https://img.shields.io/badge/python-3.11%2B-blue)
![langgraph](https://img.shields.io/badge/orchestration-LangGraph-informational)
![llama.cpp](https://img.shields.io/badge/inference-llama.cpp-informational)
![hardware](https://img.shields.io/badge/hardware-CPU%20only-lightgrey)

The agent reviews the source code in a folder and writes a Markdown report. The review itself is not the point. The point is to make the machinery visible: how a model learns that a skill exists, decides to load it, and how the harness around the model controls what ends up in its context.

Everything is plain Python, about 500 lines, with no agent framework hiding the loop. Every model call is saved to disk, so you can open the exact request and reply of any step.

---

## Why this project exists

Most explanations of "agent skills" stay abstract. This project answers a concrete question:

> How does a model use a skill library without having every skill pasted into its prompt?

The answer, in short:

1. Skills are **folders with a `SKILL.md` file**. They are not part of the model.
2. At the start, the model sees only a **catalog**: each skill's name and one-line description.
3. The model is also given **tools** (`load_skill`, `read_file`, `add_finding`, `finish`).
4. When a task matches a description, the model **asks for the skill through a tool call**. The harness reads the file and appends its text to the conversation.
5. On the next call the instructions are in context, so the model follows them.

The model never learns anything permanently. Nothing is trained. A skill is knowledge placed into the context at the moment it is needed, and not before.

```mermaid
sequenceDiagram
    participant H as Harness (your code)
    participant M as Model (llama-server)
    participant S as skills/ folder
    H->>M: system prompt with catalog (names and descriptions only) and tool schemas
    M-->>H: tool call: load_skill("python-review")
    H->>S: read python-review/SKILL.md
    S-->>H: instructions text
    H->>M: tool result: the instructions
    M-->>H: tool call: read_file("app.py")
    H->>M: tool result: numbered source lines
    M-->>H: tool call: add_finding(...)
    H->>H: validate against the real file, save outside the context
    M-->>H: tool call: finish(...)
    H->>H: write the report from saved findings
```

---

## What you get

| Concept | Where to see it |
|---|---|
| Skill catalog and lazy loading | [`skills.py`](src/skill_reviewer/skills.py) |
| Tools defined once with Pydantic, converted to JSON schema, arguments validated | [`tools.py`](src/skill_reviewer/tools.py) |
| The agent loop as a LangGraph graph | [`agent.py`](src/skill_reviewer/agent.py) |
| Context budget and compaction | [`context.py`](src/skill_reviewer/context.py) |
| Trace of every model call (exact request and response) | `.review_trace/step_N.json` after a run |
| A fake server to test the harness without a model | [`tests/fake_server.py`](tests/fake_server.py) |
| A scorer that grades a report against a known answer key | [`tests/score.py`](tests/score.py) |

---

## How it works

### 1. The catalog (progressive disclosure)

```text
SKILLS (only names and descriptions are shown; call load_skill to get instructions):
- code-review: General checklist for reviewing source code in any language. Use for every review.
- python-review: Python-specific pitfalls. Use when any file ends in .py.
- security-review: Security checks. Use when code handles user input, SQL, shell commands, files or secrets.
```

This is all the model sees about skills at the start: three lines, 280 characters. The three skill bodies together are about 1,000 characters and are not in the prompt. With three tiny skills the saving is small. The mechanism is what matters, because it scales to hundreds of skills where pasting everything would not fit.

The **description is the trigger**. If it is vague, the model will not pick the skill. Try it: change a description to "Some tips" and watch it get ignored.

### 2. Tools are a contract

Each tool is a Pydantic class. One definition produces both the JSON schema the model reads and the validation of what the model sends back.

```python
class LoadSkill(BaseModel):
    """Load a skill's instructions before doing work it covers."""
    name: str
    file: str = Field("SKILL.md", description="The file to load, relative to the skill folder.")
```

The model never touches your disk. It only produces text asking for a tool. Your code decides what actually runs, and it can refuse: unknown files, bad arguments, files outside the allow-list.

### 3. The loop

```mermaid
flowchart LR
    A["context: trim to budget"] --> B["model: send messages and tool schemas"]
    B -->|tool call| C["tools: validate and run"]
    B -->|no tool call| D["nudge: tell it the next step"]
    C -->|more work| A
    C -->|finish accepted| E(["report"])
    D --> A
    D -->|gave up| E
```

The model has no memory. Every call re-sends the whole message list. "Context management" therefore means editing that list: what to keep, what to shrink and what never to put there.

### 4. The harness does the checking

A small model cannot be trusted to follow rules, so the rules live in code:

| Rule | Enforced in |
|---|---|
| All skills must be loaded before any code is read | `read_file` refuses until they are |
| A finding must quote the real source line, and the quote is checked against the file | `add_finding` |
| `finish` is refused while files are unread, and an empty review is questioned once | `finish` |
| Findings are stored outside the context, so they survive compaction | `state["findings"]` |
| The report is built by code from saved findings, not written by the model | `cli.py` |
| A model that goes silent or keeps answering without tool calls is stopped | `agent.py` nudge logic |

---

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and [llama.cpp](https://github.com/ggml-org/llama.cpp).

```powershell
winget install astral-sh.uv
winget install llama.cpp
```

**1. Get a model.** Any instruct model with a tool-calling chat template works. This project was developed with `Qwen2.5-Coder-7B-Instruct` and `Qwen2.5-Coder-3B-Instruct` (Q4_K_M) from the official `Qwen/...-GGUF` repositories. Split files such as `...-00001-of-00002.gguf` load by pointing at the first part, with both parts in the same folder.

**2. Start the server** (terminal 1):

```powershell
llama-server -m C:\models\qwen2.5-coder-7b-instruct-q4_k_m-00001-of-00002.gguf --jinja -c 8192 --device none
```

`--jinja` is required: it renders the tool definitions through the model's chat template.

**3. Run the agent** (terminal 2):

```powershell
uv sync
uv run review sample
```

**4. Score it** against a known answer key:

```powershell
uv run review sample2 --max-steps 60
uv run python tests\score.py sample2
```

| Option | Meaning |
|---|---|
| `--server URL` | llama-server address, default `http://127.0.0.1:8080` |
| `--budget N` | message tokens before old file reads are compacted |
| `--max-steps N` | stop after this many model calls |

**No model yet?** Run the harness against a scripted stand-in on another port:

```powershell
uv run python tests\fake_server.py 8081
uv run review sample --server http://127.0.0.1:8081
```

Output goes into the reviewed folder: `review_report.md` and `.review_trace/`.

---

## Reading a trace

Each `.review_trace/step_N.json` holds one model call.

| Field | What it tells you |
|---|---|
| `request.messages` | everything the model saw in this step |
| `request.tools` | the schemas it was given |
| `response.choices[0].message.content` | what the model wrote |
| `...message.tool_calls` | the parsed tool call, or `null` if the server did not recognise one |
| `finish_reason` | `stop` is normal, `length` means it ran out of tokens |
| `usage` and `timings` | prompt and output tokens, speed, how much of the prompt was served from cache |

When something looks wrong, compare two neighbouring step files. The difference is usually the answer.

---

## Results so far

Single runs on CPU with Qwen2.5-Coder-7B-Instruct Q4_K_M, temperature 0.1, llama.cpp build b11015. These are individual runs, not averages, and a 7B model varies from run to run.

| Folder | Planted bugs | Found | Notes |
|---|---|---|---|
| `sample/app.py` | 5 | 3 | found the hard-coded key, SQL injection and mutable default; missed the unclosed connection and divide by zero |
| `sample2/orders.py` | 7 | 4 | found both secrets, SQL injection and `open()` without `with`; mutable default reported on the wrong line; missed divide by zero and list changed while looping |
| `sample2/utils.py` | 5 | 4 exact, 1 off by one | found `eval`, `pickle.loads`, `shell=True` and `== None`; reported the bare `except` on the `pass` line |

**The pattern:** the model reliably finds problems that appear almost word for word in a skill checklist, and misses ones that need reasoning about what the code does. This is a real demonstration of how much the skill text steers the result, and it is easy to test: add a checklist line and rerun the score.

What worked end to end:

- The model selected and loaded skills from the catalog alone, using the tool interface.
- Findings were verified against the real file before being saved.
- Runs end cleanly, or give up cleanly, instead of looping.

---

## What went wrong on the way (and what it taught)

The first working version did not work with a real model. The full story, with the trace evidence for each problem, is in [`docs/JOURNEY.md`](docs/JOURNEY.md). The short version:

| Problem | Cause | Fix |
|---|---|---|
| Endless "nudging", tool calls never executed | the model wrote its calls as plain text in a code fence instead of the format the server parses | fallback parser, stop sequences |
| Reply took 105 s and ended at the token limit | the model never emitted a clean end-of-text and printed `[END_OF_TEXT]` until cut off | stop list: reply dropped to about 3 s |
| Made-up findings, wrong line numbers | small model copies from the checklist instead of the code | findings must quote the real line, checked by code |
| Only one skill loaded | the model skipped skills | tool refuses until all are loaded |
| Findings accepted but report empty | a bug in the findings store | complete function, checked via the saved counter |
| Silent replies in a loop | empty replies were saved to the history and then copied | clean the history, count stalls, stop after four |

The recurring lesson: **the harness wording and the history steer a small model more than the instructions do**, and every rule you care about should be enforced in code, not requested in a prompt.

More detail on how it works, written for explaining it to someone else, is in [`docs/HOW_IT_WORKS.md`](docs/HOW_IT_WORKS.md).

---

## Honest limitations

- These are small quantized models on CPU. A 7B Q4 model has limited tool-calling discipline, limited reasoning and slow speed (roughly 2 to 3 tokens per second here).
- Results vary between runs. Treat any single score as one sample.
- The review quality is only as good as the skill text. Bugs that need reasoning are often missed.
- Only files with common source extensions are reviewed, and the line-number check expects the model to quote one real line.
- The fallback parser exists because of how this model behaves with this server. A different model may not need it.
- Larger models (for example 14B to 32B coders) should handle tool-call format and checklists more reliably, but that has not been tested here.

---

## Roadmap

- Run the same benchmark with a larger model and compare scores.
- A batch tool that records all findings in one call, to cut steps.
- Drive the review one checklist item at a time instead of "review everything".
- A benchmark runner that repeats each run N times and prints average scores.
- More skills (JavaScript, SQL) to show that new skills need no Python changes.
- Skill-bundled scripts, not just text.

---

## Project layout

```text
skill-reviewer/
├── pyproject.toml
├── README.md
├── docs/
│   ├── HOW_IT_WORKS.md      explain the idea to someone else
│   └── JOURNEY.md           problems we hit and how each was fixed
├── skills/
│   ├── code-review/SKILL.md
│   ├── python-review/SKILL.md
│   └── security-review/     SKILL.md and fixes.md (a second-level file)
├── src/skill_reviewer/
│   ├── skills.py            catalog and lazy loading
│   ├── tools.py             Pydantic tools, implementations, fallback parser
│   ├── context.py           token counting and compaction
│   ├── agent.py             the LangGraph loop
│   └── cli.py               command line and report writer
├── sample/                  one small file with known bugs
├── sample2/                 two files, 12 planted bugs
└── tests/
    ├── fake_server.py       scripted stand-in for llama-server
    └── score.py             scores a report against the answer key
```

## License

Not chosen yet. Add a `LICENSE` file before publishing.
