---
name: fast-anything-blood
description: >-
  Blood-native equivalent of Fast Anything. Use when diagnosing slow commands
  or applications, optimizing hot paths in Blood projects (blood profile,
  blood bench, silent-clone and allocation elimination, SIMD, parallelism), or
  surgically porting CPU-bound bottlenecks from Python, JavaScript/TypeScript,
  Go, Ruby, or PHP into verified Blood cdylib or wasm32 modules with reversible
  fallbacks.
---

# Fast Anything (Blood)

> Don't rewrite the whole app in Blood. Profile first, optimize or port the slow
> 5% in an isolated trial, prove behavioral parity and real speedup, and wire a
> reversible fallback.

This skill adapts the `fast-anything` workflow (`scan` -> `context` -> `port` /
`optimize` -> `verify` -> `bench` -> reversible delivery) to the **Blood**
language (`v0.0.26`).

## Mode Router

Choose the mode that matches the target codebase:

- **Mode A — Optimize Blood code:** The workload is already written in
  `.blood`. Follow [references/blood-optimization.md](references/blood-optimization.md).
- **Mode B — Port the slow 5% to Blood** (replaces Rust in `fast-anything`):
  The workload is Python, JS/TS, Go, Ruby, or PHP with a pure, CPU-bound
  bottleneck. Follow [references/porting-to-blood.md](references/porting-to-blood.md).

If the user asks only for diagnosis or a recommendation, stop after Step 2 and
report measurements, likely cause, uncertainty, and the proposed next
experiment.

## Workflow

### 1. Inspect & Establish Baseline

- Work from the requested project root on **trusted code and disposable
  fixtures** (even isolated copies can hit external services or write files).
- Choose one representative, repeatable command, record its inputs, expected
  stdout/exit code, and any declared side-effect files.
- Capture every user constraint upfront (`maxTime`, `maxMemory`, `maxSlowdown`,
  `minGain`, target platform).
- In a Blood project, save the baseline snapshot:
  ```sh
  blood profile ENTRY --save baseline
  blood bench --save baseline
  ```
- Inspect available tooling early if relevant (`blood --version`; check whether
  `blood` runs natively or via Docker on Intel macOS).

### 2. Profile & Rank Hotspots

Measure before editing. Compare **self time** vs **inclusive time**, call
counts, and I/O waits.

- **Blood (`Mode A`):**
  ```sh
  blood profile ENTRY --lines
  blood profile ENTRY --callers SUBSTR
  blood profile ENTRY --alloc --heap-live
  blood profile ENTRY --static --prove
  ```
- **Host languages (`Mode B`):** Use the runtime's native profiler (`cProfile` /
  `py-spy` for Python, `node --cpu-prof` for JS/TS, `go test -cpuprofile` for
  Go, `stackprof` / `rbspy` for Ruby, `excimer` / `xhprof` for PHP).
- **Skip poor port candidates:** I/O waits (network, DB, filesystem), startup
  overhead, and tiny per-call functions usually stay slow or get slower across
  an FFI/WASM boundary unless you lift the outer batch loop into Blood.

### 3. Stage an Isolated Trial

Never edit production code before proving parity and speedup.

- **Mode A:** Use a separate `git worktree` or disposable copy of the package.
- **Mode B:** Stage a self-contained micro-package under `native/blood_<name>/`
  with its recorded specs in `.fast/ports/<id>/TASK.md`.
- **Check `std` and packages first:** Before hand-rolling any helper, run
  `blood pkg search <kw>` and `blood map --sig 'std.*<kw>*'`.

### 4. Optimize or Port

- **Mode A:** Apply one focused hypothesis at a time (silent-clone removal,
  buffer reuse, `view str`, `Bytes`, `std.json.Cursor`, `@derive(std.SoA)`,
  `std.simd`, `@overflow(wrap)`, `par_for_chunks_mut`, `--opt 3` / `--lto thin`
  / `--pgo`) using [references/blood-optimization.md](references/blood-optimization.md).
- **Mode B:** Record up to ~500 real calls, hold out ~20% plus synthetic edge
  cases, write `TASK.md`, and implement a pure `needs`-free Blood package
  exported via `@export("fast_<name>")` (`cdylib` or `wasm32`) following
  [references/porting-to-blood.md](references/porting-to-blood.md).

### 5. Verify Behavior & Audit Measurements

Follow [references/verification-and-auditing.md](references/verification-and-auditing.md):

1. Run the Blood finish gate:
   ```sh
   blood check
   blood lint
   blood test --release
   ```
