#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import http.client
import io
import json
import mimetypes
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen


BASE_URL = "https://mineru.net/api/v4"
DEFAULT_MODEL_VERSION = "vlm"
DEFAULT_LANGUAGE = "ch"
DEFAULT_MINERU_TOKEN = "your token"
DEFAULT_GEMINI_API_KEY = "your gemini api key"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
IMAGE_EXTENSIONS = {".bmp", ".gif", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}
MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
GEMINI_PROMPT = """
Analyze this image from a scientific PDF. The image may be a figure, table, chart,
diagram, reaction scheme, microscopy image, equation snapshot, or another visual
element. Identify what is visible without assuming a specific domain.

Return only one valid JSON object. Do not wrap it in markdown. Do not invent
details that are not visible. Use null or an empty array when information is not
available.

Use this shape when possible:
{
  "image_type": "figure | table | chart | diagram | scheme | microscopy | equation | photo | other",
  "title_or_caption": null,
  "visible_text": [],
  "main_elements": [],
  "data_or_relationships": [],
  "key_observations": [],
  "uncertainties": []
}
""".strip()


@dataclass(frozen=True)
class FigureAsset:
    asset_id: str
    image_path: Path
    markdown_target: str | None
    alt_text: str
    occurrence_index: int


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def build_headers(token: str, include_json: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "*/*",
    }
    if include_json:
        headers["Content-Type"] = "application/json"
    return headers


def http_json(method: str, url: str, token: str, payload: dict | None = None) -> dict:
    data = None
    headers = build_headers(token, include_json=payload is not None)
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    request = Request(url=url, data=data, headers=headers, method=method)
    with urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def http_get_bytes(url: str) -> bytes:
    request = Request(url=url, method="GET")
    with urlopen(request, timeout=300) as response:
        return response.read()


def http_json_public(method: str, url: str, payload: dict, timeout: int = 120) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        url=url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def http_put_file(url: str, file_path: Path) -> int:
    parts = urlsplit(url)
    connection_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    request_path = parts.path if not parts.query else f"{parts.path}?{parts.query}"
    total_size = file_path.stat().st_size

    connection = connection_cls(parts.netloc, timeout=300)
    try:
        with file_path.open("rb") as file_obj:
            connection.putrequest("PUT", request_path)
            connection.putheader("Content-Length", str(total_size))
            connection.endheaders()

            sent_size = 0
            last_logged_size = 0
            last_logged_at = time.time()
            while True:
                chunk = file_obj.read(1024 * 1024)
                if not chunk:
                    break
                connection.send(chunk)
                sent_size += len(chunk)
                elapsed_since_log = time.time() - last_logged_at
                if sent_size == total_size or sent_size - last_logged_size >= 10 * 1024 * 1024 or elapsed_since_log >= 10:
                    percent = (sent_size / total_size * 100) if total_size else 100
                    log(f"Uploaded {sent_size}/{total_size} bytes ({percent:.1f}%)")
                    last_logged_size = sent_size
                    last_logged_at = time.time()

        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def build_data_id(file_path: Path, max_length: int = 128) -> str:
    stem = file_path.stem
    digest = hashlib.sha256(stem.encode("utf-8")).hexdigest()
    sanitized = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_.-")

    if not sanitized:
        return digest[:max_length]
    if len(sanitized) <= max_length:
        return sanitized

    suffix = f"-{digest[:16]}"
    return f"{sanitized[: max_length - len(suffix)]}{suffix}"


def request_upload_url(
    file_path: Path,
    token: str,
    model_version: str,
    language: str,
    enable_table: bool,
    enable_formula: bool,
    is_ocr: bool,
) -> tuple[str, str]:
    payload = {
        "files": [
            {
                "name": file_path.name,
                "data_id": build_data_id(file_path),
                "is_ocr": is_ocr,
            }
        ],
        "model_version": model_version,
        "language": language,
        "enable_table": enable_table,
        "enable_formula": enable_formula,
    }
    result = http_json("POST", f"{BASE_URL}/file-urls/batch", token=token, payload=payload)
    if result.get("code") != 0:
        raise RuntimeError(f"Failed to request MinerU upload URL: {result}")

    data = result["data"]
    return data["batch_id"], data["file_urls"][0]


