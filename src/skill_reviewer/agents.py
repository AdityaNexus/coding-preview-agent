"""The harness: a LangGraph loop that reviews ONE file at a time.

    start_file -> context -> model -> tools -> context -> model ... -> end_file -> start_file ...

Every file starts with a fresh, small context (system skill + that file). Findings are kept in
the state, outside the model's context. So the context never grows with the number of files:
1 file or 1000 files cost the same per file.
"""
import json
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from openai import APIConnectionError, APIStatusError

from .context import TokenCounter, compact
from .providers import LOCAL_PARAMS, error_details
from .skills import catalog, system_text
from .tools import SCHEMAS, Toolbox, extract_tool_call, render_page
from .skills import catalog, recommended, system_text

MARK = "[harness] "
ERR_STREAK_LIMIT = 6  # this many tool errors in a row: give up on the file


class State(TypedDict):
    files: list          # every file to review, in order
    index: int           # which file we are on
    messages: list       # the model's context: THIS file only
    signature_fallback: bool
    model_name: str
    rejected: list
    findings: list       # all findings, all files (outside the model's context)
    skills_loaded: list  # skills loaded for this file
    skills_by_file: dict
    read_upto: int       # last line of this file the model has seen
    status: dict         # path -> how its review ended
    summary: dict        # path -> the model's one-line summary
    file_done: bool      # this file is finished (or given up on)
    unit_result: str     # why it ended; "reviewed" or a reason
    step: int            # model calls in the whole run
    unit_step: int       # model calls for this file
    stalls: int          # replies without a tool call, in a row
    err_streak: int      # tool errors in a row
    fail_counts: dict    # how often each failing call was tried
    challenged: bool     # empty-review challenge already used for this file
    done: bool           # the whole run is over


def initial_state(files: list[str]) -> State:
    return State(model_name="unknown", files=files, index=0, messages=[], findings=[], rejected=[], skills_loaded=[],
                 skills_by_file={}, read_upto=0, status={}, summary={}, file_done=False,
                 unit_result="", step=0, unit_step=0, stalls=0, err_streak=0, fail_counts={},
                 challenged=False, done=False)


