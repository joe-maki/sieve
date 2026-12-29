# Optional Tiers

[← README](../README.md) · [Install](install.md) · [Configuration](configuration.md)

Core `sieve` uses only Python's standard library and requires no extra packages or models. Enable heavier document parsing and local model sidecars only when you need them.

To pick tiers interactively and generate a compact `SS1-…` setup code (passed to `scribe setup --code`), open `scribe`'s [configurator.html](https://github.com/joe-maki/scribe/blob/main/docs/configurator.html) or run `scribe setup --ui`.

## Tier overview

The git URL installs the Python package named `sieve-docs`.

| Tier | Adds | Install or enable | Approx. disk |
|---|---|---|---|
| **0. Core** | Standard text search, lineage, `stale`, `wide`, `gaps`; optional pure-stdlib `.docx`/`.xlsx`/`.pptx` parsing | Default install (`office_pdf: true` for Office) | `< 1 MB` |
| **1. PDF text only** | Native PDF text extraction via `pypdf` | `pipx inject sieve-docs "pypdf>=4.0"` | `~1 MB` |
| **2. PDF text and visuals** | Fast PDF text and per-page visual-region badges (`⚑ N unextracted visual(s)`) | `pipx inject sieve-docs "pymupdf>=1.24" "pillow>=10.0"` | `~130–200 MB` |
| **3. Local semantic sidecar** | CPU-only prose embeddings fused with keyword results | `sieve semantic setup` | `~200 MB` |
| **4. Visual extraction sidecar** | Local vision extraction for PDF graphics, or external CLI backend | `sieve visual setup` | `~2.5 GB` (`0` for `cmd`) |

From a local clone, you can install tiers 1–3 with `pip install ".[pdf-lite]"`, `pip install ".[pdf]"`, or `pip install ".[semantic]"`.

## Enable Office and PDF indexing

1. Add `"office_pdf": true` to `~/.config/sieve/config.json`.
   - Office files (`.docx`, `.xlsx`, `.pptx`) including embedded charts, SmartArt, and speaker notes parse with zero extra dependencies.
   - To index Office files and skip PDFs, also add `"pdf": false`.
2. For PDFs, inject `pypdf` for text only, or inject `pymupdf` and `pillow` for text plus visual-region detection:

   ```sh
   pipx inject sieve-docs "pymupdf>=1.24" "pillow>=10.0"
   ```

   If you also use `scribe` for region-pinned PDF visual cites, install `pymupdf` and `pillow` in the Python environment running `scribe`:

   ```sh
   python3 -m pip install "scribe-records[visual]"
   ```

3. Rebuild the index:

   ```sh
   sieve build --full
   ```

For image-only scanned PDFs, configure `pdf_ocr_cmd` in [Configuration](configuration.md).

## Enable the local semantic sidecar

The semantic sidecar runs `minishlab/potion-retrieval-32M` via `model2vec` inside an isolated venv (`~/.cache/sieve/semantic-venv`). It embeds prose documents only, so JSON data files do not crowd results.

1. Run setup and build the sidecar vectors:

   ```sh
   sieve semantic setup
   sieve semantic build
   ```

2. Check status or toggle the sidecar at any time:

   ```sh
   sieve semantic status
   sieve semantic off
   sieve semantic on
   ```

3. Skip semantic fusion for a single query with `sieve find --no-semantic`.

## Enable the visual extraction sidecar

The visual sidecar extracts text from unextracted PDF figures and tables into derived sections tagged `visual-extract (unverified)`.

- On Apple Silicon, `sieve visual setup` installs a fast MLX model (`ibm-granite/granite-docling-258M-mlx`) and escalates automatically to `mlx-community/Qwen3-VL-2B-Instruct-4bit` on diagrams, empty table cells, repetition loops, or missed footnotes.
- To avoid Python ML dependencies, set `"backend": "cmd"` and configure `"cmd"` (for example Ollama, `llama.cpp`, or a custom CLI) in `config.json`.

1. Run setup and extract visuals:

   ```sh
   sieve visual setup
   sieve visual build --limit 20
   ```

2. Filter extraction to specific PDFs with `--file SUBSTR`, or disable escalation with `--no-escalate`.
3. Inspect or toggle the sidecar:

   ```sh
   sieve visual status
   sieve visual on
   sieve visual off
   ```

## Verify

```sh
sieve doctor
```

Confirm each enabled tier reports healthy status without import errors.
