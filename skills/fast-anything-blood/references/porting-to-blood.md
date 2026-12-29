# Porting the Slow 5% to Blood (Mode B)

Use this guide when replacing a CPU-bound bottleneck in Python,
JavaScript/TypeScript, Go, Ruby, or PHP with a verified Blood `cdylib` or
`wasm32` micro-package. All signatures follow **Blood `v0.0.26`**.

## Port vs Local Fix Checklist

Port to Blood only when the hotspot is:

- **CPU-bound** (not waiting on network, DB, locks, or filesystem I/O).
- **Pure and deterministic** (no hidden global state, callbacks into host
  objects, or side effects that must interleave with host execution).
- **Plain serializable data** (scalars, byte slices, flat arrays, `@repr(C)`
  structs, UTF-8/raw strings).
- **Coarse enough to beat boundary overhead** (or you can lift the outer loop /
  batch into Blood so one call processes many items).

When feasible, create a separate same-language trial from the same baseline as
a control — an algorithmic fix in the host language often beats an FFI port with
zero build complexity.

## Step 1 — Record Calls & Write `TASK.md`

1. Capture up to ~500 real runtime calls from the representative workload (input
   args, return value, observable argument mutations, and raised errors).
2. Split into:
   - **Dev fixtures (~80%)** for building and debugging the Blood port.
   - **Held-out witnesses (~20%)**, e.g. every 5th call, reserved strictly for
     verification to catch overfitting.
   - **Synthetic edge cases:** empty inputs, very large inputs, integer bounds
     (`0`, `u64.MAX`, `i64.MIN`, `i64.MIN / -1`), floats (`NaN`, `-0.0`, `+0.0`,
     `±Inf`), non-ASCII Unicode, and malformed UTF-8 byte sequences.
3. Write `.fast/ports/<id>/TASK.md` documenting:
   - Original host symbol, file, and call count / share of total runtime.
   - Exact binary/C ABI signature and status-code contract.
   - Invariants, overflow/rounding/encoding semantics, and error behavior.
   - Target caps (`maxTime`, `maxMemory`, `maxSlowdown`, `minGain`).

## Step 2 — Stage the Micro-Package (`native/blood_<name>/`)

Before coding, search existing Blood libraries:

```sh
blood pkg search <kw>
blood map --sig 'std.*<kw>*'
```

Create a minimal `package.blood` with **empty `needs`** (pure compute) and an
explicit `ffi` symbol list matching your exports:

```blood
Package {
    name: "fast_<name>"
    ffi: Ffi { symbols: ["fast_*"] }
}
```

> `symbols` takes exact names or a trailing `*`. Do not list unrelated symbols.

## Step 3A — Native C ABI Shared Library (`cdylib`)

### Blood `v0.0.26` `@export` Rules

- Signature must be **non-generic**, have **no `fails` row**, and `needs` may
  contain only non-`@indirect` `extern service`s (keep empty for pure ports).
- **No slice returns.** Return variable-length output through a caller-owned
  `mut out: [u8]` buffer plus a scalar out-param `mut out_len: u64`, and return
  an `i32` status code (`0` = ok, negative = buffer-too-small or invalid input).
- **Slice params:** `[T]` and `mut [T]` lower to `(const T *ptr, size_t len)`
  and `(T *ptr, size_t len)`. `(NULL, 0)` is empty; `(NULL, n > 0)` traps;
  `mut` slices must be disjoint.
- **Scalar out-params:** `mut out_len: u64` lowers to non-null `uint64_t *` (no
  `std.Unsafe` required). Supported for ints, floats, `bool`, and fieldless
  `@repr(uN|iN)` / `@repr(C, uN|iN)` enums.
- **Flat `@repr(C)` structs (`@derive(abi.C, Copy)`):** `s: S` passes
  `const S *`, `mut s: S` passes `S *`, and `move s: S` passes by value.
- **Nullable pointers:** Bare `NULL` for `CStr`, `Ptr`, `MutPtr`, or struct
  params traps on entry. Use `Option<Ptr<T>>`, `Option<MutPtr<T>>`, or
  `Option<CStr>` when `NULL` is valid.
- **State between calls:** Mutable globals are forbidden. Pass caller-owned
  `mut s: S` (flat `@repr(C)`) or `mut [u8]`, or store owned `std.Storable`
  state in `std.hot` behind an opaque `u64` handle (`try_box_new` /
  `try_box_new_shared`, `try_with_box` / `try_with_box_mut`, `try_box_drop`).
