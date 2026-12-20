# Journey: every problem we hit, and how it was fixed

This is a build log. Each entry has the same shape so you can learn the pattern:

- **Symptom:** what we saw.
- **Evidence:** where in the output or the trace it showed.
- **Cause:** model, server or harness.
- **Fix:** what changed.

Setup throughout: Qwen2.5-Coder (3B, then 7B, Q4_K_M) on CPU through `llama-server` with `--jinja`, llama.cpp build b11015, LangGraph for the loop.

The first draft worked on a scripted fake server. Real models exposed everything below.

---

## Stage 1: it would not even call a tool

### 1. Endless "model answered without a tool call -> nudging"

- **Symptom:** every step ended in the nudge. No tool ever ran.
- **Evidence:** the trace showed `"tool_calls": null` while `message.content` held `{"name": "load_skill", "arguments": {...}}` inside a markdown code fence. The prompt token count (617) was much higher than our estimate (199), proving the tool schemas had reached the model.
- **Cause:** model and server. The model wrote the correct JSON but wrapped it in a code fence instead of the `<tool_call>` tags the Qwen template expects, so the server left it as plain text. The harness only trusted the structured `tool_calls` field.
- **Fix:** `extract_tool_call()` in `tools.py` scans the text for a JSON object with a known tool name and converts it into a real tool call. Pydantic still validates the arguments afterwards.

### 2. A single reply took 105 seconds

- **Symptom:** one step took minutes on CPU.
- **Evidence:** `finish_reason: "length"`, `completion_tokens: 700`, `predicted_ms: 104873`. The text ended with `[END_OF_TEXT]` repeated dozens of times.
- **Cause:** model. It never produced a proper end token and printed the words instead until the token limit.
- **Fix:** a `stop` list (`[END_OF_TEXT]`, `<|im_end|>`, `<|endoftext|>`) in the request. The same step then took about 3 seconds.

### 3. The fallback existed in the code but never ran

- **Symptom:** same loop after adding the fallback.
- **Evidence:** the trace still showed the earlier assistant message as plain text with no `tool_calls`.
- **Cause:** harness (our own edit). The fallback block was indented inside `if msg.tool_calls:`, so it only ran when the server had already found a call. The trace format also showed the raw server reply, which proved the running file was a hand-edited version.
- **Fix:** put the fallback in the `else` branch, at the same level as the first check. Lesson: compare what the trace says with what the code should have produced.

### 4. Is the model or the server at fault?

We checked three things:

- The template in `/props` contained `<tools>` and `<tool_call>` (true, true), so the server was fine.
- The llama.cpp build was recent.
- A plain request with one tool and no harness at all still returned the call as text.

**Conclusion:** the behaviour belongs to the model. A fallback parser is the correct fix, not a workaround.

---

## Stage 2: it ran, but the report was wrong

### 5. Invented finding, wrong line numbers

- **Symptom:** the report listed a "bare except" at line 12. Line 12 was `conn = sqlite3.connect(db_path)`, and the file had no `except`. The real SQL injection (line 13) was dropped as a duplicate of line 12.
- **Cause:** model. It copied a checklist item from the skill text instead of the code, and gave the wrong line number.
- **Fix:** `add_finding` now requires a `code` field: the exact source line. The harness compares it with the real line and, if it does not match, replies with the real text of that line so the model can retry.

### 6. Only one skill loaded

- **Symptom:** the report said `Skills used: python-review`. Secrets and SQL checks never ran.
- **Cause:** model. It skipped skills despite the instruction.
- **Fix:** `read_file` refuses until every skill is loaded and says which ones are missing. The rule is in code instead of the prompt.

### 7. Report with zero findings and a cheerful summary

- **Symptom:** `Findings (0)` next to "some low severity issues were identified".
- **Cause:** the summary was the model's own text.
- **Fix:** the report now shows counts computed from saved findings, and labels the model's text "Agent note". An empty review is also questioned once before `finish` is accepted.

---

## Stage 3: the nudge loop, again and again

The nudge is the message the harness sends when the model replies without a tool call. Several runs failed because of how we worded it.

### 8. The nudge told the model it was finished

