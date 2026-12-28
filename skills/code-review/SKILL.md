---
name: code-review
description: General checklist for finding bugs in source code in any language. Load for every file.
---
# Code review checklist

Check every function for:
1. Wrong conditions: `or` where `and` is needed, a check that is always true or always false.
2. Loops: off-by-one in ranges, `return` or `break` placed inside the loop by mistake, the last item skipped.
3. Empty or missing input: empty list, zero, None/null. Division by something that can be 0 or empty.
4. Values replaced by a default when they are valid but falsy (a fee of 0 becomes 5).
5. Shared state: a mutable default argument, a list or dict defined on the class and shared by every instance.
6. Default values computed once when the program starts (current time, random numbers).
7. A function used for its result when it returns nothing (`list.sort()` returns None).
8. Code after `return` that can never run.
9. Resources never closed: files, connections.
10. Errors swallowed or ignored.
11. Comparing floats with `==`.

Only report what can cause a real mistake. Style is not a finding.