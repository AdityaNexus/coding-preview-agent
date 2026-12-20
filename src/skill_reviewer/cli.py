import argparse
import shutil
import sys
from pathlib import Path

import httpx
from openai import APIConnectionError, APIStatusError, OpenAI

from .agents import build_graph, initial_state
from .context import TokenCounter
from .skills import discover
from .tools import Toolbox, list_source_files

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


def write_report(path : Path , state : dict , files : list[str])->None:
    """The report is built by code from saved data, not typed by the model."""
    order = {"high" : 1 , "medium" : 2 , "low" : 3}
    findings = sorted(state["findings"], key=lambda f: (order.get(f["severity"], 3), f["path"], f["line"]))
    out = [f"# Code review report", ""]
    if not state["done"]:
        out += ["**Incomplete:** the agent stopped before finishing.", ""]
    out += [f"Files reviewed: {len(state['reviewed'])}/{len(files)}",
            f"Skills used: {', '.join(state['skills_loaded']) or 'none'}",
            f"Model steps: {state['step']}", ""]
    counts = {s: sum(f["severity"] == s for f in findings) for s in ("high", "medium", "low")}
    out += ["## Summary",
            f"{len(findings)} finding(s): {counts['high']} high, {counts['medium']} medium, {counts['low']} low.", ""]
    if state["summary"]:
        out += [f"Agent note: {state['summary']}", ""]
    out += [f"## Findings ({len(findings)})", ""]
    for f in findings:
        out += [f"### [{f['severity'].upper()}] {f['path']}:{f['line']}",
                f"- Issue: {f['issue']}", f"- Fix: {f['fix']}", ""]
    missed = [f for f in files if f not in state["reviewed"]]
    if missed:
        out += ["## Not reviewed", *[f"- {f}" for f in missed]]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")




def main()->None:
    p = argparse.ArgumentParser(description="Review the code in a directory with a local LLM")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--server", default="http://127.0.0.1:8080")
    p.add_argument("--budget", type=int, default=4000, help="message tokens before compaction")
    p.add_argument("--max-steps", type=int, default=30)
    args = p.parse_args()

    root = Path(args.path).resolve()
    skills = discover(SKILLS_DIR)
    files = list_source_files(root)
    if not files:
        sys.exit(f"No source files found in {root}")
    print(f"Reviewing {len(files)} file(s) in {root}\nSkills available: {', '.join(skills)}")

    trace_dir = root / ".review_trace"
    shutil.rmtree(trace_dir, ignore_errors=True)
    trace_dir.mkdir()
    client = OpenAI(base_url = args.server.rstrip("/") + "/v1",api_key = "local",
                    timeout = 6000 ,http_client = httpx.Client(trust_env = False))
    graph = build_graph(client, Toolbox(root, files, skills), TokenCounter(args.server), trace_dir,
                        args.budget, args.max_steps)
    state = initial_state(files, skills)
    try:
        # stream the state so a crash or Ctrl+C still leaves a partial report
        for state in graph.stream(state, {"recursion_limit": args.max_steps * 4 + 10},
                                  stream_mode="values"):
            pass
    except APIConnectionError:
        sys.exit(f"Cannot reach llama-server at {args.server}. Is it running?")
    except APIStatusError as e:
        print(f"\nServer error: {e.message}\nTry a lower --budget or a larger -c.")
    except KeyboardInterrupt:
        print("\nStopped.")

    report = root / "review_report.md"
    write_report(report, state, files)
    print(f"\nReport:  {report}\nTraces:  {trace_dir}")

