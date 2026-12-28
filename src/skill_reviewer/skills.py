"""Skills: folders with a SKILL.md. This file is the whole 'skill system'.

Level 0: the "system" skill (always: true) -> its text is part of the system prompt, always there
Level 1: name + description of every other skill -> shown in the catalog (cheap)
Level 2: SKILL.md body -> enters context only when the model calls load_skill
Level 3: other files -> only if the body points to them and the model asks

Frontmatter keys (one line each):
  name:        skill name (required)
  description: when to use it (required)
  applies-to:  file extensions this skill is for, e.g. ".py" or ".js,.ts". Default: every file
  always:      true -> always loaded (the system skill); not shown in the catalog
"""
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Skill:
    name: str
    description: str
    folder: Path
    applies: list = field(default_factory=list)  # [] means every file
    always: bool = False
    triggers: list = field(default_factory=list)  # [] means never recommended

    def matches(self, path: str) -> bool:
        return not self.applies or Path(path).suffix.lower() in self.applies

    def read(self, file: str = "SKILL.md") -> str:
        path = (self.folder / file).resolve()
        if not path.is_relative_to(self.folder.resolve()) or not path.is_file():
            return f"ERROR: skill '{self.name}' has no file '{file}'"
        text = path.read_text(encoding="utf-8")
        if file == "SKILL.md":
            text = split_frontmatter(text)[1]
        return text.strip()


def split_frontmatter(text: str) -> tuple[dict, str]:
    """Parses simple one-line `key: value` frontmatter between --- lines."""
    parts = text.split("---", 2)
    if len(parts) < 3 or parts[0].strip():
        return {}, text
    meta = {}
    for line in parts[1].splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    return meta, parts[2]


def discover(skills_dir: Path) -> dict[str, Skill]:
    skills = {}
    for md in sorted(skills_dir.glob("*/SKILL.md")):
        meta, _ = split_frontmatter(md.read_text(encoding="utf-8"))
        if "name" not in meta or "description" not in meta:
            continue  # a skill without name and description is ignored
        applies = [e.strip().lower() for e in meta.get("applies-to", "").split(",") if e.strip()]
        triggers = [t.strip().lower() for t in meta.get("triggers", "").split(",") if t.strip()]
        skills[meta["name"]] = Skill(meta["name"], meta["description"], md.parent, applies,
                                     meta.get("always", "").lower() == "true", triggers)
    return skills


def system_text(skills: dict[str, Skill]) -> str:
    """The text of every always-on skill. It goes straight into the system prompt."""
    return "\n\n".join(s.read() for s in skills.values() if s.always)


def available(skills: dict[str, Skill], path: str) -> dict[str, Skill]:
    """The skills the model may load for this file: not always-on, and meant for this file type."""
    return {n: s for n, s in skills.items() if not s.always and s.matches(path)}


def catalog(skills: dict[str, Skill], path: str | None = None) -> str:
    shown = available(skills, path) if path else {n: s for n, s in skills.items() if not s.always}
    return "\n".join(f"- {s.name}: {s.description}" for s in shown.values())

def recommended(skills: dict[str, Skill], path: str, text: str) -> dict[str, str]:
    """{skill name: the trigger word found in the file}. The harness only suggests; the model decides."""
    low, found = text.lower(), {}
    for name, skill in available(skills, path).items():
        hit = next((t for t in skill.triggers if t in low), None)
        if hit:
            found[name] = hit
    return found