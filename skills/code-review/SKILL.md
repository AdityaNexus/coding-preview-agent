---
name: code-review
description: General checklist for reviewing source code in any language. Use for every review.
---
# Code review

Check each file for:
1. Bugs: wrong condition, off-by-one, division by zero, unhandled empty input.
2. Error handling: errors swallowed or ignored.
3. Resources: files or connections never closed.
4. Readability: only report if it can cause a real mistake.

Severity: high = crash, wrong result or security hole. medium = fails in edge cases. low = cleanup.
Record each problem with add_finding using the exact line number you read.