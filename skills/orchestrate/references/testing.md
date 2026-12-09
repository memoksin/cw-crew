# Test cases for strict mode

Sources: [SWE at Google ch. 12](https://abseil.io/resources/swe-book/html/ch12.html), [ch. 13](https://abseil.io/resources/swe-book/html/ch13.html), [Testing on the Toilet: test behaviors](https://testing.googleblog.com/2014/04/testing-on-toilet-test-behaviors-not.html), [GoogleTest primer](https://google.github.io/googletest/primer.html), [TypeScript test notes](https://github.com/microsoft/TypeScript-Compiler-Notes/blob/main/intro/README.md), [Angular fake-time guide](https://github.com/angular/angular/blob/main/adev/src/content/guide/testing/migrating-to-vitest.md).

## Case table (in the spec)

One row per observable behavior (Given / When / Then):

| ID | Given (state) | When (input or action) | Then (expected, exact) | Class |
|---|---|---|---|---|
| parse-1 | empty config | `parse("")` | returns `{}` | edge |
| parse-2 | — | `parse("a=")` | error `missing value for a` | error |

- Expected results are exact values, not "works" or "handles it".
- Name each test after its row: action + expected outcome.

## Edge cases: pick the ones the contract makes relevant

- Strings: empty, whitespace, Unicode and grapheme boundaries, case and normalization, delimiters and escaping, very long, malformed.
- Numbers: 0, negative, min/max and one past, rounding, overflow, NaN/Infinity.
- Collections: empty, one item, duplicates, order, missing or null items, nested.
- Time: exactly at the deadline and one tick either side, time zone and DST, timer cancel, repeats. Fake the clock.
- I/O and errors: missing, empty, huge or malformed input; permission denied; partial write; timeout; cleanup after failure.
- Concurrency: simultaneous calls, ordering, shared state, cancellation, idempotency.

## Rules

- Test promised behavior through the public API, not internals or call counts.
- One behavior per test, so one reason to fail.
- Clear over clever: no loops or logic in tests; repeat setup if it makes the test readable.
- Independent, repeatable, fast. No sleeps: control time.
- Prefer real dependencies; fake only true external boundaries (network, clock, paid APIs).

## Anti-patterns that let a wrong implementation pass

- Mocks that check calls, not results.
- Tests with no real assertion, or a runner whose failure does not change the exit code.
- Snapshots or baselines accepted without reading the diff.
- One giant test for many behaviors.
- Sleep-based timing.
