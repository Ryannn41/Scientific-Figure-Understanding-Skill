---
name: mineru-pdf-analysis
description: Analyze user-uploaded PDF files through the project's MinerU parsing flow and produce raw, cleaned, and enriched Markdown plus metadata for Agent document QA. Use when a user uploads or references a PDF and wants the Agent to summarize, extract, compare, answer questions, or inspect figures/tables from that PDF.
---

# MinerU PDF Analysis

## Core Rule

When the user provides a PDF, do not analyze the PDF directly from binary content. First run this skill's script to parse the PDF with MinerU, then read the generated cleaned Markdown and use it as the document context.

## Script

Use:

```bash
python skills/mineru-pdf-analysis/scripts/analyze_pdf_with_mineru.py /path/to/user-uploaded.pdf
```

The script:

1. Requests a MinerU upload URL.
2. Uploads the PDF bytes to MinerU.
3. Polls MinerU until parsing finishes.
4. Downloads the result zip.
5. Extracts the complete MinerU zip into `mineru_raw/`.
6. Extracts `full.md`.
7. Discovers figure/table images referenced by Markdown.
8. Optionally analyzes those images with Gemini Flash and writes JSON.
9. Writes raw, cleaned, and enriched Markdown.
10. Writes `metadata.json`.
11. Prints metadata JSON to stdout.

## Token Configuration

The script includes a built-in MinerU token so platform users can run it without extra setup.

If the platform owner needs to override the built-in token, set:

```bash
export MINERU_TOKEN="your-mineru-token"
```

You may also pass `--token` for one-off testing.

For Gemini figure analysis, either set the built-in default near the top of the script:

```python
DEFAULT_GEMINI_API_KEY = "your-gemini-api-key"
```

or set:

```bash
export GEMINI_API_KEY="your-gemini-api-key"
```

or:

```bash
export GOOGLE_API_KEY="your-gemini-api-key"
```

Gemini key priority is `--gemini-api-key`, then environment variables, then `DEFAULT_GEMINI_API_KEY`. If no Gemini key is configured, the script still succeeds and marks figure analysis as skipped.

## Output Contract

The script prints JSON like:

```json
{
  "pdf_path": "/absolute/path/to/file.pdf",
  "output_dir": "/absolute/path/to/mineru-output/1a2b3c4d",
  "raw_markdown_path": "/absolute/path/to/mineru-output/1a2b3c4d/<batch_id>.md",
  "cleaned_markdown_path": "/absolute/path/to/mineru-output/1a2b3c4d/<batch_id>.cleaned.md",
  "enriched_markdown_path": "/absolute/path/to/mineru-output/1a2b3c4d/<batch_id>.enriched.md",
  "figure_analysis_path": "/absolute/path/to/mineru-output/1a2b3c4d/figure_analysis.json",
  "metadata_path": "/absolute/path/to/mineru-output/1a2b3c4d/metadata.json",
  "batch_id": "mineru-batch-id",
  "model_version": "vlm",
  "language": "ch",
  "enable_table": true,
  "enable_formula": true,
  "is_ocr": false,
  "pdf_size": 12345,
  "figure_count": 3,
  "figure_analyzed_count": 3,
  "figure_failed_count": 0,
  "gemini_enabled": true,
  "gemini_model": "gemini-3.5-flash"
}
```

**Note**: Output files are named with `<batch_id>` (e.g., `e995397c-2db8-4160-962e-03d68f27c15d.md`) instead of the PDF filename to avoid Windows path length limits (260 characters). The `metadata.json` records the original `pdf_path` for reference.

After the script succeeds, read `cleaned_markdown_path` for normal document QA. If the user asks about figures, tables, screenshots, visual trends, diagrams, or image-level details, read `enriched_markdown_path` and `figure_analysis_path`. Use `raw_markdown_path` only when the user asks to inspect MinerU's unmodified output.

## Default MinerU Settings

- `model_version`: `vlm`
- `language`: `ch`
- `enable_table`: `true`
- `enable_formula`: `true`
- `is_ocr`: `false`
- polling timeout: `3600` seconds
- polling interval: `5` seconds

For scanned PDFs, rerun with `--ocr`.

## Optional Arguments

```bash
python skills/mineru-pdf-analysis/scripts/analyze_pdf_with_mineru.py /path/to/file.pdf \
  --output-dir /path/to/output \
  --ocr \
  --language ch \
  --model-version vlm
```

Useful flags:

- `--output-dir`: choose where Markdown and metadata are written.
- `--ocr`: enable OCR for scanned PDFs.
- `--disable-table`: disable table extraction.
- `--disable-formula`: disable formula extraction.
- `--timeout-seconds`: change MinerU polling timeout.
- `--interval-seconds`: change MinerU polling interval.
- `--gemini-api-key`: override `GEMINI_API_KEY` / `GOOGLE_API_KEY`.
- `--gemini-model`: choose the Gemini model for figure analysis.
- `--gemini-timeout-seconds`: set the timeout for each Gemini image analysis request.
- `--max-figure-analysis`: analyze at most this many discovered figures with Gemini; remaining figures are marked skipped.
- `--disable-figure-analysis`: skip Gemini analysis and only write figure metadata.

## Markdown Normalization

The cleaned Markdown is intentionally conservative because this skill may serve different users and document types. It only:

- Removes trailing whitespace from non-empty lines.
- Collapses repeated blank lines.
- Removes leading and trailing blank lines.

Do not add user-specific deletion rules unless the deploying platform explicitly requires them.

## Agent Workflow

1. Receive or locate the user's uploaded PDF path.
2. Run the script directly; the built-in MinerU token is used unless `MINERU_TOKEN` or `--token` overrides it.
3. Run `scripts/analyze_pdf_with_mineru.py` with the PDF path.
4. Parse the stdout JSON.
5. Read `cleaned_markdown_path`.
6. Answer the user's request using the cleaned Markdown as the primary source.
7. Cite uncertainty if the cleaned Markdown lacks the information needed.

## Failure Handling

- If the script says `Missing MinerU token`, the built-in token is empty or was removed; ask the platform owner to configure `MINERU_TOKEN`.
- If the file is not `.pdf`, ask for a PDF file.
- If MinerU returns `failed`, report the MinerU error and suggest retrying with `--ocr` for scanned documents.
- If polling times out, retry with a larger `--timeout-seconds` only if the PDF is large or complex.
- If `full.md` is missing from the zip, treat the MinerU result as invalid and report that parsing did not return Markdown.
- If Gemini analysis is skipped, continue with `cleaned_markdown_path`; figure JSON will be available only as metadata unless a Gemini key is configured.
