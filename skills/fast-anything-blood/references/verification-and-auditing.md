# Verification & Measurement Auditing

Never merge or apply a performance change until **both** behavioral parity and
statistical speedup (within every requested cap) are proven.

## 1. Three-Tier Behavioral Verification

### Tier 1 — Whole-Workload Parity

- Run the Blood finish gate on every touched package:
  ```sh
  blood check
  blood lint
  blood test --release
  ```
- Compare exit code and stdout **SHA-256 checksum** between baseline and
  candidate across identical inputs.
- Never widen stdout exclusions to hide drift. Investigate every mismatch.
- Verify any declared side-effect files match byte-for-byte (or document exact
  approved differences).

### Tier 2 — Recorded + Held-Out + Synthetic Replay (Ports)

- Replay **all** recorded dev calls (~80%).
- Replay **all** held-out witness calls (~20%, never inspected during tuning).
- Replay synthetic edge cases:
  - Empty / length-0 and oversized inputs
  - Integer boundaries (`0`, `u64.MAX`, `i64.MIN`, `i64.MIN / -1` if applicable)
  - Float edge cases (`NaN`, `-0.0`, `+0.0`, `±Inf`)
  - Non-ASCII Unicode and malformed UTF-8 bytes
- For cross-language ports:
  - Assert the **compiled Blood path actually executed** (not a silent fallback).
  - Assert `blood_last_trap_code() == 0` after every `cdylib` call.
  - Re-run tests with `FAST_BLOOD_DISABLE=1` (and `FAST_ANYTHING_DISABLE=1`) to
    prove the reversible fallback stays healthy.

### Tier 3 — Blood-Native Differential & Property Checks (`pkg/verify`)

- **Differential testing:** Use `verify.compare` (baseline vs optimized Blood)
  to shrink counterexamples automatically.
- **Property tests & fuzzing:**
  ```blood
  test "roundtrip" {
      verify.property(seed: 494, trials: 200) { mut t =>
          let x = t.draw<u64>()
          fast_fn(x) == ref_fn(x)
      }
  }
  ```
  Run with `blood test --seeds 0:64`, `blood test --fuzz 10s`, and reproduce any
  failure with `blood test --replay bt1_...`.
- **Mutation check:** Use `verify.breaks(mutant, proof, .{}).assert_caught()`
  when feasible to confirm tests catch planted faults.
- **Allocation proof:** Wrap hot loops in a private `@budget(max_heap_allocs: 0,
  max_buffer_copies: 0)` test helper.

## 2. Interleaved Measurement & Ceiling Audit

Run baseline and candidate **interleaved** on the same quiet machine (`>= 6`
even runs per side, default `10`). For ports, time the **complete path**
including marshaling, library loading, and startup.

- **Blood vs Blood or rival CLI:**
  ```sh
  blood profile ENTRY --against CMD --runs 10
  ```
- **General A/B benchmark (wall time, peak RSS, 95% bootstrap CI, hard caps):**
  ```sh
  python3 scripts/interleave_bench.py \
    --base "<baseline cmd>" \
    --cand "<candidate cmd>" \
    --runs 10 \
    --warmup 1 \
    --goal speed \
    --min-gain 0.05 \
    --max-slowdown 0.05 \
    --max-time-ms 900 \
    --max-memory-mib 512 \
    --json
  ```

### Exit Codes from `interleave_bench.py`

| Exit | Status | Meaning |
|---|---|---|
| `0` | `verified` | Parity held, every candidate run passed caps, primary goal met `--min-gain` with 95% CI lower bound `> 1.0`, secondary metric within `--max-slowdown`. |
| `2` | `inconclusive` | Point estimate improved, but 95% bootstrap CI crosses `1.0` (noise too high — gather more runs on a quiet machine). |
| `2` | `rejected` | A hard cap failed on at least one run, primary goal missed `--min-gain`, or secondary metric regressed past `--max-slowdown`. |
| `3` | `mismatch` | Exit code or stdout SHA-256 differed between baseline and candidate. |

### Reading Hard Caps Correctly

- Hard ceilings (`--max-time-ms`, `--max-memory-mib`) are checked against
  **every individual candidate run**, not the median. One spike rejects the
  trial.
- On macOS, `rusage.ru_maxrss` reports bytes; on Linux it reports KiB. The
  helper script converts both to MiB automatically.
- If a counter or cap cannot be measured on the target platform, report it as
  **unknown** rather than passing it silently.

## 3. Delivery & Rollback Checklist

Keep verification and patch application as separate steps:

1. Inspect the full diff and confirm only intended functions/files changed.
2. Confirm no temporary debug `dbg(...)` calls remain in production/external
   code (`blood lint`).
3. Present before/after medians, 95% CI, per-run maxes, checks run, limitations,
   and final verdict (`verified`, `inconclusive`, or `rejected`).
4. When delivery is authorized:
   - Check `git apply --check PATCH` if applying a saved patch.
   - Apply the edit, run the documented rebuild (`native/build.sh` or
     `blood build`), and re-run both the full test suite and the
     `FAST_BLOOD_DISABLE=1` fallback check.
   - Preserve any later user edits if rollback hits drift.
