# Optimizing Blood Code (Mode A)

Use this guide when profiling and speeding up an existing **Blood (`v0.0.26`)**
project. Make **one change at a time** on the same machine with interleaved
measurements.

## 1. Profiling & Benchmarking Commands

| Goal | Command |
|---|---|
| Save baseline profile | `blood profile ENTRY --save baseline` |
| Detect regression vs tag (exits `2` on rise) | `blood profile ENTRY --compare baseline` |
| Time attribution by source line | `blood profile ENTRY --lines` |
| Callers of a hot function | `blood profile ENTRY --callers SUBSTR` |
| Generated assembly for one function | `blood profile ENTRY --fn SUBSTR --asm` |
| Allocations and heap live at exit | `blood profile ENTRY --alloc --heap-live` |
| Remaining traps and stack spills | `blood profile ENTRY --static` |
| Bounds/check counts proved before LLVM | `blood profile ENTRY --prove` |
| Hot counts from PGO profile | `blood profile --profdata PATH` |
| Interleaved Blood vs rival command | `blood profile ENTRY --against CMD --runs 10` |
| Skip stdout checksum (non-deterministic only) | add `--no-checksum` |
| Compiler slowness itself | add `--self-profile` / `--self-profile-json` / `--self-profile-trace FILE` |

### Microbenchmarks (`blood bench`)

Signature must be `pub fn bench_<name>(mut b: std.perf.Bencher) -> u64` with no
`needs`, `fails`, `requires`, or type params:

```blood
pub fn bench_sum(mut b: std.perf.Bencher) -> u64 {
    let acc: u64 = 0
    while b.step() {
        acc = acc.wrapping_add(1)
    }
    acc
}
```

Run with:

```sh
blood bench -k SUBSTR --samples N --save baseline
blood bench -k SUBSTR --samples N --compare baseline
```

### In-Code Counters

- Wall clock: `std.perf.now_ns()`.
- **Cumulative** monotonic per-thread counters (never decrement or reset —
  always compare **deltas** across a window):
  - `std.perf.heap_allocs()`
  - `std.perf.heap_bytes()`
  - `std.perf.buffer_copies()`
- Prevent dead-code elimination with `x.black_box()`.

## 2. Silent-Clone & Allocation Elimination

Several `std` methods clone on the shortest name. Replace them with borrowing,
moving, or view variants:

| Clones or allocates | Prefer | Notes |
|---|---|---|
| `v.get(i)` | `v.get_view(i)` or `v[i]` | `get` clones & fails `NotFound`; `get_view` returns `Option<view T>` |
| `Vec.append_cloned(mut v, more)` | `Vec.append_move(mut v, move more)` / `Vec.append_copy(mut v, more)` | `append_move` steals `more` in O(1) when `v` is empty |
| `v.slice(a, b)` | `v.view_of()[a..b]` / `v.slice_mut(a, b)` | Avoids allocating a new `Vec<T>` |
| `v.find(pred)` | `v.find_index(pred)` or `for x in v` | `find` clones the matching element |
| `v.filter(keep)` | `v.retain(keep)` or a `for` loop | `filter` clones every kept item |
| `Map.get`, `get_str`, `lookup`, `keys`, `values`, `entries` | `m.get_view(k)`, `m.get_view_str(k)`, `m.keys_view()`, `m.values_view()`, `m.for_each`, `m.into_entries()` | Avoid cloning keys/values on lookup or iteration |
| `std.json.Value.get(k)` / `.at(i)` | `Value.get_view(k)` / `.at_view(i)` or `std.json.Cursor.new(bytes)` | `Cursor` is strict RFC 8259 & allocation-free |
| `let tail = s[a..b]` | `let tail: view str = s[a..b]` | Keeps zero-alloc borrowed view for slices `> 23` B |
| Repeated `s.byte(i)` on owned `str` | `let b: [u8] = s` once, index `b[i]` | Avoids repeated SSO/heap checks |
| `b.to_str()?.clone()` | `b.to_str()?` | `to_str()` already returns an owned `str` |
| `Vec.remove(0)` in loops | `std.VecDeque.pop_front`, index cursor, or `v.reverse()` + `v.pop()` | Eliminates O(n) shifts per step |
| `let x = v.clone(); v = []` | `std.mem.take(mut v)` / `std.mem.replace` / `std.mem.swap` | Zero-copy ownership transfer |
| `push(empty) + swap_remove(i)` | `Vec.replace(mut v, i, move x)` / `Vec.take(mut v, i)` | O(1) slot recycling |
| `str.clear()` in pure hot paths | fresh `let s = ""` or reuse `std.bytes.Bytes` (`.clear()`) | `str.clear()` calls `std.rt.str_clear` and demotes pure tests to `HostEffectful` |
| Byte-by-byte output pushes | `std.bytes.Bytes` with `push_bytes(d[a..b])` / `write_spare` | Reuses capacity without zero-filling |
| Owned-string map keys from slices | `Map<Vec<u8>, V>` + `m.index_of_slice(data[a..b])?` | Use `std.SecureMap` for untrusted keys (HashDoS protection) |

