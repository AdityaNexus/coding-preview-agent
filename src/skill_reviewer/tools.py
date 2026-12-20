"""Tools: the JSON schemas the model sees, and the Python that really runs.

The model never touches your disk. It only produces text asking for a tool;
this file decides what actually happens.
"""
import re
from pathlib import Path
import re
from typing import Literal 
import json
from pydantic import BaseModel , Field , ValidationError

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".review_trace"}
CODE_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".go", ".rs"}

PAGE = 120 

class LoadSkill(BaseModel):
    """Load a skill's instructions before doing work it covers."""
    name : str 
    file : str = Field("SKILL.md",description="The file to load, relative to the skill folder. Default is SKILL.md.")

class ReadFile(BaseModel):
    """Read numbered lines of source file , one page at a time"""
    path : str 
    start_line : int = Field(1 , ge = 1)


class AddFinding(BaseModel):
    """Record ONE problem. Saved outside your context."""
    path: str
    line: int = Field(ge=1)
    severity: Literal["high", "medium", "low"]
    issue: str
    fix: str
    code : str = Field(description="The exact source line at that line number, copied from read_file")



class Finish(BaseModel):
    """Call once every file has been read and reviewed."""
    summary: str

TOOLS : dict[str , type[BaseModel]] = {
    "load_skill": LoadSkill,
    "read_file": ReadFile,
    "add_finding": AddFinding,
    "finish": Finish
}


def to_schema(name : str , model : type[BaseModel])->dict:
    """Pydantic model -> the json ool format the LLM needs"""
    params = model.model_json_schema()

    description = params.pop("description", "")
    params.pop("title", None)
    for prop in params["properties"].values():
        prop.pop("title", None)
    return {"type": "function","function":{
        "name" : name , "description" : description , "parameters" : params}}



SCHEMAS = [to_schema(name , model) for name , model  in TOOLS.items()]

def code_matches(code: str, actual: str) -> bool:
    norm = lambda t: " ".join(t.split())
    for part in code.splitlines():
        part = norm(re.sub(r"^\s*\d+\s*\|\s?", "", part))
        if part:
            return part in norm(actual)
    return False

def extract_tool_call(text: str):
    """Fallback for small models that write the call as text instead of a real tool call."""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[i:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("name") in TOOLS:
            args = obj.get("arguments", obj.get("parameters", {}))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    return None
            if isinstance(args, dict):
                return obj["name"], args
    return None


def list_source_files(root : Path )->list[str]:
    files = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if (p.is_file()) and not p.is_symlink() and p.suffix in CODE_EXT and not any(part in SKIP_DIRS for part in rel.parts):

            files.append(rel.as_posix())
    return files


class Toolbox:
    """Each tool returns a string (what the model will see next)."""

    def __init__(self, root: Path , files :list[str] , skills : dict):
        self.root , self.files , self.skills = root , files , skills
        self.challenged = False

    def missing_skills(self, state) -> list[str]:
      return [n for n in self.skills if f"skill:{n}:SKILL.md" not in state["skills_loaded"]]
    
    def run(self, name: str, args: dict, state: dict) -> str:
        model = TOOLS.get(name)
        if model is None:
            return f"ERROR: unknown tool '{name}'"
        try:
            parsed = model.model_validate(args)  # check types before running
            return getattr(self, f"tool_{name}")(state, **parsed.model_dump())
        except ValidationError as e:
            # Short errors go back to the model so it can correct itself.
            problems = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            return f"ERROR: bad arguments for {name}: {problems}"
        except OSError as e:
            return f"ERROR: {name} failed: {e}"

    def tool_load_skill(self, state , name,file):
        if name not in self.skills:
            return f"ERROR: skill '{name}' not found. Available {', '.join(self.skills)}"

        key = f"skill:{name}:{file}"
        if key in state["skills_loaded"]:
            return f"Skill '{name}' already loaded."
        body = self.skills[name].read(file)
        if not body.startswith("ERROR"):
            state["skills_loaded"].append(key)
        return body


    def tool_read_file(self,state , path , start_line=1):
        missing = self.missing_skills(state)
        if missing:
            return f"ERROR: load these skills before reading code: {', '.join(missing)}"
        if path not in self.files:
            return f"ERROR: file '{path}' not found. Available {', '.join(self.files)}"

        lines = (self.root/path).read_text(encoding="utf-8",errors="replace").splitlines()
        start = start_line 
        end = min(start + PAGE - 1 , len(lines))
        body = "\n".join(f"{n:4}| {lines[n-1]}" for n in range(start , end+1))
        seen = state["read_upto"].get(path, 0)
        if start <=seen+1:
            state["read_upto"][path] = max(seen , end)
        if end>=len(lines):
            note = "[end of line]"
            if state["read_upto"].get(path, 0) >= len(lines) and path not in state["reviewed"]:
                state["reviewed"].append(path)
        else:
            note = f"[{len(lines) - end} more lines: call read_file with start_line={end + 1}]"
        return f"FILE {path} lines {start}-{end}\n{body}\n{note}"

    def tool_add_finding(self, state, path, line, severity, issue, fix, code):
        if path not in self.files:
            return f"ERROR: unknown file '{path}'"
        lines = (self.root / path).read_text(encoding="utf-8", errors="replace").splitlines()
        actual = lines[line - 1] if line <= len(lines) else ""
        if not code_matches(code, actual):
            return (f"ERROR: line {line} of {path} is `{actual.strip()}`, but you sent `{code.strip()[:80]}`. "
                    "In `code`, copy only that one line, without the line number.")
        
        if any(f["path"] == path and f["line"] == line for f in state["findings"]):
            return f"Already recorded a finding at {path}:{line}."
        state["findings"].append({"path": path, "line": line, "severity": severity,
                                "issue": issue, "fix": fix})
        return f"Saved finding #{len(state['findings'])}."

    def tool_finish(self, state, summary):
        left = [f for f in self.files if f not in state["reviewed"]]
        if left:  # the harness verifies; it does not trust "I'm done"
            return f"ERROR: not finished. Unreviewed files: {', '.join(left)}"
        if not state["findings"] and not self.challenged:
            self.challenged = True
            return ("You recorded 0 findings. Re-check the code against each checklist item. "
                    "Call add_finding for real problems. If there is truly nothing, call finish again.")
        state["summary"], state["done"] = summary, True
        return "Review complete."