- **Trap Firewall (Mandatory):** Native `cdylib`/`staticlib` exports return `0`
  on trap instead of aborting the host process. The host **must** call
  `blood_last_trap_code()` immediately on the same thread (`0` = ok; non-zero ->
  inspect `blood_last_trap_msg()` and raise or fall back).

### Example Export

```blood
namespace fast_example

// Status codes: 0 = ok, -1 = output buffer too small, -2 = bad input
@export("fast_sum_scaled")
pub fn fast_sum_scaled(data: [i64], scale: i64, mut out_val: i64) -> i32 {
    let acc: i64 = 0
    for x in data {
        acc += x * scale
    }
    out_val = acc
    0
}

@export("fast_transform")
pub fn fast_transform(input: [u8], mut out: [u8], mut out_len: u64) -> i32 {
    if out.len() < input.len() {
        out_len = input.len()
        return -1
    }
    for i in 0..input.len() {
        out[i] = input[i]
    }
    out_len = input.len()
    0
}
```

### Build `cdylib` + Header

```sh
blood build native/blood_<name> \
  --emit cdylib \
  --emit-header native/blood_<name>/out.h \
  --opt 3 \
  -o native/blood_<name>/libfast_<name>.so
```

- On Linux with `ld.lld`, you can also test `--lto thin`.
- **Intel macOS / Docker note:** In setups where `blood` runs inside the Linux
  x86-64 Docker container on an Intel Mac, `--emit cdylib` produces a Linux ELF
  `.so`, which macOS cannot `dlopen`. For native Intel macOS hosts either:
  1. Cross-emit IR (`blood build --target macos-x64 --emit ir -o out`) and
     compile/link a `.dylib` using Xcode Clang (test thoroughly — `macos-x64` is
     not CI-tested upstream), **or**
  2. Target WebAssembly (`Step 3B` below) for a portable artifact.

## Step 3B — WebAssembly (`wasm32`) Export

Use `wasm32` for Node.js, TypeScript, Deno, Bun, browsers, or portable Python
(`wasmtime`) builds:

```sh
blood build native/blood_<name> \
  --target wasm32-unknown-unknown \
  --emit cdylib \
  -o native/blood_<name>/fast_<name>.wasm
```

Key `wasm32` rules in Blood `v0.0.26`:

- `--emit cdylib` automatically passes `--export-memory` to `wasm-ld`.
- Single-threaded (`Tasks.width() == 1`; `PoolTasks` runs inline).
- SIMD128 is enabled by default (`BLOOD_CPU=-mno-simd128` disables it).
- Call `__wasm_call_ctors()` once after instantiation if exported.
- Allocate scratch buffers with `e.blood_alloc(n, 16) >>> 0` (`0` = failure)
  and release with `e.blood_free(ptr, n)`.
- Refresh typed-array views (`new Uint8Array(memory.buffer)`) after any call
  that can trigger `memory.grow`.
- Treat `u32` as unsigned (`x >>> 0`) and `u64` as `BigInt`.

## Step 4 — Reversible Host Bridge & Kill-Switch

Keep the original host function intact and honor **both** `FAST_BLOOD_DISABLE=1`
and `FAST_ANYTHING_DISABLE=1`.

### Python (`ctypes`) Bridge Skeleton

