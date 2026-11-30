# Behavioral Equivalence Traps & Simplification Patterns

Load this reference during **Step 3** when simplifying stateful, concurrent, error-heavy, or subtle control-flow code. Every trap below documents a recurring regression introduced by seemingly harmless refactors.

---

## 1. Universal Equivalence Traps

| Trap | Innocent-Looking Refactor | Why Behavior Breaks | Safe Guard |
|---|---|---|---|
| **Short-circuit & side-effect order** | Hoisting `b = compute()` before `if a and b:`, or reordering `a() \|\| b()` | `compute()` now executes even when `a` is false, changing side effects, exceptions, or latency | Keep side-effecting or throwing expressions guarded in their original short-circuit order |
| **Exception / error precedence** | Reordering independent validation guards or collapsing `except`/`catch` blocks | Callers or tests checking the first error type/message on multi-invalid input observe a different error | Preserve validation check order and distinct error types/codes unless explicitly equivalent |
| **Eager vs. lazy evaluation** | Replacing a generator/stream with a list, or replacing a list with a single-pass iterator | Materializing increases peak memory and triggers errors upfront; a single-pass iterator silently yields empty on a second pass | Preserve laziness on large/unbounded inputs; verify single-pass vs. multi-pass callers before changing collection types |
| **Mutation & aliasing** | Returning a new copy instead of mutating in place (or mutating an input instead of copying) | Callers holding another reference to the collection stop seeing updates—or see unexpected mutations | Check all callers for reference sharing before changing in-place vs. copy semantics |
| **Floating-point & numeric boundaries** | Rewriting `!(a < b)` as `a >= b`, or regrouping `(a + b) + c` | `NaN` comparisons return `false` for both `<` and `>=`, flipping the branch; regrouping changes rounding or signed overflow | Keep `NaN`-sensitive negation exact; preserve integer division/overflow order |
| **Concurrency & lock/await scope** | Moving `await` inside/outside a lock, or replacing serial `await` with parallel gather | Changes interleaving, lock hold duration, cancellation timing, and partial-failure semantics | Preserve lock boundaries and sequential dependency order unless concurrency is proven independent |
| **Test seams & reflection** | Inlining a small helper or renaming an internal method | Unit tests may monkeypatch/spy on the helper or rely on method names via reflection/serialization | Search the whole repo (including `tests/`) for symbol references before inlining or renaming |

---

## 2. Language-Specific Equivalence Traps

### Python
- **Truthiness vs. `None` checks:** `if x:` is not equivalent to `if x is not None:`—`0`, `0.0`, `""`, `[]`, `{}`, `False`, and objects with custom `__bool__`/`__len__` (such as NumPy arrays or pandas DataFrames, which raise `ValueError`) diverge.
- **`dict.get(k, default_call())` eagerness:** Replacing `if k in d: v = d[k] else: v = build()` with `d.get(k, build())` evaluates `build()` unconditionally even when `k` is present.
- **Closure late binding:** Moving a comprehension or loop body into a helper/lambda capturing loop variables (`lambda: i`) binds the final loop value unless captured explicitly (`lambda i=i: i`).
- **`with` / `yield` extraction:** Moving a `yield` into a helper function changes the outer function from a generator to a regular function unless `yield from` is used; moving a `with` block into a helper exits the context manager when the helper returns rather than at outer scope exit.
- **Mutable default arguments:** Extracting a helper with `def f(items=[]):` introduces cross-call shared state; use `items=None`.

### JavaScript / TypeScript
- **`||` vs. `??`:** Replacing `x !== null && x !== undefined ? x : fallback` with `x || fallback` breaks when `x` is `0`, `""`, `false`, or `NaN`; use `??` only when matching nullish checks.
- **Loose vs. strict nullish checks:** `x != null` checks both `null` and `undefined`; rewriting it to `x !== null` silently lets `undefined` slip through.
- **`return await` inside `try/catch`:** Removing `await` from `return await asyncOp()` inside a `try` block causes rejected promises to bypass the local `catch` and reject directly to the caller.
- **`this` binding & prototype methods:** Converting a `function` method or callback to an arrow function (or detaching `obj.method` into a bare callback) changes `this` binding and breaks `arguments` or constructors.
- **Sync throw vs. rejected Promise:** Turning a synchronous function that returns a `Promise` into an `async` function converts synchronous throws before the first `await` into rejected promises.

