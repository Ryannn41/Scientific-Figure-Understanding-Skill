# Scientific Figure Understanding Skill

This repository contains a Cursor Agent skill for parsing user-provided PDF files with MinerU, extracting Markdown, and preparing document context for question answering.

## What It Does

- Uploads a PDF to MinerU for document parsing.
- Downloads and extracts the MinerU result package.
- Writes raw Markdown, cleaned Markdown, enriched Markdown, figure metadata, and run metadata.
- Optionally analyzes extracted figure/table images with Gemini Flash when a Gemini API key is configured.

## Usage

Run the parser with a PDF path:

```bash
python scripts/analyze_pdf_with_mineru.py /path/to/file.pdf
```

For scanned PDFs, enable OCR:

```bash
python scripts/analyze_pdf_with_mineru.py /path/to/file.pdf --ocr
```

To skip Gemini figure analysis:

```bash
python scripts/analyze_pdf_with_mineru.py /path/to/file.pdf --disable-figure-analysis
```

## Configuration

The script includes a default MinerU token. To override it:

```bash
export MINERU_TOKEN="your-mineru-token"
```

Gemini figure analysis is enabled only when an API key is available. Key priority is:

1. `--gemini-api-key`
2. `GEMINI_API_KEY`
3. `GOOGLE_API_KEY`
4. `DEFAULT_GEMINI_API_KEY` in `scripts/analyze_pdf_with_mineru.py`

If no Gemini key is configured, parsing still succeeds and figure analysis is skipped.

## Outputs

By default, files are written under `mineru-output/<run-id>/`:

- `<batch-id>.md`: raw Markdown from MinerU.
- `<batch-id>.cleaned.md`: normalized Markdown for document QA.
- `<batch-id>.enriched.md`: Markdown enriched with figure metadata.
- `figure_analysis.json`: combined figure analysis results.
- `figures/`: per-figure JSON files.
- `metadata.json`: paths, settings, counts, and run metadata.
- `mineru_raw/`: complete extracted MinerU result package.

For normal document QA, use the cleaned Markdown. For figure, table, chart, or image-level questions, use the enriched Markdown and figure analysis JSON when available.

## Skill Workflow

The expected agent workflow is documented in `SKILL.md`: parse the PDF first, then answer questions from the generated Markdown rather than reading the PDF binary directly.
