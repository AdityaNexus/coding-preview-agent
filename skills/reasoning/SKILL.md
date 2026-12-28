---
name: reasoning
description: Questions to ask about loops, conditions and calculations to find logic bugs. Load when a file has logic.
---
# Finding logic bugs

For every function that has a loop, a condition or a calculation, ask yourself:
- What should this function do? (The name tells you.)
- What happens with an empty list, 0, None, one item, and a very large value?
- Loop: where does it start and stop? Does it reach the last item? Does a `return` or `break` end it after the first item?
- Condition: can it ever be false? Can it ever be true? Are `and` and `or` right?
- Each call: what does it return? Is the returned value used?
- Each number: can it be 0 or negative where the code divides or indexes?
- Each default value: is it evaluated once or on every call?

If a question has a bad answer, call add_finding for that exact line.