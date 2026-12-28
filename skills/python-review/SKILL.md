---
name: python-review
description: Python-specific pitfalls. Load for .py files.
applies-to: .py
---
# Python review

Look for:
- Mutable default arguments (`def f(x=[])`) and defaults like `datetime.now()` computed once.
- A mutable class attribute shared by all instances (`items = []` in the class body).
- Bare `except:` or `except Exception: pass`.
- `open()` without `with`; a `close()` that is never reached.
- `== None` instead of `is None`.
- `is` used to compare strings or numbers (`status is "paid"`).
- `x = some_list.sort()` (returns None). Use `sorted(...)`.
- Changing a list while looping over it.
- `value or default` when 0 or "" is a valid value.
- `random` used for passwords or tokens (use `secrets`).