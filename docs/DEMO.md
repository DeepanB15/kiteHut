# Demo

```bash
pip install -e backend
scripts/demo.sh            # works on a temp copy of examples/demo_project; the repo is untouched
```

Steps it runs: `analyze` → list `.kitehut/` files → read `INDEX.md`, a module page and a symbol page →
`context "how is the order total calculated" --budget 800` → `evidence ... --verify` → `status` (fresh) →
edit a source file → `status` (stale) → `refresh` → `status` (fresh).

Open `.kitehut/visualization/graph.html` in any browser (offline, no network).

Expected result for the bundled demo project: 6 files, 17 symbols, 56 relationships. Cross-file calls
are resolved when the target is unique (for example calls to imported functions), while ambiguous or
dynamic calls stay unresolved. Resolution boundaries are listed in
[../KNOWN_LIMITATIONS.md](../KNOWN_LIMITATIONS.md) and [FEATURES.md](FEATURES.md).