def poll_full_zip_url(batch_id: str, token: str, timeout_seconds: int, interval_seconds: int) -> str:
    started_at = time.time()

    while time.time() - started_at < timeout_seconds:
        result = http_json("GET", f"{BASE_URL}/extract-results/batch/{batch_id}", token=token)
        if result.get("code") != 0:
            raise RuntimeError(f"Failed to query MinerU result: {result}")

        extract_result = result["data"]["extract_result"][0]
        state = extract_result["state"]
        elapsed = int(time.time() - started_at)
        log(f"[{elapsed:>4}s] MinerU state={state}")

        if state == "done":
            return extract_result["full_zip_url"]
        if state == "failed":
            raise RuntimeError(f"MinerU extraction failed: {extract_result.get('err_msg', 'unknown error')}")

        time.sleep(interval_seconds)

    raise TimeoutError(f"Polling timed out for batch_id={batch_id}")


def find_markdown_member(archive: zipfile.ZipFile) -> str:
    for member_name in archive.namelist():
        if member_name.endswith("/full.md") or member_name == "full.md":
            return member_name
    raise RuntimeError("Could not find full.md in MinerU result zip")


def extract_raw_markdown(zip_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        return archive.read(find_markdown_member(archive)).decode("utf-8")


def safe_extract_zip(zip_bytes: bytes, output_dir: Path) -> str:
    output_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        markdown_member = find_markdown_member(archive)
        for member in archive.infolist():
            target_path = (output_dir / member.filename).resolve()
            if not target_path.is_relative_to(output_dir.resolve()):
                raise RuntimeError(f"Unsafe path in MinerU result zip: {member.filename}")
            if member.is_dir():
                target_path.mkdir(parents=True, exist_ok=True)
                continue
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(archive.read(member))
    return markdown_member


def strip_markdown_link_target(target: str) -> str:
    target = target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    if (target.startswith('"') and target.endswith('"')) or (target.startswith("'") and target.endswith("'")):
        target = target[1:-1]
    return target


def is_remote_or_data_target(target: str) -> bool:
    lowered = target.lower()
    return lowered.startswith(("http://", "https://", "data:", "mailto:"))


def resolve_markdown_image_path(raw_target: str, markdown_member: str, extract_dir: Path) -> Path | None:
    target = strip_markdown_link_target(raw_target)
    if is_remote_or_data_target(target):
        return None

    target = unquote(target.split("#", 1)[0].split("?", 1)[0])
    if not target or Path(target).suffix.lower() not in IMAGE_EXTENSIONS:
        return None

    markdown_dir = (extract_dir / markdown_member).parent
    candidates = [
        (markdown_dir / target).resolve(),
        (extract_dir / target).resolve(),
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate
    return None


def discover_figure_assets(markdown_text: str, markdown_member: str, extract_dir: Path) -> list[FigureAsset]:
    assets: list[FigureAsset] = []
    seen_paths: set[Path] = set()

    for match in MARKDOWN_IMAGE_RE.finditer(markdown_text):
        image_path = resolve_markdown_image_path(match.group(2), markdown_member, extract_dir)
        if image_path is None or image_path in seen_paths:
            continue
        seen_paths.add(image_path)
        assets.append(
            FigureAsset(
                asset_id=f"figure_{len(assets) + 1:03d}",
                image_path=image_path,
                markdown_target=strip_markdown_link_target(match.group(2)),
                alt_text=match.group(1).strip(),
                occurrence_index=len(assets),
            )
        )

    if assets:
        return assets

    for image_path in sorted(extract_dir.rglob("*")):
        if image_path.is_file() and image_path.suffix.lower() in IMAGE_EXTENSIONS:
            assets.append(
                FigureAsset(
                    asset_id=f"figure_{len(assets) + 1:03d}",
                    image_path=image_path.resolve(),
                    markdown_target=None,
                    alt_text="",
                    occurrence_index=len(assets),
                )
            )
    return assets


def strip_json_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped

    lines = stripped.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_json_response(text: str) -> dict:
    stripped = strip_json_code_fence(text)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start != -1 and end != -1 and start < end:
            return json.loads(stripped[start : end + 1])
        raise


class FigureAnalyzer:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_GEMINI_MODEL,
        prompt: str = GEMINI_PROMPT,
        timeout_seconds: int = 120,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.prompt = prompt
        self.timeout_seconds = timeout_seconds

    def analyze(self, image_path: Path) -> dict:
        mime_type = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
        image_data = base64.b64encode(image_path.read_bytes()).decode("ascii")
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": mime_type, "data": image_data}},
                        {"text": self.prompt},
                    ],
                }
            ],
            "generationConfig": {"response_mime_type": "application/json"},
        }
        model_name = self.model if self.model.startswith("models/") else f"models/{self.model}"
        url = f"https://generativelanguage.googleapis.com/v1beta/{model_name}:generateContent?key={quote(self.api_key)}"
        response = http_json_public("POST", url, payload=payload, timeout=self.timeout_seconds)
        text_parts = [
            part.get("text", "")
            for candidate in response.get("candidates", [])
            for part in candidate.get("content", {}).get("parts", [])
            if part.get("text")
        ]
        if not text_parts:
            raise RuntimeError(f"Gemini response did not contain text: {response}")
        return parse_json_response("\n".join(text_parts))


