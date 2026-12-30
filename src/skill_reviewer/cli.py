import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from types import SimpleNamespace
from openai import APIConnectionError, APIStatusError
from .providers import get_provider

from . import report, tools
from .agents import build_graph, initial_state
from .context import TokenCounter
from .skills import discover
from .tools import MAX_BYTES, Toolbox, scan_files

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


def main() -> None:
    p = argparse.ArgumentParser(description="Review the code in a folder (or one file) with an LLM")
    p.add_argument("path", nargs="?", default=".", help="folder or file to review")
    p.add_argument("--server", default="http://127.0.0.1:8080")
    p.add_argument("--budget", type=int, default=6000, help="message tokens before compaction")
    p.add_argument("--max-steps", type=int, default=400, help="model calls for the whole run")
    p.add_argument("--steps-per-file", type=int, default=12, help="model calls allowed per file")
    p.add_argument("--max-tokens", type=int, default=800, help="max tokens of one model reply")
    p.add_argument("--ignore", action="append", default=[], metavar="GLOB",
                   help="skip files matching this pattern, e.g. 'tests/*' (repeatable)")
    p.add_argument("--max-file-kb", type=int, default=MAX_BYTES // 1024)
    p.add_argument("--max-files", type=int, help="review only the first N files")
    p.add_argument("--out", help="folder for the report and traces (default: the reviewed folder)")
    p.add_argument("--temperature", type=float, default=0.1, help="sampling temperature (Nanbeige card: 0.6)")
    p.add_argument("--per-page", action="store_true", help="ask for findings after each page")
    p.add_argument("--provider", choices=("local", "gemini"), default="local")
    p.add_argument("--model", help="model name (required for Gemini)")
    p.add_argument("--max-requests", type=int, help="model request cap (Gemini default: 60)")
    p.add_argument("--preload-skills", action="store_true", help="preload matching language skills")
    p.add_argument("--min-interval", type=float, default=0, metavar="SECONDS", help="minimum gap between model requests")
    args = p.parse_args()
    if not 0 <= args.min_interval < float("inf"):
        p.error("--min-interval must be finite and non-negative")
    remote = args.provider == "gemini"
    if remote and not (args.model or "").strip():
        p.error("--model is required for Gemini")
    if remote and args.max_requests is None:
        args.max_requests = 60
    if args.max_requests is not None and args.max_requests < 1:
        p.error("--max-requests must be positive")
    client, default_model, params = get_provider(args.provider, args.server)
    model = args.model or default_model
    tools.PER_PAGE = args.per_page

    target = Path(args.path)
    if not target.exists():
        sys.exit(f"Not found: {target}")
    root, files, skipped = scan_files(target, args.ignore, args.max_file_kb * 1024)
    if args.max_files:
        for extra in files[args.max_files:]:
            skipped[extra] = f"over --max-files {args.max_files}"
        files = files[: args.max_files]
    if not files:
        why = "".join(f"\n  {f}: {r}" for f, r in skipped.items())
        sys.exit(f"No reviewable code files in {root}.{why}")

    skills = discover(SKILLS_DIR)
    print(f"Reviewing {len(files)} file(s) in {root}  ({len(skipped)} skipped)\n"
          f"Skills: {', '.join(n for n, s in skills.items() if not s.always)}"
          f"  (system skill: {', '.join(n for n, s in skills.items() if s.always) or 'none'})")

    out_dir = Path(args.out) if args.out else root
    out_dir.mkdir(parents=True, exist_ok=True)
    trace_dir = out_dir / ".review_trace"
    shutil.rmtree(trace_dir, ignore_errors=True)
    trace_dir.mkdir()

    counter = SimpleNamespace(count=lambda messages: len(str(messages)) // 4) if remote else TokenCounter(args.server)
    graph = build_graph(client, Toolbox(root, skills), skills, counter, trace_dir,
                        args.budget, min(args.max_steps, args.max_requests or args.max_steps), args.steps_per_file,
                        model=model, request_params=params,
                        preload_skills=args.preload_skills, min_interval=args.min_interval,
                        max_tokens=args.max_tokens, temperature=args.temperature)

    state, error, started = initial_state(files), "", time.time()
    try:
        # stream the state so a crash or Ctrl+C still leaves a partial report
        limit = args.max_steps * 4 + len(files) * 4 + 50
        for state in graph.stream(state, {"recursion_limit": limit}, stream_mode="values"):
            pass
    except APIConnectionError:
        error = "cannot reach Gemini" if remote else f"cannot reach llama-server at {args.server}"
    except APIStatusError as e:
        error = f"server error: {e.message}"
    except KeyboardInterrupt:
        error = "stopped by the user"

    if not error and args.max_requests and state["step"] >= args.max_requests:
        if any("total step limit" in s for s in state["status"].values()):
            error = f"max-requests reached ({args.max_requests})"
    if state["unit_result"] == "stopped: rate limit":
        error = state["unit_result"]
    state["preload_skills"] = args.preload_skills
    state["provider"] = args.provider
    if state["model_name"] == "unknown":
        state["model_name"] = model
    path = out_dir / "review_report.md"
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).resolve().parent,
            stderr=subprocess.DEVNULL, text=True, timeout=3,
        ).strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        commit = "unknown"
    state = dict(state, per_page=args.per_page, steps_per_file=args.steps_per_file,
                 commit=commit, temperature=args.temperature, max_tokens=args.max_tokens)
    data = report.write(path, root, files, skipped, state, time.time() - started, error)
    counts = {s: sum(1 for f in data["findings"] if f["severity"] == s) for s in report.SEVERITIES}
    reviewed = sum(1 for f in data["files"] if f["status"].startswith("reviewed"))
    print(f"\n{len(data['findings'])} finding(s) ({counts['high']} high, {counts['medium']} medium, "
          f"{counts['low']} low) in {reviewed}/{len(files)} file(s) reviewed."
          + (f"\nStopped early: {error}" if error else "")
          + f"\nReport:  {path}\nData:    {path.with_suffix('.json')}\nTraces:  {trace_dir}")
    if error and "cannot reach" in error:
        sys.exit(1)