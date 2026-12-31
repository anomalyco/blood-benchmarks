# `tree-sitter` (`bsitter`) — Incremental GLR Runtime

Self-contained, **zero-`unsafe`** incremental GLR tree-sitter parser runtime written in Blood `0.0.12` (`deps: []`, bundled `std-store`, no FFI, no `@intrinsic`), compared against upstream C `libtree-sitter` across **four real grammars**: `tree-sitter-json` (ABI 14), `tree-sitter-regex` (ABI 15, GLR — **parity-tested `37/37`, not timed**), `tree-sitter-c` (ABI 15, GLR + keyword lexing), and `tree-sitter-javascript` (ABI 15, GLR + keyword lexing + ABI 15 reserved words + pure-Blood external scanner).

> **Status & headline note (`HISTORICAL_PRE_HARDENING / NEEDS_RERUN`):**
> - **Recorded conclusive fresh-parse range:** strictly **`1.78–2.08×`** vs C `-O3 -DNDEBUG` (7/10 Blood fresh-parse rows resolved `Faster`; 3/10 are `Inconclusive: Bimodal`). Recorded conclusive incremental range: **`1.23–1.37×`** vs C `-O3` (4/8 Blood rows resolved `Faster`).
> - **Excluded inconclusive endpoint:** `c_fresh_corpus_10x` is marked `Inconclusive (Bimodal)` by `bbench` (paired ratios `2.29×` rel / `2.40×` thin) and is **excluded** from the headline range; any higher upper endpoint drawn from its median ratio is withdrawn.
> - **Pre-hardening & unlocked runs:** All 9 C-vs-Blood suites in `results/v0.0.12/tree-sitter.json` are **historical pre-hardening measurements** (timed `bsitter` binaries are `324,208 B` / `317,080 B` vs `335,792 B` / `329,624 B` for the committed post-hardening source) captured **unlocked** (`locked: false` on 9/9 suites, `--max-load 2.0`, `load_1m` `0.24–0.90` — 8/9 suites above the `0.5` methodology cap; `27/36` rows `NOISY`). The committed hardened code is awaiting a **locked, quiet `v0.0.13` rerun** against both C builds (`-O3` and `-O3 -flto=thin`).

## Capabilities