def analyze_figure_assets(
    assets: list[FigureAsset],
    analyzer: FigureAnalyzer | None,
    output_dir: Path,
    extract_dir: Path,
    max_analyzed_figures: int | None = None,
) -> list[dict]:
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    for index, asset in enumerate(assets, start=1):
        relative_image_path = asset.image_path.relative_to(extract_dir)
        result: dict = {
            "id": asset.asset_id,
            "image_path": str(asset.image_path),
            "relative_image_path": str(relative_image_path),
            "markdown_target": asset.markdown_target,
            "alt_text": asset.alt_text,
            "occurrence_index": asset.occurrence_index,
            "status": "skipped",
            "analysis": None,
            "error": None,
        }
        if max_analyzed_figures is not None and index > max_analyzed_figures:
            result["error"] = f"Skipped by --max-figure-analysis={max_analyzed_figures}"
            analysis_path = output_dir / f"{asset.asset_id}.json"
            analysis_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            result["analysis_path"] = str(analysis_path)
            results.append(result)
            continue

        if analyzer is not None:
            started_at = time.time()
            try:
                log(
                    f"Analyzing {asset.asset_id} with Gemini "
                    f"({index}/{len(assets)}, timeout={analyzer.timeout_seconds}s): {relative_image_path}"
                )
                result["analysis"] = analyzer.analyze(asset.image_path)
                result["status"] = "done"
                log(f"Gemini analysis done for {asset.asset_id} in {time.time() - started_at:.1f}s")
            except Exception as exc:
                result["status"] = "failed"
                result["error"] = str(exc)
                log(f"Gemini analysis failed for {asset.asset_id} after {time.time() - started_at:.1f}s: {exc}")

        analysis_path = output_dir / f"{asset.asset_id}.json"
        analysis_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        result["analysis_path"] = str(analysis_path)
        results.append(result)

    return results


def build_analysis_block(result: dict) -> str:
    payload = {
        "id": result["id"],
        "image_path": result["relative_image_path"],
        "status": result["status"],
        "analysis": result["analysis"],
        "error": result["error"],
    }
    return "\n\n<!-- Gemini figure analysis: {id} -->\n```json\n{json_payload}\n```\n".format(
        id=result["id"],
        json_payload=json.dumps(payload, ensure_ascii=False, indent=2),
    )


def insert_figure_analysis(markdown_text: str, results: list[dict]) -> str:
    by_target = {
        result["markdown_target"]: result
        for result in results
        if result.get("markdown_target")
    }
    if not by_target:
        return markdown_text

    def replace(match: re.Match[str]) -> str:
        raw_target = strip_markdown_link_target(match.group(2))
        result = by_target.get(raw_target)
        if result is None:
            return match.group(0)
        return match.group(0) + build_analysis_block(result)

    return MARKDOWN_IMAGE_RE.sub(replace, markdown_text)


def build_figure_index(
    assets: list[FigureAsset],
    results: list[dict],
    gemini_model: str,
    gemini_enabled: bool,
) -> dict:
    return {
        "gemini_enabled": gemini_enabled,
        "gemini_model": gemini_model,
        "figure_count": len(assets),
        "analyzed_count": sum(1 for result in results if result["status"] == "done"),
        "failed_count": sum(1 for result in results if result["status"] == "failed"),
        "skipped_count": sum(1 for result in results if result["status"] == "skipped"),
        "figures": results,
    }


