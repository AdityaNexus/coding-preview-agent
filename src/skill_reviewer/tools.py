"""Tools: the JSON schemas the model sees, and the Python that really runs.

The model never touches your disk. It only produces text asking for a tool;
this file decides what actually happens.
"""
import ast
import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from .skills import available

SKIP_DIRS = {"node_modules", "__pycache__", "venv", "env", "dist", "build", "target", "site-packages"}
CODE_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".go", ".rs"}
MAX_BYTES = 200_000   # bigger files are skipped (and listed in the report)
PER_PAGE = False
PAGE = 40            # max lines per page
PAGE_CHARS = 6000     # max characters per page (about 1500-2000 tokens): a hard limit on context growth
MAX_SHOWN = 240       # long lines are cut when shown to the model
SNAP = 5              # a quoted line this close to the claimed number is accepted at its real line


# ---------- tool definitions (Pydantic: one class = schema + validation) ----------

class LoadSkill(BaseModel):
    """Load a skill's instructions before reviewing the file."""
    name: str
    file: str = Field("SKILL.md", description="optional extra file in the skill")


class ReadFile(BaseModel):
    """Read more numbered lines of the file you are reviewing."""
    path: str = Field("", description="leave empty: it is always the current file")
    start_line: int = Field(1, ge=1)


class AddFinding(BaseModel):
    """Record ONE problem in the current file. Saved outside your context."""
    path: str = Field("", description="leave empty: it is always the current file")
    line: int = Field(description="the line with the mistake itself, not the def or class line above it")
    severity: Literal["high", "medium", "low"]
    issue: str = Field(description="one short sentence, under 15 words")
    fix: str = Field(description="one short sentence, under 15 words")
    code: str = Field(description="The exact source line with the mistake, copied from the file, without its line number")

    @field_validator("severity", mode="before")
    @classmethod
    def _lower(cls, v):  # accept "High" and "HIGH" too
        return v.strip().lower() if isinstance(v, str) else v


class Finish(BaseModel):
    """Call when the current file is fully reviewed. Takes no arguments."""

# The only list to edit when you add a tool.
TOOLS: dict[str, type[BaseModel]] = {
    "load_skill": LoadSkill, "read_file": ReadFile, "add_finding": AddFinding, "finish": Finish,
}


def _clean(node, defs):
    """Inline $ref nested models and drop auto-added titles (they only cost tokens)."""
    if isinstance(node, dict):
        if "$ref" in node:
            return _clean(defs[node["$ref"].split("/")[-1]], defs)
        return {k: _clean(v, defs) for k, v in node.items()
                if k != "$defs" and not (k == "title" and isinstance(v, str))}
    if isinstance(node, list):
        return [_clean(v, defs) for v in node]
    return node


def to_schema(name: str, model: type[BaseModel]) -> dict:
    """Pydantic model -> the JSON tool format the LLM needs."""
    raw = model.model_json_schema()
    description = raw.pop("description", "")
    params = _clean(raw, raw.get("$defs", {}))
    return {"type": "function", "function": {
        "name": name, "description": description, "parameters": params}}


SCHEMAS = [to_schema(name, model) for name, model in TOOLS.items()]


def code_matches(code: str, actual: str) -> bool:
    """The FIRST line of `code` must be the real line. Tolerates a copied '  3| ' prefix."""
    norm = lambda t: " ".join(t.split())
    for part in code.splitlines():
        part = norm(re.sub(r"^\s*\d+\s*\|\s?", "", part))
        if part:
            real = norm(actual)
            return part in real and len(part) * 5 >= len(real) * 3
    return False


def locate_lines(lines: list[str], code: str, claimed: int) -> list[int]:
    """Real line numbers whose text matches the quoted code, nearest to `claimed` first."""
    hits = [n for n, text in enumerate(lines, 1) if code_matches(code, text)]
    return sorted(hits, key=lambda n: abs(n - claimed))


def extract_tool_call(text: str):
    """Fallback for small models that write the call as text instead of a real tool call.

    Finds the first JSON object like {"name": ..., "arguments": {...}} anywhere in the text
    (works inside ```json fences or <tool_call> tags). Returns (name, args) or None.
    """
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[i:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("name"), str) and obj["name"] in TOOLS:
            args = obj.get("arguments", obj.get("parameters", {}))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    return None
            if isinstance(args, dict):
                return obj["name"], args
    name = text.strip(" \t\r\n\v\f'\"`[](){}<>").lower()
    if name in TOOLS and not any(field.is_required() for field in TOOLS[name].model_fields.values()):
        return name, {}
    return None


