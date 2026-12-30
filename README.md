# skill-reviewer

**A small, readable code-review agent that shows how a harness controls what a model sees: skills loaded on demand, evidence checked by code, and loops stopped by guards. Built with LangGraph, llama.cpp and small quantized models, with an optional hosted model (Gemini).**

![python](https://img.shields.io/badge/python-3.11%2B-blue)
![langgraph](https://img.shields.io/badge/orchestration-LangGraph-informational)
![llama.cpp](https://img.shields.io/badge/inference-llama.cpp-informational)
![models](https://img.shields.io/badge/models-local%20%2B%20optional%20Gemini-lightgrey)

The agent reviews source code in a file or folder and writes a Markdown report. The review itself is not the point. The point is to make the machinery visible: how a model learns that a skill exists, decides to load it, and how the harness around the model controls what ends up in its context and what ends up in the report.

Plain Python, no agent framework hiding the loop. Every model call is saved to disk, so you can open the exact request and reply of any step.

**The idea behind it:** the harness is the product, the model is a plug-in. The harness guarantees that whatever model you plug in reports real lines and real code, never loops forever, and always ends with a report built by code. What the model *knows* (whether its explanation of a bug is right) depends on the model, and the harness cannot fix that.

---

## Why this project exists

Most explanations of "agent skills" stay abstract. This project answers a concrete question:

> How does a model use a skill library without having every skill pasted into its prompt?

1. Skills are **folders with a `SKILL.md` file**. They are not part of the model.
2. At the start, the model sees only a **catalog**: each skill's name and one-line description.
3. The model is given **tools** (`load_skill`, `read_file`, `add_finding`, `finish`).
4. When a task matches a description, the model **asks for the skill through a tool call**. The harness reads the file and adds its text to the conversation. (Optionally the harness preloads the language skill itself.)
5. On the next call the instructions are in context, so the model follows them.

Nothing is trained. A skill is knowledge placed into the context at the moment it is needed, and not before.

```mermaid
sequenceDiagram
    participant H as Harness (your code)
    participant M as Model (llama-server or Gemini)
    participant S as skills/ folder
    H->>M: system prompt, skill catalog, tool schemas, first page of the file
    M-->>H: tool call: load_skill("python-review")
    H->>S: read python-review/SKILL.md
    S-->>H: instructions text
    H->>M: tool result: the instructions
    M-->>H: tool call: read_file(next page)
    H->>M: tool result: numbered source lines
    M-->>H: tool call: add_finding(line, quote, issue, fix)
    H->>H: check the quote against the real file, snap the line, save outside the context
    M-->>H: tool call: finish()
    H->>H: next file, or write the report from saved findings
```

---

## How it works

```mermaid
flowchart LR
    S["start_file: fresh context, first page"] --> C["context: trim to budget"]
    C --> M["model: messages and tool schemas"]
    M -->|tool call| T["tools: validate and run"]
    M -->|no tool call| N["nudge: tell it the next step"]
    T -->|more work| C
    N --> C
    T -->|finish accepted| E["end_file: next file or report"]
    N -->|gave up| E
    E --> S
```

- **One file at a time, fresh context.** Findings are kept in the harness state, not in the model's context, so 3 files or 300 files cost the same per file.
- **Paged reading.** The first page of the file is in the first message. `read_file` returns later pages. `finish` is blocked until every line has been shown to the model.
- **Skills on demand.** The `system` skill (`always: true`) is in the system prompt. Every other skill is a name and a one-line description in a catalog, and its body is loaded with `load_skill`. Light `triggers` (for example `eval(`, `pickle`, `password`) add a "Recommended for this file" line. With `--preload-skills` the harness loads the language skill for the file type before the first model call.
- **Four tools:** `load_skill`, `read_file`, `add_finding`, `finish`. One finding is one `add_finding` call, and the result goes back to the model, so each finding costs one model request (some models send several calls in one reply).

### 1. The catalog (progressive disclosure)

```text
SKILLS (only names and descriptions are shown; call load_skill to get instructions):
- code-review: General checklist for reviewing source code in any language.
- python-review: Python-specific pitfalls. Use when any file ends in .py.
- security-review: Security checks. Use when code handles user input, SQL, shell commands, files or secrets.
...
```

The model sees a few lines about each skill at the start. The bodies are loaded only when needed. With a handful of skills the saving is small; the mechanism is what matters, because it scales to hundreds of skills where pasting everything would not fit.

The **description is the trigger.** If it is vague, the model will not pick the skill.

### 2. Tools are a contract

Each tool is a Pydantic class. One definition produces both the JSON schema the model reads and the validation of what the model sends back.

```python
class LoadSkill(BaseModel):
    """Load a skill's instructions before doing work it covers."""
    name: str
    file: str = Field("SKILL.md", description="The file to load, relative to the skill folder.")
```

The model never touches your disk. It only produces text asking for a tool. Your code decides what runs, and it can refuse: unknown files, bad arguments, files outside the allow-list.

### 3. The harness does the checking

A small model cannot be trusted to follow rules, so the rules live in code:

| Rule | What the harness does |
|---|---|
| A finding must quote the real source line | Finds the real line (snaps to within 5 lines, or returns the real lines as an error) and stores the real code. The quote must cover enough of the line to count. |
| Findings are stored outside the context | They stay in harness state for the whole run. |
| `finish` is refused while lines are unread | The model must see every page first. An empty review is questioned once. |
| Claim guard | A finding that says "syntax error" on a file that parses (`ast.parse`) is rejected; it stays in the JSON and a separate report section and is not counted. |
| Loop guards | Repeated identical failures, 6 tool errors in a row, 4 turns without a tool call, a per-file step limit, a total step limit and a request cap all end the file or run cleanly. |
| Recovery | Tool calls written as plain text, and a bare `finish`, are recovered. A server error skips the file instead of crashing. |
| The report is built by code | Not written by the model. |

The harness checks that the **line** is real. It does not check that the **claim** is true.

---

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and [llama.cpp](https://github.com/ggml-org/llama.cpp).

```powershell
winget install astral-sh.uv
winget install llama.cpp
uv sync
```

**1. Start a model server** (terminal 1). Example, 4 GB GPU, Nanbeige 3B:

```powershell
llama-server -m Nanbeige4.3-3B-Q4_K_M.gguf --jinja --reasoning off --reasoning-format deepseek --no-reasoning-preserve -ngl 99 -c 8192 -np 1 --temp 0.6 --top-p 0.95 --top-k 20 --host 127.0.0.1
```

`--jinja` is required: it renders the tool definitions through the model's chat template. Keep the server on localhost; do not use `--host 0.0.0.0` unless you mean to expose it. If the GPU runs out of memory, lower `-c` (8192 works on 4 GB, 10000 did not). CPU only: use `--device none`.

Any instruct model with a tool-calling chat template can work. Models tried: Nanbeige4.3-3B, Qwen2.5-Coder 3B and 7B, Qwen3.5-4B, MiniCPM5-2B.

**2. Review a folder or a file** (terminal 2):

```powershell
uv run review sample --out out --max-tokens 2048
uv run review sample6\grade_tools.py --out out6 --max-tokens 2048
```

The report is `out\review_report.md` (plus `review_report.json`). A partial report is written even if the run crashes or you press Ctrl+C.

**No model yet?** Run the harness against a scripted stand-in:

```powershell
uv run python tests\fake_server.py 8081
uv run review sample --server http://127.0.0.1:8081
```

The fake model has switches: `SILENT=name`, `STUBBORN=name`, `OFFBYONE=1`, `FAIL_AT=n`.

### Hosted model (Gemini)

Your code is sent to Google. Use test files, not private code. Set the key only in your own terminal window. It is read from the `GEMINI_API_KEY` environment variable and is never written to a trace or report:

```
set GEMINI_API_KEY=your_key_here
uv run review sample6 --provider gemini --model <model-name> --max-tokens 3000 --steps-per-file 30 --max-requests 30 --min-interval 5 --preload-skills --out outGemini
```

- Gemini 3 models return a "thought signature" with each tool call and require it back on the next turn. The harness keeps it. (Without it the API answers HTTP 400.)
- Gemini made one tool call per reply, so a file with many findings needs many requests. Use `--max-requests` as a cost cap and `--min-interval` to stay under rate limits.
- Quotas are per Google Cloud project and per model. Check your own limits.

### Options

Run `uv run review --help` for the exact list in your version.

| Option | Default | Meaning |
|---|---|---|
| `path` | | file or folder to review |
| `--provider` | `local` | `local` (llama-server) or `gemini` |
| `--model` | | model name (needed for `gemini`) |
| `--server` | local llama-server | server URL |
| `--budget` | 6000 | context budget (tokens) |
| `--max-steps` | 400 | model steps for the whole run |
| `--steps-per-file` | 12 | model steps for one file |
| `--max-requests` | | stop cleanly after this many model requests |
| `--min-interval` | 0 | wait at least this many seconds between requests |
| `--max-tokens` | 800 | reply limit per model call (use 2048 or more for several findings) |
| `--temperature` | 0.1 | sampling temperature (overrides the server's `--temp`) |
| `--preload-skills` | off | load the language skill before the first model call |
| `--per-page` | off | ask for findings after each page (lowered precision in tests) |
| `--ignore` | | glob to skip (repeatable) |
| `--max-file-kb` | | skip files larger than this |
| `--max-files` | | review at most this many files |
| `--out` | | output folder |

Skipped automatically: `node_modules`, `.git`, `.venv`, binaries, empty files, symlinks, huge files.

---

## Skills

Each skill is a folder in `skills/` with a `SKILL.md`:

```markdown
---
name: security-review
description: Look for security bugs.
applies-to: .py, .js
triggers: eval(, pickle, password
---
Body text the model reads after load_skill ...
```

| Key | Meaning |
|---|---|
| `name`, `description` | shown in the catalog |
| `applies-to` | file extensions the skill is offered for (empty = all) |
| `always` | `true` puts the body in the system prompt (only the `system` skill) |
| `triggers` | words that make the harness recommend the skill for a file |

Included: `system`, `code-review`, `reasoning`, `python-review`, `javascript-review`, `security-review` (with `fixes.md`). New skills need no Python changes.

## The report

Overview table, top (high severity) issues, a per-file table, findings with the real source lines around each one, rejected claims, files not reviewed (and why), and run details (provider, model, temperature, max-tokens, flags, steps, skills, duration, git commit). The model's own free-text summary is not used.

## Reading a trace

`.review_trace/` holds one JSON per model call. Print a summary with `uv run python show_trace.py <folder>`.

| Field | What it tells you |
|---|---|
| `request.messages` | everything the model saw in this step |
| `request.tools` | the schemas it was given |
| `response.choices[0].message.content` | what the model wrote |
| `...message.tool_calls` | the parsed tool call, or `null` if the server did not recognise one |
| `finish_reason` | `stop` is normal, `length` means it ran out of tokens |
| `usage` | prompt and output tokens |

When something looks wrong, compare two neighbouring step files. The difference is usually the answer.

## Tests

```powershell
uv run pytest -q
```

The tests need no model. They cover the pure parts: quote matching, line snapping, tool-call recovery, the claim guard, the report and the guards. Every bug found in a real run should become a test.

---

## Results so far (honest)

All numbers come from a handful of runs on files with **planted bugs** that I wrote (the `sample*` folders). Those files are also what the guards and skills were shaped around, so scores are probably better than they would be on unseen code. Single runs are noisy: one wrong claim moves precision by 7 to 17 points. Treat everything below as rough.

I score two things separately:
- **Location**: does a finding point at (within 1 line of) a planted bug?
- **Claim**: is the *explanation* correct? This is the number that matters.

On `sample6/grade_tools.py` (18 planted errors):

| Setup | Findings | Correct claims | Notes |
|---|---:|---:|---|
| Nanbeige4.3-3B, normal | 6 | 5 | one run |
| Nanbeige4.3-3B, per-page | 19 | 6 | precision fell from 83% to 32%; did not finish |
| Qwen3.5-4B, thinking, normal + syntax guard | 6 | 4 | one run |
| Gemini 3.5 Flash-Lite, preload, normal | 13 | 11 | one run; 2 wrong explanations |

What the runs support:
- The evidence guarantee held on every model: every reported line and quote was real.
- No loops or crashes in the audited runs; a report was always written.
- Explanation quality depends on the model. The same planted bug (`records = records + [record]`, really an `UnboundLocalError`) was explained wrongly by small local models in many runs and correctly by Gemini.
- Asking for findings after every page raised location hits but lowered claim precision. That is why `--per-page` is off by default.
- Thinking mode did not help in one test (same findings, about twice the time).
- Results vary from run to run. There is no supported ranking of the models.

### The pattern

A small model reliably finds problems that appear almost word for word in a skill checklist, and misses ones that need reasoning about what the code does. The skill text steers the result, and that is easy to test: add a checklist line and rerun.

## What went wrong on the way (and what it taught)

The first working version did not work with a real model. The story, with the trace evidence for each problem, is in [`docs/JOURNEY.md`](docs/JOURNEY.md) (written for the first version). Short version:

| Problem | Cause | Fix |
|---|---|---|
| Endless "nudging", tool calls never executed | the model wrote its calls as plain text instead of the format the server parses | fallback parser |
| Reply took 105 s and ended at the token limit | the model never emitted a clean end of text | stop list |
| Made-up findings, wrong line numbers | small model copies from the checklist instead of the code | findings must quote the real line, checked by code |
| A long file was only half reviewed | small models skim a big page | one file at a time, smaller pages, `finish` blocked until all lines are shown |
| Server 500 "failed to parse tool call arguments" | the reply was cut off by `max_tokens` | larger `--max-tokens`, skip the file instead of crashing |
| Gemini HTTP 400 on the second turn | the thought signature was dropped when the history was rebuilt | keep it on each tool call |
| A change made precision worse | per-page reporting pressure | made it a flag, default off |

The recurring lesson: **the harness wording and the history steer a small model more than the instructions do**, and every rule you care about should be enforced in code, not requested in a prompt. More detail on how it works is in [`docs/HOW_IT_WORKS.md`](docs/HOW_IT_WORKS.md).

---

## Honest limitations

- The harness validates lines, not claims, so a model can still say something false about a real line. Only one claim check exists (syntax claims against `ast.parse`).
- Small quantized models have limited tool-calling discipline and reasoning. They miss subtle bugs (`sort()` returning `None`, `is "text"`, float truncation) and invent APIs in their fixes. Treat fixes as hints.
- Severity is often too low.
- Results vary between runs; one score is one sample.
- Not tested yet: large real projects, prompt injection, an unseen held-out file.
- Only files with common source extensions are reviewed.

## Roadmap

- An unseen held-out test file, and 3 runs per setup, to measure run-to-run spread.
- More claim-grounding checks, one at a time (for example: a backticked name in the issue must exist in the file).
- Optional batched findings (several findings in one call) to cut API requests, behind a flag, tested on and off.
- Request timeout and retry for a hung server, and handling of files that disappear mid-run.
- A replay test that records real model replies once and replays them against new harness code.
- More skills (JavaScript, SQL) and skill-bundled scripts.

## Safety notes

- Traces and reports contain your source code. They are in `.gitignore` (`.review_trace/`, `review_report.md`, `review_report.json`, `out*/`); keep them out of git.
- Never commit an API key. The Gemini key is read from an environment variable only.
- A hosted model means your code goes to a third party. A local `llama-server` does not.
- The agent only reads files. It has no write, shell or network tools.
- Some test files contain fake secrets (for example a fake API key string) to test detection. Secret scanners may flag them; they are not real.

## Project layout

```text
skill-reviewer/
├── pyproject.toml
├── README.md
├── docs/
│   ├── HOW_IT_WORKS.md      explain the idea to someone else (first version)
│   └── JOURNEY.md           problems hit and how each was fixed (first version)
├── skills/                  system, code-review, reasoning, python-review,
│                            javascript-review, security-review
├── src/skill_reviewer/
│   ├── skills.py            catalog, lazy loading, triggers
│   ├── tools.py             Pydantic tools, line checks, file scan, tool-call recovery
│   ├── agents.py            the LangGraph loop (one file at a time)
│   ├── providers.py         local / gemini client setup
│   ├── context.py           token counting and budget
│   ├── report.py            Markdown and JSON report
│   └── cli.py               command line
├── tests/
│   ├── test_core.py         unit tests, no model needed
│   └── fake_server.py       scripted stand-in for llama-server
├── show_trace.py            print a trace folder
└── sample/ sample2 ...      test code with planted bugs
```

## License

Not chosen yet. Add a `LICENSE` file (for example MIT) before publishing.