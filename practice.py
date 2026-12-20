d = {"name" : "Example Skill", "description" : "An example skill for demonstration.",
      "class" : 12}
l = [f"{k} : {v}" for k , v in d.items()]
print(l)
value  = "\n".join(l)
print(value)

lines = "\n".join(f"{n:^4} | {l[n-1]}" for n in range(1 , len(l)+1))
print(lines)


print(__file__)