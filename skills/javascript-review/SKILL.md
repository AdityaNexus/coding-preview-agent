---
name: javascript-review
description: JavaScript and TypeScript pitfalls. Load for .js, .jsx, .ts, .tsx files.
applies-to: .js,.jsx,.ts,.tsx
---
# JavaScript / TypeScript review

Look for:
- `==` instead of `===`.
- `var` where `let` or `const` is needed; variables leaking out of loops.
- Promises without `await` or `.catch`; `async` functions whose errors are ignored.
- `forEach` with `await` inside (it does not wait).
- `parseInt` without a radix; `NaN` compared with `==`.
- `for...in` over an array.
- `JSON.parse` on outside data without try/catch.
- Money calculated with floating point numbers.
- Array changed while looping over it.
- `innerHTML`, `eval`, `new Function` with outside data.