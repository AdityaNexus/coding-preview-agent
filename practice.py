d = {"name" : "Example Skill", "description" : "An example skill for demonstration.",
      "class" : 12}
l = [f"{k} : {v}" for k , v in d.items()]
print(l)
value  = "\n".join(l)
print(value)

lines = "\n".join(f"{n:^4} | {l[n-1]}" for n in range(1 , len(l)+1))
print(lines)


print(__file__)
from pathlib import Path
path  = Path("practice/kill.md")
print(path)
text = path.read_text(encoding="utf-8")
print(text)

splitt = text.splitlines('---')

print(splitt)