def build_graph(client, toolbox: Toolbox, skills: dict, counter: TokenCounter, trace_dir: Path,
                budget: int, max_steps: int, steps_per_file: int, max_tokens: int = 800, log=print,temperature: float = 0.1,
                model="local", request_params=None, preload_skills=False, min_interval=0):
    next_request = 0.0
    gemini = getattr(getattr(client, "base_url", None), "host", None) == "generativelanguage.googleapis.com"
    notes = {"hint": ""}  # message for the next nudge, set when the server rejects a reply
    system = {"role": "system", "content":
              "You are a code review agent. You work only through tools.\n\n" + system_text(skills)}

    def out_of_steps(state: State) -> bool:
        return state["unit_step"] >= steps_per_file or state["step"] >= max_steps

    def start_file_node(state: State):
        path = state["files"][state["index"]]
        lines = toolbox.lines(state)
        page, end = render_page(path, lines, 1)
        log(f"\n=== File {state['index'] + 1}/{len(state['files'])}: {path} ({len(lines)} lines) ===")
        rec = recommended(skills, path, "\n".join(lines))
        rec_line = ("Recommended for this file: "
                    + ", ".join(f"{n} (it uses `{t}`)" for n, t in rec.items()) + ".\n") if rec else ""
        task = (f"Review the file `{path}` ({len(lines)} lines).\n\n"
                f"Skills you can load for this file:\n{catalog(skills, path)}\n{rec_line}\n{page}")
        loaded = []
        prompt = system
        if preload_skills:
            content = system["content"]
            for name, skill in skills.items():
                if skill.always:
                    loaded.append(f"skill:{name}:SKILL.md")
                elif skill.applies and skill.matches(path):
                    body = toolbox.run("load_skill", {"name": name}, {**state, "skills_loaded": loaded})
                    if not body.startswith("ERROR"):
                        content += f"\n\nAlready loaded: {name}. Do not reload it.\n{body}"
            prompt = {"role": "system", "content": content}
        return {"messages": [prompt, {"role": "user", "content": task}], "skills_loaded": loaded,
                "read_upto": end, "file_done": False, "unit_result": "", "unit_step": 0,
                "stalls": 0, "err_streak": 0, "fail_counts": {}, "challenged": False}

    def context_node(state: State):
        messages, dropped = compact(state["messages"], counter, budget)
        if dropped:
            log(f"   context: compacted {dropped} old file read(s)")
        return {"messages": messages}

    def model_node(state: State):
        nonlocal next_request
        step, unit_step = state["step"] + 1, state["unit_step"] + 1
        request = {"model": model, "messages": state["messages"], "tools": SCHEMAS,
                   "temperature": temperature, "max_tokens": max_tokens,
                   **(LOCAL_PARAMS if request_params is None else request_params)}
        log(f"\n[step {step}] sending {len(state['messages'])} messages, "
            f"~{counter.count(state['messages'])} tokens (+ tool schemas)")
        for attempt in range(3):
            delay = next_request - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            next_request = time.monotonic() + min_interval
            try:
                response = client.chat.completions.create(**request)
                error = None
                break
            except (APIStatusError, APIConnectionError) as exc:
                http = getattr(exc, "response", None)
                error = error_details(http) if http is not None else getattr(exc.__cause__, "safe_error", None)
                if not error:
                    raise
                (trace_dir / f"step_{step:03}.json").write_text(json.dumps(
                    {"file": toolbox.current(state), "error": error}, indent=2), encoding="utf-8")
                if error["status_code"] != 429 or attempt == 2 or step >= max_steps or unit_step >= steps_per_file:
                    break
                raw = http.headers.get("Retry-After", "10").strip() if http is not None else "10"
                try:
                    if raw.replace(".", "", 1).isdigit():
                        wait = float(raw)
                    else:
                        wait = parsedate_to_datetime(raw).timestamp() - time.time()
                except (ValueError, TypeError, OverflowError, OSError):
                    wait = 10
                next_request = max(next_request, time.monotonic() + wait)
                step, unit_step = step + 1, unit_step + 1
                log(f"   HTTP 429: retry {attempt + 1}/2 at step {step}")
        if error:
            reason = f"server error {error['status_code']}: {error['message']}"
            if error["status_code"] == 429:
                notes.pop("retry_error", None)
                return {"step": step, "unit_step": unit_step, "file_done": True,
                        "unit_result": "stopped: rate limit", "done": True}
            if error["status_code"] == 500 and "tool call" in error["message"].lower():
                notes["retry_error"] = reason
                log("   server could not parse the tool call (probably cut off) -> asking again")
                notes["hint"] = ("Your last tool call was cut off or was not valid JSON. "
                                 "Call the tool again and keep `issue` and `fix` under 15 words.")
                return {"messages": state["messages"] + [{"role": "assistant", "content": ""}],
                        "step": step, "unit_step": unit_step}
            # e.g. the file page does not fit the context: skip this file, carry on with the next
            log(f"   {reason} -> skipping this file")
            return {"step": step, "unit_step": unit_step, "file_done": True,
                    "unit_result": f"skipped: {reason}"}
        msg = response.choices[0].message

        reply = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            reply["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                "name": c.function.name, "arguments": c.function.arguments}}
                for c in msg.tool_calls]
            for saved, original in zip(reply["tool_calls"], msg.tool_calls):
                if getattr(original, "extra_content", None) is not None:
                    saved["extra_content"] = original.extra_content
        else:  # the model may have written the call as plain text
            found = extract_tool_call(reply["content"])
            if found:
                log("   server did not parse a tool call; recovered one from the text")
                reply["content"] = ""
                reply["tool_calls"] = [{"id": f"call_{step}", "type": "function", "function": {
                    "name": found[0], "arguments": json.dumps(found[1])}}]

        fallback = state.get("signature_fallback", False)
        if gemini:
            for call in reply.get("tool_calls", []):
                extra = call.setdefault("extra_content", {})
                google = extra["google"] = extra.get("google") or {}
                if not google.get("thought_signature"):
                    google["thought_signature"] = "skip_thought_signature_validator"
                    fallback = True

        # The most useful file for learning: exactly what went in and came out.
        (trace_dir / f"step_{step:03}.json").write_text(json.dumps(
            {"file": state["files"][state["index"]], "request": request, "response": reply,
             "thinking": getattr(msg, "reasoning_content", None),
             "finish_reason": response.choices[0].finish_reason,
             "usage": response.usage.model_dump() if response.usage else None},
            indent=2, ensure_ascii=False), encoding="utf-8")
        if response.usage:
            log(f"   server counted: {response.usage.prompt_tokens} prompt, "
                f"{response.usage.completion_tokens} output tokens")
        return {"messages": state["messages"] + [reply], "step": step, "unit_step": unit_step,
                "signature_fallback": fallback,
                "model_name": getattr(response, "model", None) or state["model_name"],
                "stalls": 0 if reply.get("tool_calls") else state["stalls"]}

    def tools_node(state: State):
        working = {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in state.items()}
        for call in state["messages"][-1]["tool_calls"]:
            name, raw = call["function"]["name"], call["function"]["arguments"]
            try:
                args = json.loads(raw or "{}")
                result = (toolbox.run(name, args, working) if isinstance(args, dict)
                          else "ERROR: arguments must be a JSON object")
            except json.JSONDecodeError:
                result = "ERROR: arguments were not valid JSON. Try again."
            log(f"   tool: {name}({raw[:90]}) -> {result.splitlines()[0][:80] if result else ''}")
            working["err_streak"] = working["err_streak"] + 1 if result.startswith("ERROR") else 0
            working["messages"].append(
                {"role": "tool", "tool_call_id": call["id"], "content": result})
        if working["err_streak"] >= ERR_STREAK_LIMIT and not working["file_done"]:
            log(f"   {ERR_STREAK_LIMIT} tool errors in a row -> giving up on this file")
            working["file_done"], working["unit_result"] = True, "skipped: repeated tool errors"
        return working

    def nudge_node(state: State):
        path = state["files"][state["index"]]
        unread = state["read_upto"] < len(toolbox.lines(state))
        mine = [f for f in state["findings"] if f["path"] == path]
        stalls = state["stalls"] + 1
        last = state["messages"][-1]
        log(f"   model said: {' '.join(last['content'].split())[:120]!r}")

        # Remove silent replies and our earlier nudges so the model cannot copy the pattern.
        msgs = list(state["messages"])
        while msgs and (
                (msgs[-1]["role"] == "assistant" and not msgs[-1].get("tool_calls")
                 and not msgs[-1]["content"].strip())
                or (msgs[-1]["role"] == "user" and msgs[-1]["content"].startswith(MARK))):
            msgs.pop()

        if stalls >= 4:
            log("   model keeps answering without a tool call -> giving up on this file")
            return {"messages": msgs, "stalls": stalls, "file_done": True,
                    "unit_result": "skipped: the model kept answering without a tool call"}
        if stalls >= 2 and state["skills_loaded"] and not unread and not last["content"].strip():
            log("   model has nothing more to add -> finishing this file")
            return {"messages": msgs, "stalls": stalls, "file_done": True,
                    "unit_result": "incomplete: the model went silent after saving findings" if mine else
                    "reviewed (no findings; the model went silent)"}

        if msgs and msgs[-1]["role"] == "tool" and msgs[-1]["content"].startswith("ERROR"):
            text = (f"Your last tool call failed: {msgs[-1]['content'][:300]} "
                    "Fix it and call the tool again. Reply with the tool call only.")
        elif not state["skills_loaded"]:
            text = ("You must call a tool. Next step: call load_skill for the skills that fit this "
                    f"file: {toolbox.skill_names(state)}. Reply with the tool call only.")
        elif unread:
            text = (f"You must call a tool. Next step: call read_file with "
                    f"start_line={state['read_upto'] + 1}. Reply with the tool call only.")
        elif not mine:
            text = ("If this file has a real problem, call add_finding for it (one tool call, no "
                    "explanation). If the file is correct, call finish.")
        else:
            text = ("If there is another problem, call add_finding for it. "
                    "If there is none, call finish now.")
        if notes["hint"]:
            text = notes["hint"] + " " + text
            notes["hint"] = ""
        log("   model answered without a tool call -> nudging")
        return {"messages": msgs + [{"role": "user", "content": MARK + text}], "stalls": stalls}

    def end_file_node(state: State):
        path = state["files"][state["index"]]
        if state["unit_result"]:
            result = state["unit_result"]
        elif state["step"] >= max_steps:
            result = "not finished: total step limit reached"
        else:
            result = f"not finished: step limit for one file reached ({steps_per_file})"
        if retry_error := notes.pop("retry_error", None):
            result += f" (retry triggered by {retry_error})"
        status = {**state["status"], path: result}
        names = sorted({k.split(":")[1] for k in state["skills_loaded"]})
        used = {**state["skills_by_file"], path: names}
        index = state["index"] + 1
        out_of_total = state["step"] >= max_steps
        if state["done"]:
            for rest in state["files"][index:]:
                status[rest] = "not reviewed: rate limit"
        elif out_of_total:
            for rest in state["files"][index:]:
                status[rest] = "not reviewed: total step limit reached"
        n = sum(1 for f in state["findings"] if f["path"] == path)
        log(f"   -> {path}: {result}, {n} finding(s)")
        return {"status": status, "skills_by_file": used, "index": index,
                "done": state["done"] or index >= len(state["files"]) or out_of_total}

    def after_model(state: State):
        if state["file_done"]:
            return "end_file"
        if state["messages"][-1].get("tool_calls"):
            return "tools"
        return "end_file" if out_of_steps(state) else "nudge"

    def after_tools(state: State):
        return "end_file" if state["file_done"] or out_of_steps(state) else "context"

    def after_nudge(state: State):
        return "end_file" if state["file_done"] or out_of_steps(state) else "context"

    def after_end(state: State):
        return END if state["done"] else "start_file"

    graph = StateGraph(State)
    for name, fn in [("start_file", start_file_node), ("context", context_node),
                     ("model", model_node), ("tools", tools_node), ("nudge", nudge_node),
                     ("end_file", end_file_node)]:
        graph.add_node(name, fn)
    graph.add_edge(START, "start_file")
    graph.add_edge("start_file", "context")
    graph.add_edge("context", "model")
    graph.add_conditional_edges("model", after_model, ["tools", "nudge", "end_file"])
    graph.add_conditional_edges("tools", after_tools, ["context", "end_file"])
    graph.add_conditional_edges("nudge", after_nudge, ["context", "end_file"])
    graph.add_conditional_edges("end_file", after_end, ["start_file", END])
    return graph.compile()