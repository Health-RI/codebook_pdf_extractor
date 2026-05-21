"""
LLM Extractor — multi-provider structured extraction from codebook text.

Extracts tabular codebook data into CSVW-compatible structured format.
Uses a generalized prompt that auto-detects table patterns.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

SYSTEM_MSG = (
    "You are a medical research data expert. You extract codebook tables into "
    "structured JSON that can be converted to CSVW (CSV on the Web) format. "
    "Focus on tables. Ignore prose, articles, and footnotes unless they provide "
    "essential context for understanding the table."
)

_EXTRACTION_TEMPLATE = """Extract the TABLE data from this research codebook.

The codebook contains tables showing which variables/instruments are available for different conditions, timepoints, or categories.

Each text element is tagged [ID:N] — reference these in source_element_ids for PDF highlighting.

The table may use any of these conventions to indicate availability:
- Checkmark symbols (✓, ✔, ☑) or "X" marks in cells
- Text like "yes", "ja", "available", "included" in cells  
- Filled cells vs empty cells
- Numeric values indicating item counts
- Green circle checkmarks (like ✅) — these appear as [VISUAL:checkmark] markers in the text
- Any colored cell backgrounds or icons

Return ONLY a JSON object with this structure:
{{
  "tables": [
    {{
      "table_name": "descriptive name of the table",
      "table_type": "one_of: timepoint_matrix | disease_matrix | mixed | generic",
      "description": "what this table represents",
      "row_label": "what rows represent, e.g. Instrument / Variable / Item",
      "column_label": "what columns represent, e.g. Timepoint / Disease type / Year range / Category",
      "columns": [
        {{
          "name": "column identifier, e.g. T0 or 1989-heden or NHL",
          "label": "human-readable description",
          "category": "if columns have sub-groups, e.g. Primary outcomes / Tumorgegevens",
          "subcategory": "e.g. Self-regulation / Physical Function, or null"
        }}
      ],
      "rows": [
        {{
          "name": "short identifier, e.g. SeRA or PROMIS_PF_UE",
          "label": "full description",
          "instrument": "parent instrument if sub-scale, or null",
          "n_items": "number of items if stated (integer), or null",
          "response_options": "response scale, or null",
          "notes": "any conditions or caveats, or null",
          "source_element_ids": [IDs from [ID:N] tags],
          "available_in": ["list of column names where this row has a checkmark, X, [VISUAL:checkmark], or any availability indicator"]
        }}
      ]
    }}
  ]
}}

DETECTION RULES:
1. Identify the table structure by looking at headers and row/column patterns.
2. If columns represent timepoints (T0, T1, T2, baseline, follow-up, etc.), this is a timepoint_matrix.
3. If columns represent disease types (NHL, HL, AML, etc.) or year ranges (1989-heden, 2014-heden), this is a disease_matrix.
4. If a row has sub-items (e.g. "PROMIS Global Health" with items 01, 02), create ONE row with the parent name and merge all available columns.
5. "available_in" should list column names where the cell contains ANY mark indicating availability (X, ✓, checkmark, yes, numeric value, etc.).
6. Ignore text outside tables (articles, footnotes, author info) unless needed for context.
7. Return COMPLETE JSON. Do not truncate.