```python
import ctypes
import os
from pathlib import Path


def _is_disabled() -> bool:
    return (
        os.environ.get("FAST_BLOOD_DISABLE") == "1"
        or os.environ.get("FAST_ANYTHING_DISABLE") == "1"
    )


def _load_blood_lib():
    if _is_disabled():
        return None
    lib_path = Path(__file__).parent / "native" / "blood_example" / "libfast_example.so"
    if not lib_path.exists():
        return None
    lib = ctypes.CDLL(str(lib_path))
    lib.fast_sum_scaled.argtypes = [
        ctypes.POINTER(ctypes.c_int64),
        ctypes.c_size_t,
        ctypes.c_int64,
        ctypes.POINTER(ctypes.c_int64),
    ]
    lib.fast_sum_scaled.restype = ctypes.c_int32
    lib.blood_last_trap_code.argtypes = []
    lib.blood_last_trap_code.restype = ctypes.c_int32
    lib.blood_last_trap_msg.argtypes = []
    lib.blood_last_trap_msg.restype = ctypes.c_char_p
    return lib


_BLOOD_LIB = _load_blood_lib()


def sum_scaled(values: list[int], scale: int) -> int:
    if _BLOOD_LIB is not None and not _is_disabled():
        n = len(values)
        buf = (ctypes.c_int64 * n)(*values) if n else None
        out = ctypes.c_int64(0)
        rc = _BLOOD_LIB.fast_sum_scaled(buf, n, scale, ctypes.byref(out))
        trap = _BLOOD_LIB.blood_last_trap_code()
        if trap != 0:
            msg = _BLOOD_LIB.blood_last_trap_msg()
            raise RuntimeError(f"blood trap {trap}: {msg.decode('utf-8', 'replace') if msg else ''}")
        if rc == 0:
            return int(out.value)
        # Non-zero status: fall back to original implementation or raise
    return sum(x * scale for x in values)
```

> During verification, confirm that `_BLOOD_LIB is not None` and that the
> compiled Blood symbol actually ran (do not let a silent fallback pass as a
> verified Blood speedup). Separately run tests with `FAST_BLOOD_DISABLE=1` to
> prove the fallback still works.

### Node.js / JS (`WebAssembly`) Bridge Skeleton

```js
import fs from "node:fs";
import path from "node:path";

const isDisabled = () =>
  process.env.FAST_BLOOD_DISABLE === "1" ||
  process.env.FAST_ANYTHING_DISABLE === "1";

let instance = null;
function loadWasm() {
  if (isDisabled()) return null;
  if (instance) return instance;
  const wasmPath = path.join(import.meta.dirname, "native/blood_example/fast_example.wasm");
  if (!fs.existsSync(wasmPath)) return null;
  const mod = new WebAssembly.Module(fs.readFileSync(wasmPath));
  instance = new WebAssembly.Instance(mod, {});
  if (typeof instance.exports.__wasm_call_ctors === "function") {
    instance.exports.__wasm_call_ctors();
  }
  return instance;
}

export function transformBytes(input, fallbackFn) {
  const inst = loadWasm();
  if (!inst) return fallbackFn(input);
  const e = inst.exports;
  const len = input.length;
  const inPtr = len > 0 ? (e.blood_alloc(len, 16) >>> 0) : 0;
  const outPtr = len > 0 ? (e.blood_alloc(len, 16) >>> 0) : 0;
  const lenPtr = e.blood_alloc(8, 8) >>> 0;
  if ((len > 0 && (inPtr === 0 || outPtr === 0)) || lenPtr === 0) {
    if (inPtr) e.blood_free(inPtr, len);
    if (outPtr) e.blood_free(outPtr, len);
    if (lenPtr) e.blood_free(lenPtr, 8);
    return fallbackFn(input);
  }
  try {
    let mem = new Uint8Array(e.memory.buffer);
    if (len > 0) mem.set(input, inPtr);
    const rc = e.fast_transform(inPtr, len, outPtr, len, lenPtr);
    // Refresh views after any call that could grow memory.
    mem = new Uint8Array(e.memory.buffer);
    const dv = new DataView(e.memory.buffer);
    const outLen = Number(dv.getBigUint64(lenPtr, true));
    if (rc !== 0) return fallbackFn(input);
    return mem.slice(outPtr, outPtr + outLen);
  } finally {
    if (inPtr) e.blood_free(inPtr, len);
    if (outPtr) e.blood_free(outPtr, len);
    e.blood_free(lenPtr, 8);
  }
}
```

### Reproducible Build Script

Commit a `native/build.sh` (or `native/build.py`) runnable from the project root
so anyone applying the patch can rebuild deterministically:

```sh
#!/bin/sh
set -eu
blood check native/blood_<name>
blood lint native/blood_<name>
blood test native/blood_<name> --release
blood build native/blood_<name> --emit cdylib --emit-header native/blood_<name>/out.h --opt 3 -o native/blood_<name>/libfast_<name>.so
```

Document target platform compatibility — do not assume a locally compiled
`.so`/`.dylib` is portable across OSes or CPU microarchitectures (`BLOOD_CPU`
defaults to `x86-64-v3` on x86-64 and `apple-m1` on Apple Silicon).
