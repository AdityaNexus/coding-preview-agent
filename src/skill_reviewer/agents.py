"""The harness: a LangGraph loop  context -> model -> tools -> context ..."""
import json

from pathlib import Path
from typing import TypedDict

from langgraph.graph import END ,START , StateGraph
from .context import compact , TokenCounter
from .skills import Skill , discover , catlog
from .tools import SCHEMAS, Toolbox, extract_tool_call

MARK = "[harness] "

SYSTEM = """You are a code review agent. You work only through tools.

SKILLS (only names and descriptions are shown; call load_skill to get instructions):
{catalog}

How to work:
1. load_skill for EVERY skill listed above, before reading code.
2. read_file one file at a time.
3. add_finding for each real problem. Copy the exact line from read_file into `code`.
4. When every file is reviewed, call finish.
Reply with a tool call only. Never write explanations or lists.
Never invent line numbers or code you have not read."""


class State(TypedDict):
    messages: list
    findings: list
    skills_loaded: list
    reviewed: list
    read_upto: dict
    summary: str
    done: bool
    step: int
    stalls : int



def initial_state(files: list[str],skills : dict)->State:
    return State(
        messages = [
            {"role" : "system" , "content" : SYSTEM.format(catalog = catlog(skills))},
            {"role" : "user"  , "content" : "Review these files:\n" + "\n".join(files)},
        ],
        findings = [], skills_loaded = [], reviewed = [], read_upto = {}, summary = "", done = False, step = 0,stalls = 0,
    )

def build_graph(client , toolbox : Toolbox , counter : TokenCounter , trace_dir : Path ,
                budget : int , max_steps : int , log =print):
    def context_node(state : State):
        messages , dropped = compact(state["messages"],counter , budget)
        if dropped:
            log(f" context: compacted {dropped} tool outputs to save tokens")

        return {"messages" : messages}


    def model_node(state : State):
        step = state["step"] + 1
        request = {"model": "local", "messages": state["messages"], "tools": SCHEMAS,
                   "temperature": 0.1, "max_tokens": 3000,  
                   "stop": ["[END_OF_TEXT]", "<|im_end|>", "<|endoftext|>"]}
        
        log(f"\n[step {step}] sending {len(state['messages'])} messages, "
            f"`{counter.count(state['messages'])} tokens, (+token schemas)")

        response = client.chat.completions.create(**request)
        msg = response.choices[0].message
        reply = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            reply["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                "name": c.function.name, "arguments": c.function.arguments}}
                for c in msg.tool_calls]
        else:  # the model may have written the call as plain text
            found = extract_tool_call(reply["content"])
            if found:
                log("   server did not parse a tool call; recovered one from the text")
                reply["content"] = ""
                reply["tool_calls"] = [{"id": f"call_{step}", "type": "function", "function": {
                    "name": found[0], "arguments": json.dumps(found[1])}}]
        (trace_dir / f"step_{step}.json").write_text(json.dumps({"request": request, "response": response.model_dump()},
         indent=2, ensure_ascii=False), encoding="utf-8")
        if response.usage:
            log(f"   server counted: {response.usage.prompt_tokens} prompt, "
                f"{response.usage.completion_tokens} output tokens")
            return {"messages": state["messages"] + [reply], "step": step,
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
            working["messages"].append(
                {"role": "tool", "tool_call_id": call["id"], "content": result})
        return working
            
    def nudge_node(state: State):
        left = [f for f in toolbox.files if f not in state["reviewed"]]
        todo = toolbox.missing_skills(state)
        stalls = state["stalls"] + 1
        last = state["messages"][-1]
        log(f"   model said: {' '.join(last['content'].split())[:120]!r}")

        msgs = list(state["messages"])
        while msgs and (
                (msgs[-1]["role"] == "assistant" and not msgs[-1].get("tool_calls")
                and not msgs[-1]["content"].strip())
                or (msgs[-1]["role"] == "user" and msgs[-1]["content"].startswith(MARK))):
            msgs.pop()

        if stalls >= 4:
            log("   model keeps answering without a tool call -> giving up")
            return {"messages": msgs, "stalls": stalls}
        if stalls >= 2 and not todo and not left and state["findings"] and not last["content"].strip():
            log("   model has nothing more to add -> finishing")
            return {"messages": msgs, "stalls": stalls, "done": True,
                    "summary": "Review ended: the agent reported nothing further."}

        if msgs and msgs[-1]["role"] == "tool" and msgs[-1]["content"].startswith("ERROR"):
            text = (f"Your last tool call failed: {msgs[-1]['content'][:300]} "
                    "Fix it and call the tool again. Reply with the tool call only.")
        elif todo:
            text = ("You must call a tool. Next step: call load_skill for each of these skills: "
                    f"{', '.join(todo)}. Reply with the tool call only.")
        elif left:
            text = (f"You must call a tool. Next step: call read_file for: {', '.join(left)}. "
                    "Reply with the tool call only.")
        elif not state["findings"]:
            text = ("You have read the file. Call add_finding now for the most serious problem "
                    "you can see. Make one tool call only. No explanation, no list.")
        else:
            text = ("If there is another problem, call add_finding for it. "
                    "If there is none, call finish now.")
        log("   model answered without a tool call -> nudging")
        return {"messages": msgs + [{"role": "user", "content": MARK + text}], "stalls": stalls}

    def after_nudge(state: State):
        return END if state["done"] or state["stalls"] >= 4 else "context"


    def after_model(state : State):
        if state["messages"][-1].get("tool_calls"):
            return "tools"
        return "nudge" if state["step"] < max_steps else END

    def after_tools(state: State):
        return END if state["done"] or state["step"] >= max_steps else "context"


    graph = StateGraph(State)
    graph.add_node("context", context_node)
    graph.add_node("model" , model_node)
    graph.add_node("tools", tools_node)
    graph.add_node("nudge", nudge_node)
    graph.add_edge(START , "context")
    graph.add_edge("context", "model")
    graph.add_conditional_edges("model", after_model , ["tools", "nudge", END])
    graph.add_conditional_edges("tools", after_tools , ["context", END])
    graph.add_conditional_edges("nudge", after_nudge, ["context", END])
    return graph.compile()
    