- **Evidence:** after reading the file the model replied with an empty message. Our nudge said "All files are reviewed. Call finish." and it did, with zero findings.
- **Cause:** harness wording.
- **Fix:** the nudge now says what is left to do.

### 9. The nudge produced an essay

- **Evidence:** 543 output tokens and 235 seconds. The essay listed three correct bugs with correct lines, then ended with "Please call `add_finding` for each finding."
- **Cause:** our nudge said "go through each checklist item, one by one", and the model did exactly that, in prose.
- **Fix:** "Make one tool call only. No explanation." plus a lower `max_tokens`. Earlier nudges that named the exact next tool and said "Reply with the tool call only" had worked each time.

### 10. "Saved finding #0" on every call

- **Evidence:** every result said `#0`, duplicates were never detected and the report had zero findings, although the quoted lines had passed the check.
- **Cause:** harness. A replacement snippet we handed over ended with `...` and the line that appends to the findings list was lost.
- **Fix:** the complete function. The counter climbing (`#1`, `#2`) is the quick sanity check. Lesson: never give partial functions with ellipses.

### 11. Ten silent replies in a row

- **Evidence:** log lines `model said: ''` repeated, one output token each time. Earlier, `add_finding` had been rejected twice with "does not match your code".
- **Cause, three parts:**
  1. The model's quote did not match (likely a copied `3|` line-number prefix, or two lines in one quote), and it never recovered.
  2. Our earlier "empty reply means done" rule required at least one saved finding, so it never fired.
  3. Every empty reply was saved to the history, so the model saw a conversation full of empty assistant turns and kept copying the pattern. The graph edge from `nudge` also always went back to `context`, so nothing could stop the loop.
- **Fix:**
  - a `stalls` counter in the state
  - the nudge deletes trailing silent replies and old nudges from the history
  - after 2 silent replies with findings saved, the review finishes; after 4 stalls it stops and writes an incomplete report
  - the nudge quotes the last tool error and says to fix it
  - the quote check ignores a copied `N|` prefix
  - `nudge` has a conditional edge to `END`

### 12. A multi-line quote smuggled in a wrong line number

- **Evidence:** the mutable default reported at line 20 (`return order`) instead of line 17.
- **Cause:** the first version of the lenient check accepted a quote if any of its lines matched, so a block that ended in the real line 20 passed.
- **Fix:** only the first non-empty line of the quote counts.

---

## Smaller decisions along the way

| Question | Decision |
|---|---|
| Use `tiktoken` to count tokens? | No. It uses OpenAI tokenizers. llama-server's `/tokenize` uses the loaded model's own tokenizer, so it is exact |
| Hand-write JSON schemas? | No. Pydantic classes give the schema and the validation from one definition |
| Port clash between the fake server and llama-server | the fake server takes a port argument; use 8081 |
| Model loads very slowly | normal for a 4 to 5 GB file on first load; check RAM and disk; a smaller model helps |
| Split GGUF files | point `-m` at `...-00001-of-00002.gguf`, both parts in the same folder |

---

## What the failures have in common

1. **Read the trace first.** Almost every diagnosis came from two fields: `message.content` against `message.tool_calls`, and `finish_reason`.
2. **Decide who is at fault before fixing:** model, server or harness. Plain requests without the harness separated the first two.
3. **The harness wording steers a small model.** One sentence in a nudge turned a stalled run into an empty finish, and another into an essay.
4. **The history is the model's behaviour.** What is saved into it, including empty replies, gets copied.
5. **Enforce rules in code.** Load-all-skills, quote-the-line and verify-before-finish work because the code refuses, not because the prompt asks.
6. **Measure.** The scoring script against a known answer key turned "it feels better" into a number.

## Debug checklist for a new run

1. Does `tool_calls` hold a parsed call, or is the JSON in `content`?
2. What is `finish_reason`? `length` means a runaway reply.
3. How many prompt tokens did the server count compared with the estimate?
4. Look for lines starting `ERROR:` with a case-sensitive search. A plain "error" search also matches the skill text.
5. Compare two neighbouring step files.
6. Check the count in "Saved finding #N" climbs.
