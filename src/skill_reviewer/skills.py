"""Skills: folders with a SKILL.md. This file is the whole 'skill system'.

Level 1: name + description  -> always in the system prompt (cheap)
Level 2: SKILL.md body       -> enters context only when the model calls load_skill
Level 3: other files         -> only if the body points to them and the model asks
"""


from dataclasses import dataclass
from pathlib import Path

@dataclass 
class Skill:
    name : str
    description : str
    folder : Path 


    def read(self , file : str = "SKILL.md")->str:
        path = (self.folder / file).resolve()
        if not path.is_relative_to(self.folder.resolve()) or not path.is_file():
            return f"ERROR: {path} is not a valid file in {self.folder}"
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

def discover(skill_dir : Path)->dict[str,Skill]:
    skills = {}
    for md in skill_dir.glob("*/SKILL.md"):
        meta , _ = split_frontmatter(md.read_text(encoding="utf-8"))
        if "name" in meta and "description" in meta:
            skills[meta["name"]] = Skill(meta["name"], meta["description"], md.parent)
    return skills

def catlog(skills : dict[str , Skill])->str:
    return "\n".join(f"{s.name}: {s.description}" for s in skills.values())