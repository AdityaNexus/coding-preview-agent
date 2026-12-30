"""Builds the report from saved data. Code writes it, the model does not."""
import json
from datetime import datetime
from pathlib import Path

from .tools import read_lines

SEVERITIES = ["high", "medium", "low"]
LANG = {".py": "python", ".js": "javascript", ".ts": "typescript", ".jsx": "jsx", ".tsx": "tsx",
        ".java": "java", ".c": "c", ".cpp": "cpp", ".h": "c", ".go": "go", ".rs": "rust"}


def cell(text: str) -> str:
    return str(text).replace("|", "/").replace("\n", " ")


def context_block(root: Path, f: dict) -> str:
    """The real lines around the finding, read from the file (never typed by the model)."""
    try:
        lines = read_lines(root / f["path"])
    except OSError:
        return ""
    first, last = max(1, f["line"] - 1), min(len(lines), f["line"] + 1)
    rows = [f"{'>' if n == f['line'] else ' '} {n:4}| {lines[n - 1][:200]}".replace("```", "'''")
            for n in range(first, last + 1)]
    return "```" + LANG.get(Path(f["path"]).suffix.lower(), "") + "\n" + "\n".join(rows) + "\n```"


def build(root: Path, files: list, skipped: dict, state: dict, seconds: float, error: str = ""):
    """Returns (markdown, data). `data` is the same report as a dict, for tools and later tests."""
    order = {p: i for i, p in enumerate(files)}
    findings = sorted(state["findings"], key=lambda f: (order.get(f["path"], 0), f["line"]))
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITIES}
    status = {p: state["status"].get(p, "not reviewed") for p in files}
    reviewed = [p for p, s in status.items() if s.startswith("reviewed")]
    problems = {p: s for p, s in status.items() if not s.startswith("reviewed")}
    skill_use: dict = {}
    for names in state["skills_by_file"].values():
        for n in names:
            skill_use[n] = skill_use.get(n, 0) + 1
    per_file = {p: [f for f in findings if f["path"] == p] for p in files}

    out = ["# Code review report", ""]
    if problems or error:
        out += [f"**Incomplete:** {len(problems)} of {len(files)} file(s) were not fully reviewed. "
                "See 'Not reviewed or skipped' below." + (f" Run stopped: {error}" if error else ""), ""]
    out += ["## Overview", "",
            "| | |", "|---|---|",
            f"| Folder | `{root}` |",
            f"| Files reviewed | {len(reviewed)} of {len(files)} |",
            f"| Findings | {len(findings)} ({counts['high']} high, {counts['medium']} medium, "
            f"{counts['low']} low) |",
            f"| Skipped (not reviewable) | {len(skipped)} |", ""]

    out += ["## Top issues", ""]
    top = [f for f in findings if f["severity"] == "high"][:10]
    out += ([f"- `{f['path']}:{f['line']}` {f['issue']}" for f in top] if top
            else ["No high-severity issues found."]) + [""]

    out += ["## Files", "", "| File | Result | High | Medium | Low | Skills used |", "|---|---|---|---|---|---|"]
    for p in files:
        c = {s: sum(1 for f in per_file[p] if f["severity"] == s) for s in SEVERITIES}
        skills = ", ".join(state["skills_by_file"].get(p, [])) or "-"
        out.append(f"| `{p}` | {cell(status[p])} | {c['high']} | {c['medium']} | {c['low']} | {cell(skills)} |")
    out.append("")

    out += [f"## Findings ({len(findings)})", ""]
    if not findings:
        out += ["No findings.", ""]
    for p in files:
        if not per_file[p]:
            continue
        out += [f"### {p}", ""]
        for f in per_file[p]:
            out += [f"#### [{f['severity'].upper()}] {f['path']}:{f['line']}",
                    f"- **Issue:** {f['issue']}", f"- **Fix:** {f['fix']}", "",
                    context_block(root, f), ""]

    rejected = state.get("rejected", [])
    if rejected:
        out += ["## Rejected claims", ""]
        out += [f"- `{f['path']}:{f['line']}` {f['issue']} ({f['status']})" for f in rejected]
        out.append("")

    if problems or skipped:
        out += ["## Not reviewed or skipped", ""]
        out += [f"- `{p}`: {r}" for p, r in problems.items()]
        out += [f"- `{p}`: skipped, {r}" for p, r in skipped.items()]
        out.append("")

    out += ["## Run details", "",
            f"provider: {state.get('provider', 'local')}",
            f"git commit: {state.get('commit', 'unknown')}",
            f"model: {state.get('model_name', 'unknown')}",
            f"temperature: {state.get('temperature', 'unknown')}",
            f"max-tokens: {state.get('max_tokens', 'unknown')}",
            f"preload-skills: {'on' if state.get('preload_skills') else 'off'}",
            f"per-page: {'on' if state.get('per_page') else 'off'}",
            f"steps-per-file: {state.get('steps_per_file', 12)}",
            f"Model steps: {state['step']}",
            f"Skills used: {', '.join(sorted(skill_use)) or 'none'}",
            f"Duration: {seconds:.0f} s",
            f"Generated: {datetime.now():%Y-%m-%d %H:%M}", ""]
    if state.get("provider") == "gemini":
        out.insert(-1, f"thought-signature fallback used: {'yes' if state.get('signature_fallback') else 'no'}")
    md = "\n".join(out)

    data = {"root": str(root), "generated": datetime.now().isoformat(timespec="seconds"),
            "duration_seconds": round(seconds, 1), "model_steps": state["step"],
            "complete": not problems and not error, "error": error,
            "files": [{"path": p, "status": status[p], "skills": state["skills_by_file"].get(p, []),
                       "findings": len(per_file[p])} for p in files],
            "skipped": skipped, "findings": findings, "rejected": rejected}
    return md, data


def write(path: Path, root: Path, files: list, skipped: dict, state: dict, seconds: float, error: str = ""):
    md, data = build(root, files, skipped, state, seconds, error)
    path.write_text(md + "\n", encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data