# ---------- files ----------

def read_lines(path: Path) -> list[str]:
    """Lines as an editor counts them. (str.splitlines() would also split on form feeds etc.)"""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def scan_files(target: Path, ignore=(), max_bytes: int = MAX_BYTES):
    """Find the code to review. Returns (root, files, skipped).

    files:   relative paths (posix style), sorted, so every run sees the same order
    skipped: {path: reason} for code files we deliberately did not take (shown in the report)
    """
    target = target.resolve()
    root = target.parent if target.is_file() else target
    files, skipped = [], {}
    candidates = []
    if target.is_file():
        candidates = [target]
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                                 and not (Path(dirpath) / d).is_symlink())
            candidates += [Path(dirpath) / n for n in sorted(filenames)]
    for p in candidates:
        if p.suffix.lower() not in CODE_EXT:
            continue
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            skipped[rel] = "symbolic link"
        elif any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(p.name, g) for g in ignore):
            skipped[rel] = "ignored by --ignore"
        else:
            reason = skip_reason(p, max_bytes)
            if reason:
                skipped[rel] = reason
            else:
                files.append(rel)
    return root, files, skipped


def skip_reason(p: Path, max_bytes: int):
    """Why this code file should not be reviewed, or None."""
    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            head = f.read(4096)
    except OSError as e:
        return f"cannot read ({e.strerror})"
    if size == 0:
        return "empty file"
    if size > max_bytes:
        return f"too large ({size // 1024} KB, limit {max_bytes // 1024} KB)"
    if b"\0" in head:
        return "binary file"
    if p.name.endswith((".min.js", ".min.css")) or any(len(x) > 1000 for x in head.split(b"\n")):
        return "looks minified"
    marker = head[:500].lower()
    if b"auto-generated" in marker or b"do not edit" in marker or b"@generated" in marker:
        return "generated file"
    return None


def list_source_files(root: Path) -> list[str]:
    return scan_files(root)[1]


def render_page(path: str, lines: list[str], start: int) -> tuple[str, int]:
    """One numbered page of a file, limited by lines AND characters. Returns (text, last line shown)."""
    shown, total = [], 0
    for n in range(start, min(len(lines), start + PAGE - 1) + 1):
        text = lines[n - 1]
        row = f"{n:4}| {text[:MAX_SHOWN]}{' ...[cut]' if len(text) > MAX_SHOWN else ''}"
        if shown and total + len(row) > PAGE_CHARS:
            break  # page is full; the next page starts at this line
        shown.append(row)
        total += len(row) + 1
    end = start + len(shown) - 1
    prompt = f"Report bugs in lines {start}-{end} now with add_finding."
    if not PER_PAGE:
        note = ("[end of file]" if end >= len(lines) else
                f"[{len(lines) - end} more lines: call read_file with start_line={end + 1}]")
    elif end >= len(lines):
        note = f"[end of file] {prompt} When none remain and all pages are read, call finish."
    else:
        note = f"{prompt} When none remain, call read_file with start_line={end + 1}."
    return f"FILE {path} lines {start}-{end}\n" + "\n".join(shown) + f"\n{note}", end


# ---------- the tools that really run ----------

