# Token-Splitting & BPE Wire Compaction Playbook (v6)

Compression cuts **token volume**; token-splitting cuts the **price per token** on both input and output by routing every AST shard and generated line to the cheapest tier capable of zero-rework execution.

## 1. Input Token Splitting (AST Sharding + Complexity Routing)

Before multi-file refactors, feature builds, or large-file edits (`> 1,500` tok), run `vibe_split.py shard` to partition code strictly on **AST symbol boundaries** (never mid-function) and route by complexity, fan-in hub count, and security signals:

```powershell
python scripts/vibe_split.py shard <path_or_file> --max-tok 800
```

| Tier | Blended Rate (In / Out) | Routing Criteria | Execution Target |
| :--- | :--- | :--- | :--- |
| **`local`** | `$0.00 / $0.00` | CSS/JSON/YAML/TOML tokens, constant headers, mechanical stubs | `vibe_design` / `vibe_scaffold` / `vibe_codemod` (0 LLM tok) |
| **`flash_lite`** | `$0.10 / $0.40` | `CC <= 4`, `fan_in <= 1`, non-security utils/UI/tests/docs | Subagent `Model="flash_lite"` (disjoint shards, <=10L reply) |
| **`flash`** | `$0.30 / $2.50` | `CC 5..12`, `fan_in == 2`, bounded single-module feature logic | Subagent `Model="flash"` (exact line span + contract) |
| **`frontier`** | `$3.00 / $15.00` | `CC > 12`, `fan_in >= 3` hub, or auth/crypto/SQL/billing/audit | Keep ONLY these shards on the main Frontier model |

**Dispatch Rule**: Never paste whole files into worker prompts. Hand each worker only its shard IDs (`path:Lstart-Lend`), symbol list, and interface contract. Use `--json` for programmatic fan-out or `--no-route` for pure AST chunking.

## 2. Output Token Splitting (Frontier-Skeleton / Worker-Fill)

Output tokens cost **5x input tokens** (`$15/1M` vs `$3/1M`). Never spend Frontier output tokens writing boilerplate, CSS themes, CRUD routes, or unit tests:

1. **Frontier Skeleton (~300 out tok)**: Main model emits ONLY typed interfaces/signatures + a 15-line Micro-Spec (file ownership, invariants, test plan).
2. **Local CPU Fill (0 tok)**: Generate themes (`vibe_design.py`), CRUD/test scaffolds (`vibe_scaffold.py`), and bulk renames/strips (`vibe_codemod.py`).
3. **Parallel Worker Fill (`$0.40–$2.50/1M` out)**: Dispatch disjoint `flash` workers for feature modules and `flash_lite` workers for tests/docs/config—each strictly bound to the Frontier skeleton.
4. **Frontier Gate (~250 in tok)**: Run `vibe_ship.py` (or `vibe_apply.py --ship`) once; Frontier reviews ONLY the compressed verification/audit/diff digest.

## 3. BPE Wire Compaction (`vibe_split.py compact`)

Use lossless wire compaction whenever piping large multi-file maps, search dumps, or padded CLI tables (`> 1,000` tok) into context or subagent briefs:

```powershell
python scripts/vibe_map.py <repo> --deps | python scripts/vibe_split.py compact --min-savings 25
```

- **Repeated path factoring**: Replaces directory prefixes occurring `>= 3` times (net savings `>= --min-savings` chars) with 1-line aliases (`@p1=backend/services/ @p2=frontend/src/components/`).
- **Zero-info noise removal**: Strips ASCII divider bars (`--------`, `========`), collapses padded `|` tables, and merges consecutive blank lines.
- **100% lossless & deterministic**: Exact expansion is trivial for any LLM; skips aliasing automatically if net savings fall below threshold.

## 4. Live 3-Way Cost Benchmark (`vibe_split.py experiment`)

Quantify real repository savings before tuning budgets or proving ROI:

```powershell
python scripts/vibe_split.py experiment <repo> --price-in 3.00 --price-out 15.00
```

Compares **A. Monolithic Frontier (raw)** vs **B. Compressed Frontier (v5)** vs **C. Token-Split Hybrid (v6)** using live AST shard distribution + live BPE map compaction, reporting exact blended `$/1M` input/output rates and total cost multiplier.