2. Replay recorded calls, held-out (~20%) calls, and synthetic edge cases
   (empty, huge, integer/overflow boundaries, `NaN`/`±0.0`/`Inf`, non-ASCII and
   invalid UTF-8). For ports, also verify the fallback path and confirm the
   compiled Blood path actually executed.
3. Run interleaved A/B benchmarking (`>= 6` even runs, default `10`), including
   marshaling, loading, and startup in the timed path:
   - Blood vs rival: `blood profile ENTRY --against CMD --runs 10`
   - Pure-Blood CLI (`pkg/fab` + `apps/fab`, BLAKE3 stdout parity, `AB`/`BA`, 95% bootstrap CI, per-run `--max-time-ms`, plus `inspect` / `port` / `verify`):
     ```sh
     fab bench --base "<baseline command>" --cand "<candidate command>" \
       --runs 10 --min-gain 5 --max-slowdown 5 --json
     fab verify <name> --base "<baseline command>" --cand "<candidate command>" --runs 10
     ```
   - General command pairs with per-process peak RSS caps (`--max-memory-mib`, via `os.wait4`):
     ```sh
     python3 scripts/interleave_bench.py \
       --base "<baseline command>" \
       --cand "<candidate command>" \
       --runs 10 --min-gain 0.05 --max-slowdown 0.05 --json
     ```
     See [scripts/interleave_bench.py](scripts/interleave_bench.py).

### 6. Review & Reversible Delivery

Keep verification separate from applying edits. Report:

- Verdict: **verified**, **inconclusive**, or **rejected** (with exact reason)
- Before/after medians, speedup/memory ratios, and 95% bootstrap CI
- Every-run ceiling results (`maxTime`, `maxMemory`)
- Checks executed (`blood check`, `blood lint`, `blood test --release`, replay
  counts, fallback test) and any unverified limitations or skipped counters
- Exact diff and rebuild instructions

Only apply changes when authorized. For cross-language ports, keep the original
host implementation behind `FAST_BLOOD_DISABLE=1` (also honoring
`FAST_ANYTHING_DISABLE=1`) so rollback is instant and testable.

## Non-Negotiable Rules

1. **Never widen stdout exclusions** to turn a mismatch into a pass.
2. **Never certify a hard cap from a median** — every measured run must pass.
3. **Always check `blood_last_trap_code()`** immediately on the same thread
   after every native `cdylib`/`staticlib` call (traps return `0` instead of
   aborting the host process).
4. **Always classify trials honestly:** distinguish **verified** (parity +
   every-run caps + CI strictly above `1.0x`), **inconclusive** (noisy CI or
   missing counter), and **rejected** (mismatch, trap, cap violation, or
   slowdown).
5. **Respect Blood `v0.0.26` syntax:** no `/* */`, no `let mut`, no `as`
   casts, no `Clone` in `@derive(...)`, and use `.Some(x)`/`.None` and
   `mut` at call sites.

## References

### Bundled Skill Files

- [references/blood-optimization.md](references/blood-optimization.md) — Mode A profiling (`blood profile`, `blood bench`), silent-clone elimination, SIMD/SoA, parallelism, build flags, and `@budget`.
- [references/porting-to-blood.md](references/porting-to-blood.md) — Mode B `cdylib` and `wasm32` ports, `@export` ABI rules, `blood_last_trap_code()` firewall, and reversible Python/Node bridges.
- [references/verification-and-auditing.md](references/verification-and-auditing.md) — 3-tier parity checks, held-out replay, `pkg/verify`, interleaved CI, and every-run caps.
- [scripts/interleave_bench.py](scripts/interleave_bench.py) — Zero-dependency Python 3 AB/BA benchmark harness.

### Upstream References

- [anomalyco/blood](https://github.com/anomalyco/blood) — Canonical Blood compiler and standard library (tested against `0.0.26`; offline CLI guides: `blood guide ffi`, `blood guide perf`, `blood guide testing`, `blood guide packages`, `blood guide traps`, `blood guide std`).
- [Blood Verification Library (`pkg/verify`)](https://github.com/anomalyco/blood/blob/dev/pkg/verify/README.md) — Property-based, differential, and mutation testing engines.
- [anomalyco/blood-benchmarks](https://github.com/anomalyco/blood-benchmarks) — Upstream reproducible Blood benchmark suite and methodology.
- [EL4CTEO/fast-anything](https://github.com/EL4CTEO/fast-anything) — Original Rust-targeted Fast Anything workflow that inspired this Blood adaptation.