class Toolbox:
    """Each tool returns a string (what the model will see next).

    The harness reviews ONE file at a time. state["files"][state["index"]] is that file.
    """

    def __init__(self, root: Path, skills: dict):
        self.root, self.skills = root, skills

    def current(self, state) -> str:
        return state["files"][state["index"]]

    def lines(self, state) -> list[str]:
        return read_lines(self.root / self.current(state))

    def skill_names(self, state) -> str:
        return ", ".join(available(self.skills, self.current(state)))

    def run(self, name: str, args: dict, state: dict) -> str:
        result = self._run(name, args, state)
        if result.startswith("ERROR"):  # the same call failing again and again is a loop
            key = json.dumps([name] + [args.get(k) for k in ("path", "line", "name", "start_line")])
            state["fail_counts"][key] = state["fail_counts"].get(key, 0) + 1
            if state["fail_counts"][key] >= 3:
                result += (f" | This call has failed {state['fail_counts'][key]} times. Do not retry it. "
                           "Skip it and move on to another problem, or call finish.")
        return result

    def _run(self, name: str, args: dict, state: dict) -> str:
        model = TOOLS.get(name)
        if model is None:
            return f"ERROR: unknown tool '{name}'. Tools: {', '.join(TOOLS)}"
        try:
            parsed = model.model_validate(args)  # check types before running
            return getattr(self, f"tool_{name}")(state, **parsed.model_dump())
        except ValidationError as e:
            # Short errors go back to the model so it can correct itself.
            problems = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            return f"ERROR: bad arguments for {name}: {problems}"
        except OSError as e:
            return f"ERROR: {name} failed: {e}"

    def tool_load_skill(self, state, name, file):
        options = available(self.skills, self.current(state))
        if name not in options:
            return f"ERROR: no skill '{name}' for this file. Available: {', '.join(options)}"
        key = f"skill:{name}:{file}"
        if key in state["skills_loaded"]:
            return f"{key} is already loaded above. Do not load it again."
        body = self.skills[name].read(file)
        if not body.startswith("ERROR"):
            state["skills_loaded"].append(key)
        return body

    def tool_read_file(self, state, path, start_line):
        cur = self.current(state)
        if path and path != cur:
            return f"ERROR: you are reviewing {cur}. Only that file can be read now."
        lines = self.lines(state)
        if start_line > len(lines):
            return f"ERROR: {cur} has only {len(lines)} lines."
        text, end = render_page(cur, lines, start_line)
        if start_line <= state["read_upto"] + 1:  # only count coverage without gaps
            state["read_upto"] = max(state["read_upto"], end)
        return text

    def tool_add_finding(self, state, path, line, severity, issue, fix, code):
        cur = self.current(state)
        if not state["skills_loaded"]:
            return f"ERROR: load at least one skill first, then record findings. Skills: {self.skill_names(state)}"
        if path and path != cur:
            return f"ERROR: you are reviewing {cur}. Findings must be for that file."
        lines = self.lines(state)
        note = ""
        actual = lines[line - 1] if 1 <= line <= len(lines) else ""
        if not code_matches(code, actual):
            # Small models miscount lines. The quote is the evidence, so find it ourselves.
            hits = locate_lines(lines, code, line)
            if not hits:
                return (f"ERROR: the quoted code `{code.strip()[:80]}` is not in {cur}. "
                        "In `code`, copy exactly one line from the file, without the line number.")
            if len(hits) > 1 and abs(hits[0] - line) > SNAP:
                where = ", ".join(map(str, sorted(hits)[:6]))
                return (f"ERROR: `{code.strip()[:60]}` appears on lines {where}, not {line}. "
                        "Call add_finding again with the right line number.")
            note = f" (line number corrected from {line} to {hits[0]})"
            line = hits[0]
        if any(f["path"] == cur and f["line"] == line and f["issue"] == issue
               for group in (state["findings"], state.get("rejected", [])) for f in group):
            return f"ERROR: already recorded this issue at {cur}:{line}"
        finding = {"path": cur, "line": line, "severity": severity, "issue": issue,
                   "fix": fix, "code": lines[line - 1].strip()}
        if cur.lower().endswith(".py") and re.search(r"\bsyntax\b", issue, re.IGNORECASE):
            try:
                ast.parse("\n".join(lines), filename=cur)
            except Exception:
                pass  # A failed parse cannot disprove the claim.
            else:
                finding["status"] = "rejected: the file parses"
                state.setdefault("rejected", []).append(finding)
                return finding["status"]
        state["findings"].append(finding)
        return f"Saved finding #{len(state['findings'])}.{note}"

    def tool_finish(self, state):
        cur, lines = self.current(state), self.lines(state)
        if not state["skills_loaded"]:
            return f"ERROR: load at least one skill before finishing. Skills: {self.skill_names(state)}"
        seen = state["read_upto"]
        if seen < len(lines):  # the harness verifies; it does not trust "I'm done"
            return (f"ERROR: you have read lines 1-{seen} of {len(lines)}. "
                    f"Call read_file with start_line={seen + 1}.")
        mine = [f for f in state["findings"] if f["path"] == cur]
        if not mine and not state["challenged"] and len(lines) >= 8:
            state["challenged"] = True  # question an empty review once
            return ("You recorded 0 findings for this file. Check it once more against the skills "
                    "you loaded. Call add_finding for any real problem. "
                    "If the file is correct, call finish again.")
        state["file_done"], state["unit_result"] = True, "reviewed"
        return "File review complete."