Also keep `v.clear()` / `v.truncate(0)` and `Vec.with_capacity<T>(n)` to reuse
allocations across loop iterations.

## 3. Layout, SIMD, Concurrency & Control Flow

- **Column layout:** `@derive(std.SoA)` stores each struct field in its own
  `Vec` for cache-friendly scans.
- **Comparisons:** `@derive(Eq, Ord)` compares enum tags first.
- **SIMD:** Use `std.simd.*.load_slice` / `store_slice`. On `x86-64-v3`, prefer
  two `u8x32` with `boolx32.bitmask()` over `u8x64`, and avoid `pdep`/`pext`
  without confirming target CPU support.
- **Parallelism:** Use `std.tasks.par_for_chunks_mut` or `par_map_dynamic` (set
  `BLOOD_THREADS=N` for `PoolTasks` width). Pad atomics written by different
  threads with `@align(128)` or `std.sync.CachePadded<T>`.
- **Inlining:** Split a small `@inline` / `@inline(always)` fast path from a
  `@cold` / `@inline(never)` slow path. Never put both on one function.
- **Arithmetic checks:** Release builds keep overflow checks enabled by default
  (compare fairly against `rustc -O -C overflow-checks=yes`). Where wrapping is
  semantically valid, mark the hot leaf `@overflow(wrap)` (division by zero and
  signed `MIN / -1` / `MIN % -1` still trap).
- **Recursion:** Blood has no guaranteed tail-call elimination. Rewrite deep
  dispatch or tail-recursive loops into stateful `loop (i: u64 = 0, ...) { ... continue(...) }`.

## 4. Build Tuning

```sh
# Higher optimization level
blood build ENTRY --opt 3

# Thin LTO (Linux target needs ld.lld)
blood build ENTRY --opt 3 --lto thin

# Profile-guided optimization (re-profile after structural changes)
blood build ENTRY --pgo generate -o out.pgo
./out.pgo <representative args>
blood build ENTRY --opt 3 --pgo use=merged.profdata -o out.opt

# Target this exact machine (defaults: x86-64-v3 / apple-m1)
BLOOD_CPU=native blood build ENTRY --opt 3
```

## 5. Zero-Allocation Regression Guards

Use `@budget` on a **private test wrapper or outer loop**, never on a hot inner
leaf (budgets suppress automatic inlining and can insert TLS deadline frames):

```blood
@budget(max_heap_allocs: 0, max_buffer_copies: 0)
priv fn run_hot_guarded(data: [u8]) -> u64 {
    hot_kernel(data)
}
```

Warm up before asserting flat `heap_allocs()` and `buffer_copies()` deltas (per
worker in parallel code).
