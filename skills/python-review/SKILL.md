---
name: python-review
description: Python-specific pitfalls. Use when any file ends in .py.
---
# Python review

Look for:
- Mutable default arguments (`def f(x=[])`).
- Bare `except:` or `except Exception: pass`.
- `open()` without `with`.
- `== None` instead of `is None`.
- Changing a list while looping over it.