def clean_markdown_text(markdown_text: str) -> str:
    cleaned_lines: list[str] = []
    previous_blank = False

    for line in markdown_text.splitlines():
        if line.strip():
            cleaned_lines.append(line.rstrip())
            previous_blank = False
            continue
        if not previous_blank:
            cleaned_lines.append("")
            previous_blank = True

    while cleaned_lines and not cleaned_lines[0].strip():
        cleaned_lines.pop(0)
    while cleaned_lines and not cleaned_lines[-1].strip():
        cleaned_lines.pop()

    return "\n".join(cleaned_lines) + "\n"


def default_output_dir(pdf_path: Path) -> Path:
    """
    FIX: Use short hash for directory name to avoid Windows path length limit.
    Old behavior: <cwd>/mineru-output/<pdf_stem>-<hash8>  (can exceed 260 chars)
    New behavior: <cwd>/mineru-output/<hash8>  (short and safe)
    """
    digest = hashlib.sha256(str(pdf_path.resolve()).encode("utf-8")).hexdigest()[:8]
    return Path.cwd() / "mineru-output" / digest


def analyze_pdf(args: argparse.Namespace) -> dict[str, str | int | bool | None]:
    pdf_path = args.pdf_path.expanduser().resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"Only .pdf files are supported: {pdf_path}")
    if args.max_figure_analysis is not None and args.max_figure_analysis < 0:
        raise ValueError("--max-figure-analysis must be greater than or equal to 0")

    token = args.token or os.getenv("MINERU_TOKEN") or DEFAULT_MINERU_TOKEN
    if not token:
        raise RuntimeError("Missing MinerU token. Set MINERU_TOKEN, pass --token, or set DEFAULT_MINERU_TOKEN.")

    log(f"Requesting MinerU upload URL for: {pdf_path.name}")
    batch_id, upload_url = request_upload_url(
        file_path=pdf_path,
        token=token,
        model_version=args.model_version,
        language=args.language,
        enable_table=not args.disable_table,
        enable_formula=not args.disable_formula,
        is_ocr=args.ocr,
    )
    log(f"batch_id={batch_id}")

    log("Uploading PDF to MinerU...")
    status_code = http_put_file(upload_url, pdf_path)
    if status_code not in (200, 201):
        raise RuntimeError(f"MinerU upload failed with HTTP {status_code}")

    log("Upload complete, polling MinerU...")
    full_zip_url = poll_full_zip_url(
        batch_id=batch_id,
        token=token,
        timeout_seconds=args.timeout_seconds,
        interval_seconds=args.interval_seconds,
    )

    log("Downloading MinerU result zip...")
    zip_bytes = http_get_bytes(full_zip_url)

    # Set up output directory (use short name to avoid Windows path length limit)
    output_dir = (args.output_dir.expanduser().resolve() if args.output_dir else default_output_dir(pdf_path))
    output_dir.mkdir(parents=True, exist_ok=True)
    mineru_raw_dir = (output_dir / "mineru_raw" / batch_id).resolve()

    log("Extracting MinerU result zip...")
    markdown_member = safe_extract_zip(zip_bytes, mineru_raw_dir)
    raw_markdown = extract_raw_markdown(zip_bytes)
    cleaned_markdown = clean_markdown_text(raw_markdown)

    # FIX: Use batch_id for filenames instead of pdf_path.stem
    # This avoids Windows path length limit (260 chars) for long PDF names
    raw_md_path = output_dir / f"{batch_id}.md"
    cleaned_md_path = output_dir / f"{batch_id}.cleaned.md"
    enriched_md_path = output_dir / f"{batch_id}.enriched.md"
    figures_dir = output_dir / "figures"
    figure_analysis_path = output_dir / "figure_analysis.json"
    metadata_path = output_dir / "metadata.json"

    log(f"Writing output files to: {output_dir}")
    raw_md_path.write_text(raw_markdown, encoding="utf-8")
    cleaned_md_path.write_text(cleaned_markdown, encoding="utf-8")

    figure_assets = discover_figure_assets(raw_markdown, markdown_member, mineru_raw_dir)
    gemini_api_key = (
        args.gemini_api_key
        or os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or DEFAULT_GEMINI_API_KEY
    )
    gemini_enabled = bool(gemini_api_key and not args.disable_figure_analysis)
    analyzer = (
        FigureAnalyzer(
            api_key=gemini_api_key,
            model=args.gemini_model,
            timeout_seconds=args.gemini_timeout_seconds,
        )
        if gemini_enabled
        else None
    )
    if figure_assets and analyzer is None:
        reason = "disabled by --disable-figure-analysis" if args.disable_figure_analysis else "missing GEMINI_API_KEY/GOOGLE_API_KEY"
        log(f"Skipping Gemini figure analysis: {reason}")

    figure_results = analyze_figure_assets(
        assets=figure_assets,
        analyzer=analyzer,
        output_dir=figures_dir,
        extract_dir=mineru_raw_dir,
        max_analyzed_figures=args.max_figure_analysis,
    )
    figure_index = build_figure_index(
        assets=figure_assets,
        results=figure_results,
        gemini_model=args.gemini_model,
        gemini_enabled=gemini_enabled,
    )
    figure_analysis_path.write_text(json.dumps(figure_index, ensure_ascii=False, indent=2), encoding="utf-8")

    enriched_markdown = clean_markdown_text(insert_figure_analysis(raw_markdown, figure_results))
    enriched_md_path.write_text(enriched_markdown, encoding="utf-8")

    metadata: dict[str, str | int | bool | None] = {
        "pdf_path": str(pdf_path),
        "output_dir": str(output_dir),
        "mineru_raw_dir": str(mineru_raw_dir),
        "raw_markdown_path": str(raw_md_path),
        "cleaned_markdown_path": str(cleaned_md_path),
        "enriched_markdown_path": str(enriched_md_path),
        "figure_analysis_path": str(figure_analysis_path),
        "metadata_path": str(metadata_path),
        "batch_id": batch_id,
        "model_version": args.model_version,
        "language": args.language,
        "enable_table": not args.disable_table,
        "enable_formula": not args.disable_formula,
        "is_ocr": args.ocr,
        "pdf_size": pdf_path.stat().st_size,
        "figure_count": len(figure_assets),
        "figure_analyzed_count": figure_index["analyzed_count"],
        "figure_failed_count": figure_index["failed_count"],
        "figure_skipped_count": figure_index["skipped_count"],
        "gemini_enabled": gemini_enabled,
        "gemini_model": args.gemini_model,
    }
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Analyze a PDF with MinerU and produce raw/cleaned Markdown for Agent document QA."
    )
    parser.add_argument("pdf_path", type=Path, help="Path to the user-uploaded PDF.")
    parser.add_argument("-o", "--output-dir", type=Path, help="Directory for raw Markdown, cleaned Markdown, and metadata.")
    parser.add_argument("--token", help="Override the built-in MinerU API token.")
    parser.add_argument("--model-version", default=DEFAULT_MODEL_VERSION, help="MinerU model version. Default: vlm.")
    parser.add_argument("--language", default=DEFAULT_LANGUAGE, help="MinerU document language. Default: ch.")
    parser.add_argument("--ocr", action="store_true", help="Enable OCR mode for scanned PDFs.")
    parser.add_argument("--disable-table", action="store_true", help="Disable table extraction.")
    parser.add_argument("--disable-formula", action="store_true", help="Disable formula extraction.")
    parser.add_argument("--timeout-seconds", type=int, default=3600, help="Polling timeout. Default: 3600.")
    parser.add_argument("--interval-seconds", type=int, default=5, help="Polling interval. Default: 5.")
    parser.add_argument("--gemini-api-key", help="Override GEMINI_API_KEY/GOOGLE_API_KEY for figure analysis.")
    parser.add_argument("--gemini-model", default=DEFAULT_GEMINI_MODEL, help="Gemini model for figure analysis.")
    parser.add_argument(
        "--gemini-timeout-seconds",
        type=int,
        default=120,
        help="Timeout for each Gemini image analysis request. Default: 120.",
    )
    parser.add_argument(
        "--max-figure-analysis",
        type=int,
        help="Analyze at most this many discovered figures with Gemini; remaining figures are marked skipped.",
    )
    parser.add_argument(
        "--disable-figure-analysis",
        action="store_true",
        help="Skip Gemini figure analysis and only write discovered figure metadata.",
    )
    return parser


def main() -> int:
    # FIX: Configure stderr/stdout encoding for Windows compatibility
    try:
        if hasattr(sys.stderr, 'reconfigure'):
            sys.stderr.reconfigure(encoding='utf-8')
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8')
    except (AttributeError, OSError):
        pass  # Not all Python versions/platforms support this

    parser = build_parser()
    args = parser.parse_args()

    try:
        metadata = analyze_pdf(args)
    except (HTTPError, URLError) as exc:
        log(f"Network error: {exc}")
        return 1
    except Exception as exc:
        log(f"Error: {exc}")
        return 1

    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
