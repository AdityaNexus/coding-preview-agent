---
name: security-review
description: Security checks. Load when code handles user input, SQL, shell commands, files, tokens or secrets.
triggers: open(, subprocess, os.system, eval(, exec(, pickle, yaml.load, password, secret, token, api_key, random., .execute(, verify=false, md5, sha1, innerhtml
---
# Security review

Report these as high severity:
- SQL built with f-strings, `+` or `%`.
- `eval`, `exec`, `pickle.loads`, `yaml.load` on outside data.
- `subprocess` with `shell=True` and variable input.
- Hard-coded passwords, tokens or API keys.
- A file path built from outside input (`"dir/" + name`): `../` can escape the folder.

Report these as medium:
- `random` used for tokens, passwords or session ids (use `secrets`).
- TLS verification turned off (`verify=False`).
- MD5 or SHA1 used for passwords.

For safe replacements, call load_skill with name="security-review" and file="fixes.md".