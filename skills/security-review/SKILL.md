---
name: security-review
description: Security checks. Use when code handles user input, SQL, shell commands, files or secrets.
---
# Security review

Report these as high severity:
- SQL built with f-strings or `+`.
- `eval`, `exec`, `pickle.loads` on outside data.
- `subprocess` with `shell=True` and variable input.
- Hard-coded passwords, tokens or API keys.

For safe replacements, call load_skill with name="security-review" and file="fixes.md".