- **`.bstb` v2 compact binary grammar format** (112-byte header, strict linear-time load validation, ABI 14 & 15): stores grammar name, zero-RLE `large_parse_table`, `small_parse_table_map` / `small_parse_table`, `symbol_metadata`, symbol & field names, field maps, `alias_sequences`, 6-byte `lex_modes` (`lex_state`, `external_lex_state`, `reserved_word_set_id`), parse actions with signed `dynamic_precedence`, deduplicated run-compressed ASCII + deduplicated Unicode `main_lex` and `keyword_lex` DFAs, external scanner `symbol_map` + `states`, ABI 15 `reserved_words`, and `primary_state_ids`. All four pre-extracted grammars are under 400 KiB (`739,777 B` total).
- **Load-time DoS & structural validation (`blood/table.blood`):**
  - Hard cap `MAX_LARGE_TABLE_CELLS = 16_777_216` on `large_state_count * symbol_count` (checked in both header validation and RLE decode), plus an RLE expansion-bound check (`expected_len <= (rle_len / 2) * 65535 + (rle_len & 1)`) and incremental `Vec.new<u16>()` growth (never pre-allocating `expected_len` from an untrusted header).
  - Rejects empty non-EOF lex accept states (`lex_mode` start states whose `accept_symbol` is neither `LEX_NO_ACCEPT` nor `SYM_EOF`).
  - Linear-time DFA & `small_parse_table` validation: because `.bstb` v2 deduplicates identical ASCII-run and Unicode-range slices across states (keeping `c.bstb` at `398,967 B`), `read_dfa` enforces `alen <= 128` and strictly increasing, non-overlapping ASCII runs per state (`O(sc * 128)` total) and verifies strictly increasing, non-overlapping Unicode ranges for every state slice in `O(uc + sc)` via prefix sums (preserving `dfa_range_action`'s binary-search precondition and all `.bstb` SHA-256s). `validate_and_expand_tables` tracks row starts and interior cells in a `row_state` table of length `small_table_len` so each distinct `small_parse_table` row offset is validated once (copied directly in dense mode when shared), overlapping rows are rejected, and rows exceeding `symbol_count` are rejected in `O(small_table_len)`.
- **Two-mode GLR parser (`det_stack` + lazy GSS):** runs on a flat deterministic `Vec<StackSlot>` while `version_count == 1 && eff_count == 1`, promotes lazily to a flat arena-indexed graph-structured stack (`blood/gss.blood`, `MAX_VERSION_COUNT = 6`, `MAX_VERSION_COUNT_OVERFLOW = 4`, `MAX_LINK_COUNT = 8`, persistent `IterTrail` for O(1) iterator cloning) on shift/reduce or reduce/reduce conflicts, and demotes back to `det_stack` once versions merge to a single unambiguous head. Both deterministic (`parse_core`) and GLR (`gss_run`) loops enforce `MAX_ZERO_WIDTH_STEPS = 4096` per byte position (falling back cleanly to `det_fail_parse` in deterministic mode and pausing the version in GLR mode) so crafted `.bstb` zero-width shift/reduce cycles cannot loop forever or OOM.
- **Keyword lexing & ABI 15 reserved words:** `keyword_capture_token` extraction with `keyword_lex` DFA and `reserved_word_set_id` filtering matching `libtree-sitter`.
- **External scanner support:** `@derive(Copy)` `ExtScanner` with enum dispatch (`ScannerKind { None, JavaScript }`), auto-selected by grammar name. Includes a 1:1 pure-Blood port of upstream `tree-sitter-javascript/src/scanner.c` (automatic semicolon insertion, template chars, ternary `?`, HTML comments, regex/JSX/hashbang/comment handling, `"C"`-locale character classes, BOM skip, and `is_at_included_range_start`). Per-node serialized scanner state storage and equality comparison are wired across GLR forks, reuse, and compaction.
- **32-byte `Node` with inline sparse `TSPoint` & cached visible child counts:** single-line nodes pay zero `PointExtent` overhead; nodes with `FLAG_HAS_NEWLINE` store a 4-`u32` `PointExtent` `(pad_row, pad_col, size_row, size_col)` inline in `tree.children` (plus optional 5th word for `ext_span_idx`/`lookahead_char`). Hidden internal nodes cache their visible child count (`FLAG_HAS_VIS_COUNT`) inline in `tree.children` for O(1) root/child counting. Split `FLAG_FRAGILE_LEFT` / `FLAG_FRAGILE_RIGHT` match `libtree-sitter` fragility semantics.
- **Persistent copy-on-write edits & generational suffix compaction:** `tree_edit_cow_with` clones only the O(log N) edited spine, keeping prior persistent roots immutable (`parse_incremental_from` preserves old roots; `parse_core` always sets `first_new = tree.nodes.len()` even on fresh-fallback parses into an existing arena; `persist-edit` checks an FNV-1a hash of the entire frozen prefix before and after both `parser_edit_tree` and `parse_incremental_from`). When prior snapshots are not retained (`parse_incremental`), `tree_compact_suffix` compacts only live nodes allocated after the frozen `base_nodes` / `base_children` watermark into reusable scratch buffers, avoiding full-tree compaction pauses and keeping incremental peak RSS below or near C.
- **Day-Stout-Warren repeat-tree balancing:** `compress_repeat` / `balance_tree` keep repetition spines balanced for O(log N) incremental reparsing.

## Layout

| Path | Lines | Role |
|---|---:|---|
| `blood/package.blood` | 5 | Standalone package manifest (`name: "bsitter"`, `deps: []`, zero `unsafe`) |
| `blood/table.blood` | 1,102 | `.bstb` v2 loader & strict linear-time bounds/overflow/DoS validator (`MAX_LARGE_TABLE_CELLS`, incremental RLE decode, empty non-EOF start check, prefix-sum range validation, single-pass `small_parse_table` validation), dense parse-table expansion (up to 1,048,576 entries) + small-table fallback, field maps, alias sequences, keyword/reserved-word & external-scanner metadata, `lang_lookup` |
| `blood/tree.blood` | 1,617 | Flat arena-indexed CST (`32 B` `Node`, `CHILD_COUNT_WIDE` overflow prefix), inline sparse `PointExtent`, `FLAG_HAS_VIS_COUNT`, split `FLAG_FRAGILE_LEFT`/`FLAG_FRAGILE_RIGHT`, persistent COW `tree_edit_cow_with`, `tree_compare` (with repetition flattening), `tree_compact`, and generational `tree_compact_suffix` |
| `blood/gss.blood` | 619 | Flat arena-indexed GLR graph-structured stack (`Gss`, `StackNode`, `StackLink`, `StackHead`, persistent `IterTrail`, iterative LIFO merge worklist) |
| `blood/scanner.blood` | 527 | UTF-8 decoder, `ExtLexer`, `ExtScanner`, and pure-Blood port of `tree-sitter-javascript/src/scanner.c` |
| `blood/parser.blood` | 2,164 | 128-entry ASCII DFA lexer + Unicode range fallback, keyword/reserved-word lexing, cached-token lookahead, `ReusableNode` cursor, two-mode deterministic/GLR parser with `MAX_ZERO_WIDTH_STEPS` progress guards, dynamic precedence & `tree_compare` tie-breaking, DSW balancing, `parse_fresh` / `parse_incremental` / `parse_incremental_from` |
| `blood/sexp.blood` | 289 | Iterative `write_sexp_root` (matching `ts_node_string`) and `write_points_root` (`(row,col)-(row,col)` coordinates for every visible node) |
| `blood/main.blood` | 542 | CLI (`sexp`, `stats`, `points`, `fresh`, `inc`, `inc-sexp`, `edit-sexp`, `edit-points`, `persist-edit` with frozen-prefix FNV-1a verification, `inc-info`) |
| `c/main.c` | 285 | Matching C oracle/benchmark driver linked against upstream `libtree-sitter` (supports `-Dtree_sitter_json=<fn>`, `-DTS_ALLOC_MIMALLOC`, and `-DTS_ALLOC_BUMP` via `ts_set_allocator`; includes `points` and `edit-points`) |
| `c/arena.h` | 235 | 16-byte-aligned growing chunked bump arena (4 MiB initial, doubles to 64 MiB cap, in-place tail `realloc`, optional ASan manual poisoning + 16 B redzones) for the `-DTS_ALLOC_BUMP` control arm |
| `run.sh` | 375 | Reproducible POSIX runner: fetches exact pinned upstream commits (incl. `mimalloc` `v2.5.5`), builds all 7 arms + ASan/UBSan bump check, verifies `0 %zmm` and parity, and runs locked ABBA `bbench` suites (`MAX_LOAD_LIST=0.5`) |
| `data/extract_tables.py` | 1,024 | Extracts upstream `parser.c` (ABI 14 & 15) into `.bstb` v2 with zero-RLE `large_table`, deduplicated ASCII DFA run compression, and deduplicated Unicode ranges |
| `../../tools/gen_ts_json.blood` | 175 | Deterministic generator for `bench_1mb.json` (`1,055,225 B`, SHA-256 `7782d93acb0b7b9209a35e0412bcda5fe9d1a445924ca38cea91928d61901ac5`) |
| `data/build_corpus.py` | 226 | Pinned, SHA-256-verified assembler for `bench_c.c` (13 files, `344,251 B`) and `bench_js.js` (27 files, `1,245,037 B`) from `$TS_REF` or `--fetch` |
| `data/verify.py` | 545 | Parity, `TSPoint`, `persist-edit` (including fresh-fallback frozen-prefix checks), random-edit, invalid-input, malformed-`.bstb` v2 (`37` cases), DoS progress/linear guard (`6` cases), and `BLOOD_RT_SCRUB=1` verifier |
| `data/json.bstb` | — | Pre-extracted `tree-sitter-json` v2 (`4,133 B`, SHA-256 `836325cb55c2ee1c788c629862d369a37073750ea924b772d076272e7826c194`) |
| `data/regex.bstb` | — | Pre-extracted `tree-sitter-regex` v2 (`17,851 B`, SHA-256 `010923beefa20d6003d64523a89fdb0021cbebcb858a90db80098d6ee71e233e`; parity-only, not timed) |
| `data/c.bstb` | — | Pre-extracted `tree-sitter-c` v2 (`398,967 B`, SHA-256 `0159e213550729ea9f6ce61d51901603b334d9fef1c2546fcb6c1cb7d211398b`) |
| `data/javascript.bstb` | — | Pre-extracted `tree-sitter-javascript` v2 (`318,826 B`, SHA-256 `f044145229a4d5a8fec5f123d9079873bcbea784f0629d91a457e6cc320f2774`) |
| `bench.toml` | — | Reproducible build, fixture, and workload specification |

## Build

Run `./run.sh` for the full reproducible build, ASan/UBSan check, parity verification, and locked ABBA `bbench` pipeline (override `BLOOD_BIN`, `BBENCH_BIN`, `TS_REF`, `MAX_LOAD_LIST`). All paths to external upstream checkouts are parameterized via `$TS_REF` (shallow clones of the pinned commits listed below).

```sh
export BLOOD_CPU=x86-64-v3 BLOOD_JOBS=3
mkdir -p out data/generated

# Blood (0 unsafe, default overflow checks) — single binary serves all 4 grammars
(cd blood && blood --db ../out/db-tree-sitter load .)
(cd blood && blood --db ../out/db-tree-sitter check . && blood --db ../out/db-tree-sitter lint .)
(cd blood && blood --db ../out/db-tree-sitter build --release bsitter.main -o ../out/bsitter-rel)
(cd blood && blood --db ../out/db-tree-sitter build --release --opt 3 bsitter.main -o ../out/bsitter-o3)
(cd blood && blood --db ../out/db-tree-sitter build --release --lto=thin bsitter.main -o ../out/bsitter-thin)

# Optional: re-extract .bstb v2 tables from upstream grammars under $TS_REF
python3 data/extract_tables.py "$TS_REF/tree-sitter-json/src/parser.c" data/json.bstb
python3 data/extract_tables.py "$TS_REF/tree-sitter-regex/src/parser.c" data/regex.bstb
python3 data/extract_tables.py "$TS_REF/tree-sitter-c/src/parser.c" data/c.bstb
python3 data/extract_tables.py "$TS_REF/tree-sitter-javascript/src/parser.c" data/javascript.bstb

# Generate 1 MiB JSON fixture
blood run ../../tools/gen_ts_json.blood -- data/generated/bench_1mb.json 1048576

# Assemble pinned C (13 files, 344,251 B) and JS (27 files, 1,245,037 B) corpora
# (uses $TS_REF clones, or pass --fetch to download pinned raw files from GitHub;
#  verifies exact byte lengths and SHA-256 digests against the receipt)
python3 data/build_corpus.py --ref "$TS_REF" --out data/generated

# C rivals — release (-O3 -DNDEBUG -march=x86-64-v3)
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-json/src" \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-json/src/parser.c" c/main.c -o out/ts_json
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-regex/src" -Dtree_sitter_json=tree_sitter_regex \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-regex/src/parser.c" c/main.c -o out/ts_regex
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-c/src" -Dtree_sitter_json=tree_sitter_c \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-c/src/parser.c" c/main.c -o out/ts_c
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-javascript/src" -Dtree_sitter_json=tree_sitter_javascript \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-javascript/src/parser.c" \
  "$TS_REF/tree-sitter-javascript/src/scanner.c" c/main.c -o out/ts_js

# C rivals — ThinLTO (-O3 -DNDEBUG -flto=thin -march=x86-64-v3)
clang-23 -O3 -DNDEBUG -flto=thin -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-json/src" \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-json/src/parser.c" c/main.c -o out/ts_json_lto
clang-23 -O3 -DNDEBUG -flto=thin -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-c/src" -Dtree_sitter_json=tree_sitter_c \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-c/src/parser.c" c/main.c -o out/ts_c_lto
clang-23 -O3 -DNDEBUG -flto=thin -march=x86-64-v3 -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-javascript/src" -Dtree_sitter_json=tree_sitter_javascript \
  "$TS_REF/tree-sitter/lib/src/lib.c" "$TS_REF/tree-sitter-javascript/src/parser.c" \
  "$TS_REF/tree-sitter-javascript/src/scanner.c" c/main.c -o out/ts_js_lto

# C allocator control arms via ts_set_allocator (ThinLTO, x86-64-v3)
# 1. Single-file mimalloc v2.5.5 (leave MI_MALLOC_OVERRIDE undefined; mimalloc checks #ifdef)
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -UMI_MALLOC_OVERRIDE \
  -I"$TS_REF/mimalloc/include" -c "$TS_REF/mimalloc/src/static.c" -o out/mimalloc_lto.o
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -DTS_ALLOC_MIMALLOC \
  -I"$TS_REF/mimalloc/include" -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-json/src" "$TS_REF/tree-sitter/lib/src/lib.c" \
  "$TS_REF/tree-sitter-json/src/parser.c" c/main.c out/mimalloc_lto.o -lpthread -o out/ts_json_lto_mimalloc
# 2. 16B-aligned chunked bump arena (c/arena.h; fresh deletes parser+tree and resets arena each iter; inc appends without freeing)
clang-23 -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -DTS_ALLOC_BUMP \
  -I"$TS_REF/tree-sitter/lib/include" -I"$TS_REF/tree-sitter/lib/src" \
  -I"$TS_REF/tree-sitter-json/src" "$TS_REF/tree-sitter/lib/src/lib.c" \
  "$TS_REF/tree-sitter-json/src/parser.c" c/main.c -o out/ts_json_lto_bump
# (Same flags for ts_c_lto_{mimalloc,bump} and ts_js_lto_{mimalloc,bump}; see ./run.sh for the full reproducible pipeline.)
```

Stripped ELF binary sizes for the binaries recorded in `results/v0.0.12/tree-sitter.json` (Linux `x86-64-v3`, `libc.so.6` only, **`0 %zmm`** verified via `objdump -d` on every binary):

| Binary | File bytes | Stripped bytes | `.text` bytes | Note |
|---|---:|---:|---:|---|
| `bsitter-rel` (`--release`) | 324,208 | 324,136 | 268,890 | Single binary (loads `.bstb` at runtime) |
| `bsitter-thin` (`--lto=thin`) | 317,080 | 317,008 | 262,690 | Single binary (loads `.bstb` at runtime) |
| `ts_json` (`-O3 -DNDEBUG`) | 248,984 | 227,930 | 184,761 | Includes compiled `tree-sitter-json` |
| `ts_json_lto` (`-flto=thin`) | 135,800 | 125,481 | 97,568 | Includes compiled `tree-sitter-json` |
| `ts_c` (`-O3 -DNDEBUG`) | 868,808 | 846,428 | 243,113 | Includes compiled `tree-sitter-c` |
| `ts_c_lto` (`-flto=thin`) | 757,744 | 748,071 | 156,032 | Includes compiled `tree-sitter-c` |
| `ts_js` (`-O3 -DNDEBUG`) | 668,192 | 645,739 | 210,281 | Includes compiled `tree-sitter-javascript` + `scanner.c` |
| `ts_js_lto` (`-flto=thin`) | 573,752 | 547,396 | 123,072 | Includes compiled `tree-sitter-javascript` + `scanner.c` |

*(After the DoS-hardening and `persist-edit` frozen-prefix hash additions, the re-verified `blood 0.0.12` binaries are `335,792 B` file / `335,720 B` stripped / `279,514 B` `.text` for `bsitter-rel` and `329,624 B` / `329,552 B` / `274,274 B` for `bsitter-thin`, both `0 %zmm`. See `hardening_reverify` in `results/v0.0.12/tree-sitter.json`: the paired A/B check recorded `+0.28%` to `+0.72%` instructions, but **all 7/7 paired A/B wall-clock verdicts are `Inconclusive`** (`Noisy` or `Bimodal`) and the C-vs-Blood comparison was **not** rerun. Because of this, the timed results below are **historical pre-hardening measurements**, not measurements of the committed source; the committed hardened code awaits a locked, quiet `v0.0.13` rerun.)*

## Upstream Commits & Pinned Corpus Recipe

All upstream repositories are pinned to exact commits under `$TS_REF`:

- `tree-sitter`: `https://github.com/tree-sitter/tree-sitter` @ `dd909459af39a0dabdbbf3762626f5bbd10bd7bb`
- `tree-sitter-json` (ABI 14): `https://github.com/tree-sitter/tree-sitter-json` @ `254c42a6476413b776221e03982ac8ae159eeb72`
- `tree-sitter-regex` (ABI 15): `https://github.com/tree-sitter/tree-sitter-regex` @ `b2ac15e27fce703d2f37a79ccd94a5c0cbe9720b`
- `tree-sitter-c` (ABI 15): `https://github.com/tree-sitter/tree-sitter-c` @ `b780e47fc780ddc8da13afa35a3f4ed5c157823d`
- `tree-sitter-javascript` (ABI 15): `https://github.com/tree-sitter/tree-sitter-javascript` @ `58404d8cf191d69f2674a8fd507bd5776f46cb11`
- `lodash`: `https://github.com/lodash/lodash` @ `2b5e6f7399a7b48005140b5d5c6bc6c0e62919a8`
- `acorn`: `https://github.com/acornjs/acorn` @ `9e3a9ebf2e4d94bb74dc8fcbd3804654c59c85a8`
- `lua`: `https://github.com/lua/lua` @ `febad3d2559631411aaa9916597617ed5a76a185`
- `mimalloc` (`v2.5.5`, dereferenced tag commit): `https://github.com/microsoft/mimalloc` @ `20b6189728baa066d555ab39982275c861b27994`

Key pinned standalone/example files:

| File (under `$TS_REF`) | Bytes | SHA-256 |
|---|---:|---|
| `tree-sitter-c/examples/cluster.c` | 216,674 | `6be2385d2c5cc453479e99dc89e881e58d5cca6f4bbb08198bc09af3931d8486` |
| `lodash/lodash.js` | 545,953 | `9bd765def21a6704a6d7e54ecf76004811ba7df19b387b60e04740785794e376` |
| `tree-sitter-javascript/examples/jquery.js` | 247,351 | `140ff438eaaede046f1ceba27579d16dc980595709391873fa9bf74d7dbe53ac` |
| `tree-sitter-javascript/examples/text-editor-component.js` | 151,531 | `abe4f0e324382be35a6c11a659d3de1133017178f9a45113502f345cee00f76a` |

The concatenated C and JS corpora are assembled by `data/build_corpus.py` by concatenating the exact file lists below in order with a single `LF` (`\n`, `0x0a`) appended after each file. (Run `python3 data/build_corpus.py --ref "$TS_REF" --out data/generated`, or pass `--fetch` without cloning. Output is placed in the gitignored `data/generated/` directory; historical `v0.0.12` receipt commands pointed to `benches/tree-sitter/data/` directly.)

- **`bench_c.c`** (13 files, `344,238 B` raw + 13 `LF` = **`344,251 B`**, SHA-256 `396e0618e38856f24b7f3a0c618d6d7c65fe17ee9cfa3c3f90392470182d51d4`):
  1. `tree-sitter-c/examples/cluster.c`
  2. `tree-sitter-c/examples/malloc.c`
  3. `tree-sitter-c/examples/parser.c`
  4. `tree-sitter-javascript/src/scanner.c`
  5. `tree-sitter/lib/src/get_changed_ranges.c`
  6. `tree-sitter/lib/src/lib.c`
  7. `tree-sitter/lib/src/point.c`
  8. `tree-sitter/lib/src/tree.c`
  9. `lua/ldump.c`
  10. `lua/llex.c`
  11. `lua/lmem.c`
  12. `lua/lzio.c`
  13. `lua/onelua.c`
- **`bench_js.js`** (27 files, `1,245,010 B` raw + 27 `LF` = **`1,245,037 B`**, SHA-256 `7c1ea6952c8a6da90950c64329cfba8589d2cdf9e8d7391a55394e17fbaaffe0`):
  1. `tree-sitter-javascript/examples/jquery.js`
  2. `tree-sitter-javascript/examples/text-editor-component.js`
  3. `tree-sitter-javascript/grammar.js`
  4. `tree-sitter-c/grammar.js`
  5. `tree-sitter-json/grammar.js`
  6. `tree-sitter-regex/grammar.js`
  7. All 20 top-level `acorn/acorn/src/*.js` files in lexicographic order: `expression.js`, `identifier.js`, `index.js`, `location.js`, `locutil.js`, `lval.js`, `node.js`, `options.js`, `parseutil.js`, `regexp.js`, `scope.js`, `scopeflags.js`, `state.js`, `statement.js`, `tokencontext.js`, `tokenize.js`, `tokentype.js`, `unicode-property-data.js`, `util.js`, `whitespace.js`
  8. `lodash/lodash.js`

## Parity & Verification

Verified for both `bsitter-rel` and `bsitter-thin` against upstream C `libtree-sitter`:

| Gate | Result |
|---|---|
| `tree-sitter-json` corpus (`sexp` + `stats` + `points`) | **7 / 7** byte-identical |
| `tree-sitter-regex` corpus (`sexp` + `stats` + `points`) | **37 / 37** byte-identical (parity-only; not timed) |
| `tree-sitter-c` corpus (`sexp` + `stats` + `points`) | **85 / 85** byte-identical |
| `tree-sitter-javascript` corpus (`sexp` + `stats` + `points`) | **115 / 115** valid byte-identical (1 / 1 `:error` test flagged `has_error=1` on both) |
| Tricky valid JSON inputs (BOM, UTF-8, escapes, comment-like strings, numbers, deep nesting, trailing comments, multi-root, whitespace, only-comment) | **11 / 11** byte-identical (`sexp` + `stats` + `points`) |
| `bench_1mb.json` (`1,055,225 B`, 488,824 visible / 244,412 named) | **PASS** (`sexp` `3,430,242 B`, SHA-256 `a0cbbfb4207ea6e94408b3753859c68114a61ddec4b14e3529dd758551d83add`) |
| `tree-sitter-json/package-lock.json` (`53,586 B`, 11,549 visible / 5,266 named) | **PASS** (`sexp` `73,180 B`, SHA-256 `4965f814b082e52f6b839957964af551b09563965ebaa3e87bdaf6f78c25424b`) |
| Real C files (`13` valid files, `344,238 B`: `cluster.c`, `malloc.c`, `parser.c`, `scanner.c`, 4 `tree-sitter/lib/src/*.c`, 5 `lua/*.c`) + concatenated `bench_c.c` (`344,251 B`) | **13 / 13** + `bench_c.c` byte-identical (`sexp` + `stats` + `points`); `cluster.c` re-verified post-hardening |
| Real JS files (`27` valid files, `1,245,010 B`: `lodash.js`, `jquery.js`, `text-editor-component.js`, 20 `acorn/src/*.js`, 4 `grammar.js`) + concatenated `bench_js.js` (`1,245,037 B`) | **27 / 27** + `bench_js.js` byte-identical (`sexp` + `stats` + `points`); `lodash.js` re-verified post-hardening |
| 1-byte incremental reuse | JSON `1 MiB` (368,204 tokens): start `1/21`, mid `1/35`, end `1/23` lexed/reused; C `cluster.c` (26,519 tokens): mid `11/52`; JS `lodash.js` (46,325 tokens): mid `1/60` |
| Random valid edits (`edit-sexp` + `edit-points` + `persist-edit` with full frozen-prefix FNV-1a hash check) | JSON **100 / 100** (+ 3/3 wide-array fallback valid→error / error→valid / valid→valid), C **50 / 50** (+ `cluster.c` valid & fallback-to-error), JS **50 / 50** (+ `lodash.js` valid & fallback-to-error, plus multi-line ASI/template/ternary/HTML-comment insert+delete) |
| Random arbitrary/malformed JSON byte edits | **50 / 50** (`inc == fresh`, `has_error` parity, `persist-edit`) |
| Invalid JSON negative controls | **9 / 9** flagged `has_error=1` on both |
| Long chained 1-byte edits (exercising generational suffix compaction) | JSON **25,000**, C **5,000**, JS **5,000** — stdout + final `sexp` byte-identical to C |
| Malformed `.bstb` v2 negative controls (header/version/ABI/bounds/flags/truncation/trailing, zero-RLE decompression bombs including 112-byte `large_rle_len=0` & `4097×4096` & under-cap `rle_len=0` & short RLE expansion, empty non-EOF lex start state, overlapping/unsorted/>128 ASCII runs, overlapping/unsorted Unicode ranges, overlapping `small_parse_table` rows, `> symbol_count` small row) | **37 / 37** rejected with `BadTable` (both `rel` and `thin`) |
| DoS progress & linear-validation guards (minimal accept, `det` zero-width reduce cycle, `det` zero-width shift cycle, EOF-lex zero-width shift cycle, shared `small_parse_table` offset non-dense `2000×600` & dense) | **6 / 6** bounded cleanly within 5 s with `has_error=1` (both `rel` and `thin`) |
| Unsupported external scanner grammar name | **PASS** (clean exit 1) |
| `BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1` (fresh + incremental) | **PASS** across JSON, C, and JS (both `rel` and `thin`) |
| `blood lint` / `unsafe` / `@intrinsic` / `dbg(` / `TODO` / `FIXME` | **0** findings, **0** occurrences |

## Benchmark Results

Measured with `bbench 0.1.0` (`--hw --warmup 3 --runs 10 --max-load 2.0 --order abba --verify --json`) on Linux `x86_64` (AMD EPYC 9554P, 8 vCPU, 31 GiB RAM, kernel `7.0.0-linux-vm`, GLIBC 2.39, `perf_event_paranoid=1`). Tier: **idiomatic-safe (0 `unsafe`)**. All 4 implementations matched exact stdout BLAKE3 on all 9 workloads (the `tree-sitter-regex` grammar is parity-tested `37/37` and not timed). Full raw `bbench.v1` receipts (all 9 suites) are stored in `../../results/v0.0.12/tree-sitter.json`.

> **Receipt integrity, host noise & redactions:**
> - **Host locking & `NOISY` warnings:** All **9 / 9** suites ran with `locked: false` (shared VM host, 1-minute load average `0.24–0.90`, all under `--max-load 2.0`). Across the **36** result rows (9 suites × 4 binaries), **27 / 36** carry a `NOISY:` warning (`26 / 36` have `CV > 10%`, plus `js_fresh_corpus_5x` `blood-bsitter-thin` at `9.8%` CV with 2 outliers beyond `Q3 + 3×IQR`), and **32 / 36** carry at least one warning (`NOISY:` and/or statistical outlier).
> - **Conclusive vs `Inconclusive` verdicts:** Only **11 / 18** Blood rows are marked `Faster` by `bbench` (0 `Slower`). The remaining **7 / 18** Blood rows and **9 / 9** `c-libtree-sitter-lto` rows (**16 / 27** non-baseline rows total) are marked `Inconclusive` (reason listed explicitly in each row and summary below). Only conclusive `Faster` rows are bolded or included in the headline range.
> - **Pre-hardening receipt & stale files:** These 9 suites measure the **pre-hardening** binaries (`324,208 B` / `317,080 B`), not the committed hardened source (`335,792 B` / `329,624 B`). Also note that 8/9 suites ran above the `0.5` methodology load cap (only `json_fresh_1mb_10x` was `0.24`). Standalone earlier receipts `results/v0.0.12/tree-sitter-{fresh,inc-1k,inc-20k}.json` (recorded at load `1.74–1.80` without PMU counters) are superseded and must not be cited.
> - **Redactions:** Host-specific checkout paths in `results/v0.0.12/tree-sitter.json` (`suites[*].results[*].command`, 16 occurrences across 4 suites referencing `cluster.c` and `lodash.js`), `bench.toml`, and `BUILD.md` were normalized to `$TS_REF`, and kernel strings were normalized to `7.0.0-linux-vm` in `BUILD.md` and `results/v0.0.12/tree-sitter.json`. No timing, parity, PMU, warning, or binary-size fields were modified.

### Summary of `Inconclusive` Rows (16 / 27 non-baseline)

- **Blood `Inconclusive` (7 / 18):**
  - `json_inc_1byte_20000x`: `blood-bsitter-rel` (`Inconclusive: Bimodal`, 1.24x), `blood-bsitter-thin` (`Inconclusive: Bimodal`, 1.25x)
  - `c_fresh_corpus_10x`: `blood-bsitter-rel` (`Inconclusive: Bimodal`, 2.29x), `blood-bsitter-thin` (`Inconclusive: Bimodal`, 2.40x)
  - `c_inc_1byte_10000x`: `blood-bsitter-rel` (`Inconclusive: Bimodal`, 1.26x), `blood-bsitter-thin` (`Inconclusive: Noisy`, 1.23x)
  - `js_fresh_lodash_10x`: `blood-bsitter-rel` (`Inconclusive: Bimodal`, 1.97x)
- **`c-libtree-sitter-lto` `Inconclusive` (9 / 9 vs C `-O3`):**
  - `OverlappingCi` (2): `json_fresh_1mb_10x` (0.97x), `json_inc_1byte_1000x` (0.96x)
  - `Bimodal` (3): `json_inc_1byte_20000x` (1.07x), `c_fresh_corpus_10x` (0.91x), `js_fresh_lodash_10x` (1.03x)
  - `Noisy` (4): `c_fresh_cluster_10x` (1.08x), `c_inc_1byte_10000x` (1.05x), `js_fresh_corpus_5x` (1.02x), `js_inc_1byte_10000x` (1.01x)

### JSON (`bench_1mb.json`, `1,055,225 B`)

#### Fresh parse × 10 (load `0.24`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Branch miss | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 978.12 ± 41.19 ms | [952.12 .. 1029.12] | 953.33 / 24.47 ms | 33.63 MiB | 8.01B | 3.48B | 2.30 | 2.92M | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 1003.09 ± 24.54 ms | [985.03 .. 1077.53] | 981.66 / 23.50 ms | 33.52 MiB | 8.00B | 3.60B | 2.22 | 3.12M | 0.97x Inconclusive (OverlappingCi, p=0.27) |
| `blood-bsitter-rel` | **499.24 ± 29.86 ms** | [475.91 .. 649.72] | 471.12 / 27.10 ms | 50.20 MiB | 6.26B | 1.72B | 3.65 | 436.7K | **1.89x** [1.64..2.06] Faster (p<0.001) |
| `blood-bsitter-thin` | 524.32 ± 23.64 ms | [475.00 .. 540.58] | 489.52 / 33.93 ms | 50.20 MiB | 6.26B | 1.73B | 3.62 | 497.1K | **1.91x** [1.86..1.96] Faster (p<0.001) |

#### Incremental 1-byte edit × 1,000 at offset `527685` (load `0.61`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Branch miss | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 90.79 ± 2.74 ms | [88.14 .. 103.36] | 71.40 / 22.03 ms | 33.74 MiB | 888.4M | 258.1M | 3.44 | 370.5K | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 94.70 ± 1.08 ms | [93.24 .. 95.70] | 72.66 / 22.60 ms | 33.70 MiB | 887.7M | 267.9M | 3.31 | 415.8K | 0.96x Inconclusive (OverlappingCi, p=0.72) |
| `blood-bsitter-rel` | 70.00 ± 4.04 ms | [67.28 .. 79.05] | 55.34 / 17.54 ms | **26.70 MiB** | 697.8M | 198.7M | 3.51 | 91.6K | **1.31x** [1.19..1.54] Faster (p<0.01) |
| `blood-bsitter-thin` | **66.87 ± 1.54 ms** | [65.42 .. 68.53] | 49.66 / 15.10 ms | **26.70 MiB** | 698.0M | 187.7M | 3.72 | 96.2K | **1.37x** [1.31..1.58] Faster (p<0.01) |

#### Incremental 1-byte edit × 20,000 at offset `527685` (load `0.64`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Δ19k µs/edit | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 200.74 ± 31.99 ms | [170.22 .. 248.89] | 182.34 / 25.51 ms | 33.74 MiB | 2.17B | 656.7M | 3.30 | 5.79 µs | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 179.20 ± 12.41 ms | [167.16 .. 215.16] | 156.91 / 24.41 ms | 33.67 MiB | 2.16B | 578.3M | 3.74 | 4.45 µs | 1.07x Inconclusive (Bimodal, p=0.25) |
| `blood-bsitter-rel` | 144.11 ± 5.58 ms | [139.42 .. 172.93] | 129.05 / 15.95 ms | **26.70 MiB** | 1.99B | 469.6M | 4.23 | 3.90 µs | 1.24x [1.17..1.68] Inconclusive (Bimodal, p<0.01) |
| `blood-bsitter-thin` | 142.94 ± 4.29 ms | [139.09 .. 152.65] | 126.40 / 14.99 ms | **26.70 MiB** | 1.98B | 465.1M | 4.26 | 4.00 µs | 1.25x [1.19..1.69] Inconclusive (Bimodal, p<0.01) |

### C (`tree-sitter-c`, ABI 15, GLR + keyword lexing)

#### Fresh parse `cluster.c` (`216,674 B`) × 10 (load `0.70`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Branch miss | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 145.00 ± 4.45 ms | [138.62 .. 149.82] | 142.22 / 3.02 ms | 5.85 MiB | 1.32B | 515.9M | 2.56 | 2.50M | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 135.15 ± 8.00 ms | [126.16 .. 142.16] | 131.56 / 2.50 ms | 5.79 MiB | 1.32B | 482.6M | 2.74 | 2.26M | 1.08x Inconclusive (Noisy, p=0.82) |
| `blood-bsitter-rel` | 76.11 ± 2.42 ms | [74.68 .. 90.39] | 69.87 / 7.44 ms | 9.95 MiB | 912.2M | 258.6M | 3.53 | 939.0K | **1.78x** [1.60..1.98] Faster (p<0.001) |
| `blood-bsitter-thin` | **75.51 ± 2.03 ms** | [73.21 .. 78.65] | 68.27 / 5.52 ms | 9.95 MiB | 908.3M | 253.7M | 3.58 | 958.6K | **1.90x** [1.77..2.01] Faster (p<0.001) |

#### Fresh parse `bench_c.c` (13 files, `344,251 B`) × 10 (load `0.72`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Branch miss | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 345.09 ± 21.63 ms | [306.37 .. 381.23] | 339.79 / 4.98 ms | 8.85 MiB | 2.39B | 1.25B | 1.92 | 4.43M | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 371.30 ± 47.23 ms | [304.07 .. 404.70] | 364.48 / 5.43 ms | 8.79 MiB | 2.39B | 1.33B | 1.79 | 4.77M | 0.91x Inconclusive (Bimodal, p=0.74) |
| `blood-bsitter-rel` | 147.15 ± 9.05 ms | [138.89 .. 161.12] | 137.94 / 10.97 ms | 15.08 MiB | 1.64B | 506.4M | 3.23 | 1.82M | 2.29x [1.95..2.59] Inconclusive (Bimodal, p<0.001) |
| `blood-bsitter-thin` | 157.06 ± 15.00 ms | [138.71 .. 178.39] | 145.17 / 11.53 ms | 15.08 MiB | 1.63B | 520.6M | 3.13 | 1.78M | 2.40x [1.57..2.61] Inconclusive (Bimodal, p<0.001) |

#### Incremental 1-byte edit `cluster.c` × 10,000 at offset `114551` (load `0.79`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | ~µs/edit | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 144.14 ± 11.02 ms | [135.77 .. 161.07] | 140.87 / 3.00 ms | 5.88 MiB | 1.73B | 509.9M | 3.39 | 12.96 µs | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 129.79 ± 4.94 ms | [125.14 .. 158.46] | 126.05 / 3.51 ms | 5.79 MiB | 1.73B | 463.6M | 3.73 | 11.63 µs | 1.05x Inconclusive (Noisy, p=0.37) |
| `blood-bsitter-rel` | 114.39 ± 3.03 ms | [111.75 .. 120.39] | 111.47 / 4.50 ms | 7.33 MiB | 1.68B | 404.4M | 4.14 | 10.68 µs | 1.26x [1.17..1.43] Inconclusive (Bimodal, p<0.001) |
| `blood-bsitter-thin` | 112.68 ± 3.17 ms | [109.34 .. 136.58] | 108.28 / 3.50 ms | 7.33 MiB | 1.66B | 397.5M | 4.18 | 10.51 µs | 1.23x [1.09..1.41] Inconclusive (Noisy, p=0.02) |

### JavaScript (`tree-sitter-javascript`, ABI 15, GLR + keywords + reserved words + external scanner)

#### Fresh parse `lodash.js` (`545,953 B`) × 10 (load `0.82`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Branch miss | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 292.50 ± 32.70 ms | [266.80 .. 399.31] | 285.82 / 6.51 ms | 9.32 MiB | 1.94B | 1.05B | 1.85 | 3.21M | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 287.80 ± 23.06 ms | [265.70 .. 336.02] | 281.21 / 6.34 ms | 9.16 MiB | 1.94B | 1.02B | 1.90 | 3.37M | 1.03x Inconclusive (Bimodal, p=0.28) |
| `blood-bsitter-rel` | 154.81 ± 6.31 ms | [144.67 .. 158.70] | 143.27 / 11.50 ms | 13.70 MiB | 1.87B | 518.1M | 3.61 | 1.30M | 1.97x [1.76..2.39] Inconclusive (Bimodal, p<0.001) |
| `blood-bsitter-thin` | **146.79 ± 8.25 ms** | [139.81 .. 182.93] | 138.76 / 8.99 ms | 13.70 MiB | 1.84B | 504.9M | 3.64 | 1.39M | **2.04x** [1.85..2.39] Faster (p<0.001) |

#### Fresh parse `bench_js.js` (27 files, `1,245,037 B`) × 5 (load `0.85`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | Branch miss | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 556.63 ± 16.45 ms | [532.67 .. 627.82] | 533.07 / 19.90 ms | 28.82 MiB | 3.48B | 1.95B | 1.79 | 6.44M | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 544.14 ± 32.52 ms | [513.22 .. 630.74] | 523.69 / 19.01 ms | 28.69 MiB | 3.48B | 1.92B | 1.81 | 6.28M | 1.02x Inconclusive (Noisy, p=0.59) |
| `blood-bsitter-rel` | 284.10 ± 12.00 ms | [268.80 .. 296.92] | 253.90 / 30.71 ms | 43.08 MiB | 2.95B | 924.6M | 3.19 | 2.81M | **1.98x** [1.83..2.24] Faster (p<0.001) |
| `blood-bsitter-thin` | **268.80 ± 5.03 ms** | [263.18 .. 293.26] | 242.18 / 28.61 ms | 43.08 MiB | 2.90B | 885.6M | 3.27 | 2.82M | **2.08x** [1.85..2.35] Faster (p<0.001) |

#### Incremental 1-byte edit `lodash.js` × 10,000 at offset `302803` (load `0.90`, `locked: false`)

| Implementation | Median ± MAD | 95% CI | CPU (usr / sys) | Peak RSS | Insns | Cycles | IPC | ~µs/edit | vs C (`-O3`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `c-libtree-sitter` | 152.27 ± 9.53 ms | [143.09 .. 169.97] | 145.41 / 6.07 ms | 9.32 MiB | 1.76B | 531.2M | 3.32 | 12.30 µs | 1.00x (baseline) |
| `c-libtree-sitter-lto` | 149.67 ± 3.42 ms | [146.92 .. 159.41] | 144.35 / 6.00 ms | 9.22 MiB | 1.75B | 524.0M | 3.34 | 12.09 µs | 1.01x Inconclusive (Noisy, p=0.47) |
| `blood-bsitter-rel` | 123.63 ± 5.64 ms | [118.36 .. 135.85] | 116.37 / 6.48 ms | **8.95 MiB** | 1.80B | 422.9M | 4.25 | 10.82 µs | **1.23x** [1.16..1.32] Faster (p<0.01) |
| `blood-bsitter-thin` | **121.92 ± 1.72 ms** | [118.59 .. 125.31] | 116.41 / 5.32 ms | **8.95 MiB** | 1.79B | 418.9M | 4.27 | **10.72 µs** | **1.25x** [1.18..1.42] Faster (p<0.001) |

*(C and JS `~µs/edit` subtract `fresh_10x / 10` from the 10,000-edit median; JSON `Δ19k µs/edit` subtracts the 1,000-edit median from the 20,000-edit median and divides by 19,000.)*

## Why `bsitter` Is Faster — and Honest Remaining Gaps

Across the **conclusive** `bbench` `Faster` rows (**11 / 18** Blood rows) in this **historical pre-hardening, unlocked** receipt, `bsitter` records strictly **1.78–2.08×** faster fresh parsing (7/10 rows) and **1.23–1.37×** faster incremental editing (4/8 rows) versus C `libtree-sitter` (`-O3 -DNDEBUG`). The other 7/18 Blood rows (`c_fresh_corpus_10x` at paired `2.29×` rel / `2.40×` thin, `js_fresh_lodash_10x` rel at `1.97×`, `json_inc_1byte_20000x` at `1.24–1.25×`, and `c_inc_1byte_10000x` at `1.23–1.26×`) are flagged `Inconclusive` (`Bimodal` or `Noisy`) by `bbench` on the unlocked shared host (`27 / 36` rows carry a `NOISY:` warning) and are excluded from the headline range. `bsitter` also posts a lower median than C `-flto=thin` on every workload (all 9/9 C `-flto=thin` rows vs C `-O3` are `Inconclusive`). The gains come primarily from **higher IPC (`3.13–4.27` vs `1.79–3.74`) and 1.8–6.7× fewer branch misses**: flat 32-byte arena nodes (no per-node `malloc`/`free` or atomic refcounts), a two-mode deterministic fast path that avoids GSS overhead until a real conflict occurs, direct table-driven 128-entry ASCII DFA lexing (no indirect `lexer->advance` callback), dense O(1) parse-table lookup, and L1/L2-hot generational suffix compaction for incremental edits (which also cuts peak RSS below C on JSON inc `26.70 vs 33.74 MiB` and JS inc `8.95 vs 9.32 MiB`).

Honest remaining differences & fidelity notes vs full C `libtree-sitter` (`dd909459`):

1. **No full minimum-cost error recovery:** valid parses match C `libtree-sitter` 100% byte-for-byte on S-expressions, node stats, and `TSPoint` coordinates. Syntax errors report `has_error=1` with a deterministic panic-mode `ERROR` root rather than `libtree-sitter`'s cost-ranked `(MISSING ...)` insertion/skip search.
2. **No non-contiguous `included_ranges`:** single full-file range `[0, len)` only (no multi-language injection range lists).
3. **No built-in UTF-16 decoding or S-expression query engine:** UTF-8 input only; CST / S-expression / `TSPoint` runtime without `TSQuery`.
4. **Compiled pure-Blood external scanners:** grammars with external tokens dispatch via `ScannerKind` (currently `None` and `JavaScript`; other external-scanner grammars fail cleanly with exit 1 at startup). Per-node serialized scanner state storage and comparison are implemented and preserved across GLR forks, reuse, and compaction, though `tree-sitter-javascript`'s scanner is stateless (0-byte serialization).
5. **No WASM grammar loading or cancellation/progress callbacks.**
6. **Fresh-parse RSS & untuned C allocator:** the append-only arena avoids per-node freeing during fresh parse, using `1.47–1.70×` C's peak RSS on fresh workloads vs C `-O3` (`50.20 vs 33.63 MiB` JSON, `9.95 vs 5.85 MiB` `cluster.c`, `15.08 vs 8.85 MiB` `bench_c.c`, `13.70 vs 9.32 MiB` `lodash.js`, `43.08 vs 28.82 MiB` `bench_js.js`). Conversely, the C rivals use untuned per-node `glibc` `malloc`/`free` with no `ts_set_allocator` control (such as `mimalloc` or a bump arena); adding one is queued for `v0.0.13`.
7. **Valid-only timed inputs & best-case incremental edits:** all timed inputs are syntactically valid files, so missing minimum-cost error recovery is never exercised during timing. All timed incremental workloads toggle a single ASCII digit (`'1' <-> '2'`) at one fixed mid-file offset (same byte length, same token kind — the best case for subtree reuse). Inserts, deletes, and structural edits are parity-tested only and queued for timing in `v0.0.13`.
8. **Scope caveat marker:** because of the missing features above (especially minimum-cost error recovery, `included_ranges`, `TSQuery`, and UTF-16), summary scoreboards should carry a scope asterisk (`*`) on `tree-sitter`.
9. **Startup table expansion:** `bsitter` loads a `.bstb` v2 file once at startup and expands it into dense lookup tables + 128-entry ASCII DFA rows in RAM, whereas C compiles grouped small tables and switch-based lexers statically into `.rodata`.
10. **GLR & runtime fidelity notes:**
   - **`gss_run` `version > 0` break condition:** `pos_after > last_position || (version > 0 && pos_after == last_position && pos_after > pos_before)` matches upstream `ts_parser__parse` (`dd909459`, `lib/src/parser.c:2443-2449`), keeping `version > 0` active after a zero-width advance at `last_position` so reduced nodes are marked fragile before stack condensation.
   - **Per-position zero-width budget (`MAX_ZERO_WIDTH_STEPS = 4096`):** not present in upstream; enforced in both `parse_core` (falls back to `det_fail_parse`) and `gss_run` (pauses the version) to prevent crafted `.bstb` grammars from hanging or OOMing on zero-width shift/reduce cycles. (Any legitimate input requiring `> 4096` consecutive zero-width steps at a single byte offset would fall back to an error node.)
   - **`stack_node_add_link` iterative LIFO merge worklist:** replaces upstream's recursion (`lib/src/stack.c:263-265`) with an explicit `g.merge_work` stack (avoiding stack overflow on deep merges); child links are pushed in reverse (`link_count - 1` down to `0`) so LIFO pops visit links in upstream `0..link_count` DFS order, and `tn.dyn_prec` is updated inline from `ln_node.dyn_prec`.
   - **`splice_accept_root`:** matches upstream `ts_parser__accept` (`lib/src/parser.c:1185-1215`) by splicing the rightmost non-extra, non-EOF node's children in place, except it wraps all items in a fragile `SYM_ERROR` node if every item is extra/EOF (instead of asserting non-null, e.g. on crafted `.bstb` tables), resets root flags to `0`, reconstructs the net root `dyn_prec` delta before re-summing children, and omits upstream's `IncludedText` / `ts_subtree_new_node_at` error-cost positioning.
   - **Invalid UTF-8 decoding:** `decode_utf8` returns `U+FFFD` (`65533`) with `width = 1, valid = false` rather than upstream's `TS_DECODE_ERROR` (`-1`), because `.bstb` v2 DFA tables represent Unicode code points `0..0x10FFFF` without a separate `-1` sentinel slot.