CODEBOOK TEXT:
{text}
"""

_MAX_CHARS = 24_000  # Increased for larger documents


def build_prompt(text: str) -> str:
    original_len = len(text)
    if len(text) > _MAX_CHARS:
        text = text[:_MAX_CHARS] + "\n\n... [document truncated for length]"
        logger.info(f"Prompt truncated from {original_len} to {_MAX_CHARS} chars")
    else:
        logger.info(f"Prompt length: {original_len} chars (no truncation)")
    return _EXTRACTION_TEMPLATE.format(text=text)


# ---------------------------------------------------------------------------
# Provider implementations
# ---------------------------------------------------------------------------

def call_claude(text: str, api_key: str, model: str) -> List[Dict]:
    logger.info(f"Calling Claude, model={model}, text_len={len(text)}")
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    prompt = build_prompt(text)
    logger.info(f"Sending prompt to Claude ({len(prompt)} chars)")

    msg = client.messages.create(
        model=model,
        max_tokens=4096,
        system=SYSTEM_MSG,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = msg.content[0].text
    logger.info(f"Claude response received, {len(raw)} chars")
    logger.debug(f"Claude raw response (first 500 chars): {raw[:500]}")
    return _parse(raw)


def call_mistral(text: str, api_key: str, model: str) -> List[Dict]:
    logger.info(f"Calling Mistral, model={model}, text_len={len(text)}")

    try:
        from mistralai.client import Mistral
    except ImportError:
        from mistralai import Mistral

    client = Mistral(api_key=api_key)
    prompt = build_prompt(text)
    logger.info(f"Sending prompt to Mistral ({len(prompt)} chars)")

    resp = client.chat.complete(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_MSG},
            {"role": "user", "content": prompt},
        ],
    )
    raw = resp.choices[0].message.content
    logger.info(f"Mistral response received, {len(raw)} chars")
    logger.debug(f"Mistral raw response (first 500 chars): {raw[:500]}")
    return _parse(raw)


KIMI_BASE_URL = "https://api.moonshot.ai/v1"


def call_kimi(text: str, api_key: str, model: str) -> List[Dict]:
    logger.info(f"Calling Kimi, model={model}, text_len={len(text)}")
    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=KIMI_BASE_URL)
    prompt = build_prompt(text)
    logger.info(f"Sending prompt to Kimi ({len(prompt)} chars)")

    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_MSG},
            {"role": "user", "content": prompt},
        ],
        max_tokens=4096,
        temperature=0.2,
    )
    raw = resp.choices[0].message.content
    logger.info(f"Kimi response received, {len(raw)} chars")
    logger.debug(f"Kimi raw response (first 500 chars): {raw[:500]}")
    return _parse(raw)


_hf_cache: Dict[str, Any] = {}


def call_huggingface(text: str, model_name: str, device: str = "cpu") -> List[Dict]:
    logger.info(f"Calling HuggingFace, model={model_name}, device={device}, text_len={len(text)}")
    cache_key = f"{model_name}::{device}"
    if cache_key not in _hf_cache:
        logger.info(f"Loading HF model {model_name} on {device}...")
        _hf_cache[cache_key] = _load_hf_pipeline(model_name, device)
        logger.info("HF model loaded")
    else:
        logger.info("Using cached HF model")

    pipe = _hf_cache[cache_key]
    prompt = build_prompt(text)
    messages = [
        {"role": "system", "content": SYSTEM_MSG},
        {"role": "user", "content": prompt},
    ]

    try:
        logger.info("Running HF inference with chat format...")
        output = pipe(messages, max_new_tokens=3000, temperature=0.05, do_sample=True)
        generated = output[0]["generated_text"]
        if isinstance(generated, list):
            generated = generated[-1].get("content", "")
        logger.info(f"HF chat format succeeded, response length: {len(generated)}")
    except Exception as e:
        logger.warning(f"HF chat format failed ({e}), trying plain string fallback...")
        plain = (
            f"<system>{SYSTEM_MSG}</system>\n"
            f"<user>{prompt}</user>\n"
            f"<assistant>"
        )
        output = pipe(plain, max_new_tokens=3000, return_full_text=False)[0]["generated_text"]
        generated = output
        logger.info(f"HF plain format succeeded, response length: {len(generated)}")

    logger.debug(f"HF raw response (first 500 chars): {generated[:500]}")
    return _parse(generated)


def _load_hf_pipeline(model_name: str, device: str):
    import torch
    from transformers import pipeline

    dtype = torch.float16 if device != "cpu" else torch.float32
    logger.info(f"Loading pipeline: model={model_name}, dtype={dtype}, device={device}")
    return pipeline(
        "text-generation",
        model=model_name,
        torch_dtype=dtype,
        device_map=device,
    )


# ---------------------------------------------------------------------------
# JSON parsing (robust)
# ---------------------------------------------------------------------------

def _parse(response: str) -> List[Dict]:
    """
    Extract tables list from LLM response.
    Tolerates markdown fences, trailing text, and tries multiple strategies.
    """
    logger.info(f"Parsing LLM response ({len(response)} chars)")
    text = response.strip()

    # 0. Quick sanity check — if response is huge, the JSON might be truncated
    if len(text) > 1000 and not text.rstrip().endswith("}"):
        logger.warning("Response doesn't end with }}, may be truncated — attempting repair")
        last_brace = text.rfind("}")
        if last_brace > 0:
            text = text[:last_brace + 1]
            logger.info(f"Trimmed to last brace at position {last_brace}")

    # 1. Try direct JSON parse
    try:
        data = json.loads(text)
        tables = _unwrap(data)
        logger.info(f"Direct JSON parse succeeded: {len(tables)} tables")
        return tables
    except json.JSONDecodeError as e:
        logger.debug(f"Direct JSON parse failed: {e}")

    # 2. Extract from markdown code block
    for pat in [r"```json\s*([\s\S]*?)\s*```", r"```\s*([\s\S]*?)\s*```"]:
        m = re.search(pat, text)
        if m:
            block = m.group(1).strip()
            try:
                tables = _unwrap(json.loads(block))
                logger.info(f"Markdown block parse succeeded: {len(tables)} tables")
                return tables
            except json.JSONDecodeError as e:
                logger.debug(f"Markdown block parse failed: {e}")

    # 3. Find outermost JSON object by bracket matching
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        candidate = m.group()
        for end in range(len(candidate), 0, -1):
            try:
                subset = candidate[:end]
                if subset.rstrip()[-1:] != "}":
                    continue
                data = json.loads(subset)
                tables = _unwrap(data)
                logger.info(f"Bracket-matched parse succeeded: {len(tables)} tables")
                return tables
            except (json.JSONDecodeError, IndexError):
                continue
        logger.debug("Bracket matching failed for all subsets")

    # 4. Last resort: try to find ANY JSON array of objects
    array_pat = r"\[\s*\{[\s\S]*\}\s*\]"
    m = re.search(array_pat, text)
    if m:
        try:
            arr = json.loads(m.group())
            if isinstance(arr, list) and all(isinstance(x, dict) for x in arr):
                logger.info(f"Direct array parse succeeded: {len(arr)} tables")
                return arr
        except json.JSONDecodeError:
            pass

    logger.error(f"All parse attempts failed. First 800 chars:\n{text[:800]}")
    logger.error(f"Last 200 chars:\n{text[-200:]}")
    raise ValueError(
        f"Could not parse a JSON object from LLM response. "
        f"Response length: {len(text)} chars. "
        f"First 400 chars:\n{text[:400]}"
    )


def _unwrap(data: Any) -> List[Dict]:
    if isinstance(data, dict):
        return data.get("tables", [])
    if isinstance(data, list):
        return data
    return []


# ---------------------------------------------------------------------------
# CSVW conversion
# ---------------------------------------------------------------------------

def to_csvw(tables: List[Dict]) -> Dict:
    """
    Convert extracted tables to CSVW (CSV on the Web) metadata format.
    """
    csvw_groups = []

    for table in tables:
        table_name = table.get("table_name", "untitled")
        columns = table.get("columns", [])
        rows = table.get("rows", [])

        # Build CSVW schema columns
        csvw_columns = [
            {
                "name": "variable_name",
                "titles": "Variable",
                "datatype": "string",
                "dc:description": table.get("row_label", "Variable or instrument name")
            },
            {
                "name": "variable_label",
                "titles": "Description",
                "datatype": "string",
                "dc:description": "Full description of the variable"
            }
        ]

        # Add a boolean column for each codebook column
        for col in columns:
            col_name = col.get("name", "unknown")
            csvw_columns.append({
                "name": f"has_{col_name}",
                "titles": col_name,
                "datatype": "boolean",
                "dc:description": f"Available for {col.get('label', col_name)}"
            })

        # Build the CSVW metadata
        csvw_group = {
            "@context": "http://www.w3.org/ns/csvw",
            "dc:title": table_name,
            "dc:description": table.get("description", ""),
            "tables": [
                {
                    "url": f"{table_name.lower().replace(' ', '_').replace('/', '_')}.csv",
                    "tableSchema": {
                        "columns": csvw_columns,
                        "primaryKey": "variable_name"
                    }
                }
            ]
        }

        # Build the CSV data rows
        csv_rows = []
        for row in rows:
            available = set(row.get("available_in", []))
            csv_row = {
                "variable_name": row.get("name", ""),
                "variable_label": row.get("label", "")
            }
            for col in columns:
                col_name = col.get("name", "")
                csv_row[f"has_{col_name}"] = col_name in available
            csv_rows.append(csv_row)

        csvw_groups.append({
            "metadata": csvw_group,
            "data": csv_rows,
            "table_name": table_name,
            "table_type": table.get("table_type", "generic")
        })

    return {
        "csvws": csvw_groups,
        "raw_tables": tables
    }


# ---------------------------------------------------------------------------
# Provenance enrichment
# ---------------------------------------------------------------------------

def enrich_provenance(tables: List[Dict], elements: List[Dict]) -> List[Dict]:
    """
    For each row in each table, look up source_element_ids and attach
    the first element that has a valid page + bbox.
    """
    logger.info(f"Enriching provenance for tables with {len(elements)} elements")
    by_id = {e["id"]: e for e in elements}
    matched = 0
    total_rows = 0

    for table in tables:
        for row in table.get("rows", []):
            total_rows += 1
            for eid in row.get("source_element_ids", []):
                elem = by_id.get(eid)
                if elem and elem.get("page") and elem.get("bbox"):
                    row["_page"] = elem["page"]
                    row["_bbox"] = elem["bbox"]
                    row["_origin"] = elem.get("origin", "bottomleft")
                    # Also copy icon info if present
                    if "icons" in elem:
                        row["_icons"] = elem["icons"]
                    matched += 1
                    break

    logger.info(f"Provenance enrichment: {matched}/{total_rows} rows matched to PDF locations")
    return tables