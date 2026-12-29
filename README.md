# fast-anything-blood

A [Blood](https://github.com/anomalyco/blood)-native agent skill and interleaved benchmarking harness inspired by [`EL4CTEO/fast-anything`](https://github.com/EL4CTEO/fast-anything) — targeting **Blood `0.0.26`**.

> Don't rewrite the whole app in Blood. Profile first, optimize or port the slow 5% in an isolated trial, prove behavioral parity and real speedup, and wire a reversible fallback.

> **Pre-alpha notice:** Blood is early pre-alpha software with no backward-compatibility guarantees before 1.0. Upstream warns that its cryptography and TLS are unaudited and should not be used in production.

## What's Included

```text
skills/fast-anything-blood/
├── SKILL.md                             # Core 6-step workflow & mode router
├── references/
│   ├── blood-optimization.md            # Mode A: blood profile, blood bench, clone elimination, SIMD, @budget
│   ├── porting-to-blood.md              # Mode B: cdylib & wasm32 ports, trap firewall, reversible host bridges
│   └── verification-and-auditing.md     # 3-tier parity checks, pkg/verify, interleaved CI & cap auditing
└── scripts/
    └── interleave_bench.py              # Zero-dependency Python 3 AB/BA benchmark harness
```

- **Mode A — Optimize Blood code:** Uses `blood profile` (`--lines`, `--callers`, `--alloc`, `--heap-live`, `--static`, `--prove`, `--against`), `blood bench`, silent-clone/allocation elimination (`get_view`, `append_move`, `view str`, `std.bytes.Bytes`, `std.json.Cursor`, `VecDeque`, `SecureMap`), `@derive(std.SoA)`, `std.simd`, `par_for_chunks_mut`, `@overflow(wrap)`, `--opt 3`/`--lto thin`/`--pgo`, and `@budget` regression guards.
- **Mode B — Port the slow 5% to Blood:** Replaces Rust/Cargo/PyO3/`napi-rs` with pure `needs`-free Blood `cdylib` (`@export("fast_<name>")`) or `wasm32-unknown-unknown` micro-packages, including:
  - Recording ~500 real calls with an ~80/20 held-out split and synthetic edge cases (`TASK.md`).
  - Mandatory same-thread `blood_last_trap_code()` checks after every native `cdylib` call.
  - WebAssembly `blood_alloc` / `blood_free` host protocol with typed-array refresh after `memory.grow`.
  - Reversible Python (`ctypes`) and Node.js (`WebAssembly`) bridge skeletons honoring both `FAST_BLOOD_DISABLE=1` and `FAST_ANYTHING_DISABLE=1`.
- **`scripts/interleave_bench.py`:** Zero-dependency Python 3 harness running balanced `AB`/`BA` interleaved pairs, measuring wall time and peak RSS (`os.wait4`, handling macOS bytes and Linux KiB), enforcing stdout SHA-256 parity and every-run hard caps, and computing paired bootstrap 95% confidence intervals.

## Installation

### Via `skills` CLI

```sh
npx skills add ChargingTrex/fast-anything-blood
```

### Antigravity / Workspace `.agents/skills/`

```sh
git clone https://github.com/ChargingTrex/fast-anything-blood
cp -r fast-anything-blood/skills/fast-anything-blood .agents/skills/
```

### Claude Code

```sh
git clone https://github.com/ChargingTrex/fast-anything-blood
cp -r fast-anything-blood/skills/fast-anything-blood .claude/skills/
```

### Codex / Cursor / OpenCode

Copy `skills/fast-anything-blood/` into your agent's configured skills directory (for example, `~/.codex/skills/` or `~/.config/opencode/skills/`).

## Quick Verification (`interleave_bench.py`)

```sh
python3 skills/fast-anything-blood/scripts/interleave_bench.py \
  --base "<baseline command>" \
  --cand "<candidate command>" \
  --runs 10 --warmup 1 --min-gain 0.05 --max-slowdown 0.05 --json
```

Exit codes: `0` (`verified`), `2` (`inconclusive` or `rejected`), `3` (`mismatch` on exit code or stdout SHA-256).

## Credits

Workflow inspired by [`EL4CTEO/fast-anything`](https://github.com/EL4CTEO/fast-anything). Blood syntax, `std`, FFI, and profiling guidance verified against [`anomalyco/blood`](https://github.com/anomalyco/blood) `0.0.26`.

## License

MIT License — see [LICENSE](LICENSE).