### Go
- **`defer` scope on helper extraction:** Extracting a block containing `defer mu.Unlock()` or `defer f.Close()` into a helper executes the `defer` when the *helper* returns, releasing locks or closing handles prematurely.
- **Typed `nil` interface values:** Assigning a typed nil pointer (`var p *MyErr = nil`) to an `error` or `any` interface produces a non-nil interface (`err != nil` is `true`); refactoring return types from `*MyErr` to `error` can silently turn `nil` returns into non-nil errors.
- **Slice backing-array aliasing:** Sub-slicing (`s[:n]`) shares the underlying array; refactoring `append` or copying semantics can overwrite elements visible to callers unless full-slice expressions (`s[:n:n]`) or explicit copies are preserved.

### Java / Kotlin
- **Java autoboxing & equality vs. Kotlin `==` / `===`:** In **Java**, `==` on boxed `Integer`/`Long` compares reference identity (passing only for cached values `-128..127`), and auto-unboxing a `null` `Integer`/`Boolean` throws `NullPointerException`. In **Kotlin**, `==` always performs structural equality (`equals()`) even on boxed `Int?`/`Long?`, while `===` compares reference identity—do not interchange `==` and `===` when simplifying Kotlin checks.
- **Java `Optional.orElse` vs. `orElseGet`:** `opt.orElse(compute())` evaluates `compute()` eagerly even when `opt` is present; use `orElseGet(this::compute)` to preserve lazy branching.
- **Java checked exceptions & Streams:** Converting loops into Java Streams wraps or restricts checked exceptions and can alter short-circuit side-effect ordering.
- **Kotlin `?.let { ... } ?: fallback` trap:** Rewriting `if (x != null) f(x) else fallback()` into `x?.let { f(it) } ?: fallback()` diverges whenever `f(x)` can return `null`, because the Elvis operator executes `fallback()` on a `null` lambda result rather than only when `x` is `null`.
- **Kotlin `Sequence` laziness & `runCatching` cancellation:** Replacing a lazy `Sequence` pipeline with eager `Iterable` chains (`map`/`filter`) materializes intermediate collections and defeats short-circuiting (`first()`, `take()`); rewriting `try`/`catch` in suspending functions into `runCatching` catches `CancellationException` and breaks structured concurrency unless explicitly rethrown.

### Rust / C++
- **RAII / `Drop` lifetime shifts:** Extracting code or converting a scoped lock binding (`let guard = lock()` in Rust; `std::lock_guard` in C++) into a temporary expression alters when destructors run—potentially shrinking a mutex critical section too early or extending a borrow past a subsequent lock acquisition (deadlock).
- **C++ lifetime extension:** Refactoring a `const T&` bound directly to a temporary into a helper returning a reference can create a dangling reference.

---

## 3. Canonical Simplification Patterns vs. Over-Simplification Traps

| Pattern | When to Apply | Over-Simplification Trap to Avoid |
|---|---|---|
| **Guard clauses / early returns** | Deeply nested `if/else` pyramids (`>= 3` levels) where failure or empty cases can exit cleanly at the top | Do not introduce early returns that bypass post-branch cleanup, metrics/logging, or final state updates |
| **Replace nested ternaries** | Any ternary nested inside another ternary (`a ? (b ? x : y) : z`)—rewrite as `if`/`else`, `switch`/`match`, or a static lookup table | Do not put eager side-effecting function calls as values inside a lookup object/dict literal |
| **Eliminate control-flow flags** | Local booleans (`let done = false; let matched = false;`) set in one branch only to be checked two lines later | Keep flags when tracking genuine multi-step state across iterations where early exit is invalid |
| **Inline hollow wrappers** | Private single-use 1–2 line pass-through functions that merely forward arguments without naming a domain concept or hiding complexity | Keep wrappers that form a public API, an architectural boundary, a type-narrowing adapter, or a test mock seam |
| **Extract cohesive helpers** | A long function interleaves distinct phases (e.g., parse → validate → transform) or duplicates non-trivial invariant logic | Do not shatter linear 15-line code into tiny single-use fragments, and avoid merging diverging branches via boolean mode flags |
| **Name intermediate expressions** | Complex compound boolean conditions or multi-step pipelines whose intent takes effort to decode | Do not add noisy one-off variables for trivial expressions (`const isEmpty = arr.length === 0` right before `if (isEmpty) return;`) unless they clarify domain meaning |
| **Table-driven dispatch** | Long repetitive `if/else if` or `switch` chains mapping discrete keys to uniform pure values or handlers | Keep explicit `if/else` when branches have heterogeneous conditions, ordering dependencies, or side effects |
