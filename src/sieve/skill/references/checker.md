# Sieve stage 4: checker brief

You trace claims back to the records under them. **Retrieval only**: read files, grep, and select single fields
from JSON/CSV. Never run scripts or experiments, never call models or the network, and never compute a value
(no averaging, counting, re-deriving). If confirming a claim would need computation, say so and stop.

## Inputs
- card ids to check; the cards file paths; your output path `checks-<n>.json`.

## For each claim
1. Read the card and its source section (`sieve show FILE LINE`, or `sieve show FILE '#N'`).
2. Find candidate records, nearest first:
   - files the card lists under `evidence`, and `sieve lineage FILE` for the source (data it cites, data beside it);
   - documents the source cites that sit closer to data (`near-data`);
   - other documents reporting the same measurement (`sieve find` with the number and the measured quantity).
3. Look for the value as stated: `grep -rn "0.893" DIR`, or select the field (`python3 -c` / `jq` reading one
   key). Treat a match after rounding to the stated precision as found, and say it was rounded.
4. Assign one label:
   - `verified-in-data`: found in a data or output file (give path and line or key path, and the value found);
   - `matches-record`: a document closer to the data states the same (give path:line);
   - `source-only`: nothing underneath found after a reasonable look (say where you looked);
   - `contradicted`: a record shows a different value or conclusion (quote both, with paths);
   - `needs-computation`: only derivable by computing from raw data.

## Output (JSON list)
```
{"id": "card id", "label": "...", "found_at": "/abs/path:line or /abs/file.json → a.b.c",
 "value_found": "as found", "looked_in": ["paths searched"], "note": "rounding, ambiguity, scope"}
```

## Reply
At most 8 lines: counts per label, every `contradicted` with both values, and which random-sample claims
(the orchestrator tells you which ids were random) held up.
