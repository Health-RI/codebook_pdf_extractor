"""
PDF Processor — Docling-first extraction with PyMuPDF fallback + table structure detection.

Outputs per-element records with:
  id, type, text, page (1-indexed), bbox {l,t,r,b}, origin (topleft|bottomleft)
  table_data: if element is a table, contains {headers, rows, cells}

The origin field tells the renderer which coordinate system the bbox uses:
  - bottomleft: PDF native (y increases upward) — needs flip for screen coords
  - topleft:    Screen/display coords (y increases downward) — use directly
"""

from __future__ import annotations

import logging
import os
import tempfile
from typing import Dict, List, Optional, Tuple

import fitz  # PyMuPDF

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Visual checkmark detection config
# ---------------------------------------------------------------------------
# Green color thresholds (RGB, 0-1 range) — for green circles like ✅
GREEN_MIN = (0.0, 0.4, 0.0)
GREEN_MAX = (0.4, 1.0, 0.5)
# Minimum green pixel ratio in a cell to consider it marked
GREEN_RATIO_THRESHOLD = 0.05  # 5% of cell pixels must be green


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_page_count(pdf_bytes: bytes) -> int:
    logger.info("Getting page count")
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    n = len(doc)
    doc.close()
    logger.info(f"Page count: {n}")
    return n


def render_page(
    pdf_bytes: bytes,
    page_idx: int,
    scale: float = 2.0,
    highlights: Optional[List[Dict]] = None,
) -> bytes:
    """Render a PDF page as PNG bytes, optionally with yellow highlight rectangles."""
    logger.debug(f"Rendering page {page_idx} at scale {scale}")
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    page = doc[page_idx]
    page_h = page.rect.height

    if highlights:
        for h in highlights:
            if h.get("page", page_idx + 1) - 1 != page_idx:
                continue

            l, t_raw, r, b_raw = h["l"], h["t"], h["r"], h["b"]

            if h.get("origin", "bottomleft") == "bottomleft":
                y0 = page_h - t_raw
                y1 = page_h - b_raw
            else:
                y0 = t_raw
                y1 = b_raw

            rect = fitz.Rect(l, y0, r, y1).normalize()

            if rect.is_valid and not rect.is_empty and rect.intersects(page.rect):
                page.draw_rect(
                    rect,
                    color=(0.96, 0.62, 0.0),
                    fill=(1.0, 0.94, 0.30),
                    fill_opacity=0.42,
                    width=2.5,
                    overlay=True,
                )

    mat = fitz.Matrix(scale, scale)
    pix = page.get_pixmap(matrix=mat)
    result = pix.tobytes("png")
    doc.close()
    logger.debug(f"Page {page_idx} rendered, {len(result)} bytes")
    return result


def extract_elements(pdf_bytes: bytes, icons: bool = False) -> Tuple[List[Dict], str]:
    """
    Extract document elements from PDF.

    Tries Docling first with table structure detection enabled, 
    falls back to PyMuPDF block-level + table extraction.
    
    icons=True enables visual green checkmark detection via PyMuPDF 
    pixel analysis. This is useful for PDFs with green circle checkmarks
    (like ✅) that do not appear as text.
    """
    logger.info(f"extract_elements called, icons={icons}, pdf size={len(pdf_bytes)} bytes")

    try:
        logger.info("Trying Docling extraction with table structure...")
        elements, text = _docling_extract(pdf_bytes)
        logger.info(f"Docling succeeded: {len(elements)} elements, {len(text)} chars of text")
    except ImportError as e:
        logger.warning(f"Docling not installed ({e}), falling back to PyMuPDF")
        elements, text = _pymupdf_extract(pdf_bytes)
    except Exception as e:
        logger.warning(f"Docling failed ({type(e).__name__}: {e}), falling back to PyMuPDF")
        elements, text = _pymupdf_extract(pdf_bytes)

    # If icons=True, run visual checkmark detection and merge into text
    if icons:
        try:
            logger.info("Running visual checkmark detection...")
            visual_marks = _detect_visual_checkmarks(pdf_bytes)
            if visual_marks:
                text = _merge_visual_marks(text, visual_marks)
                logger.info(f"Merged {len(visual_marks)} visual marks into text")
            else:
                logger.info("No visual checkmarks detected")
        except Exception as e:
            logger.warning(f"Visual checkmark detection failed: {e}")

    return elements, text


# ---------------------------------------------------------------------------
# Visual checkmark detection via PyMuPDF pixel analysis
# ---------------------------------------------------------------------------

def _detect_visual_checkmarks(pdf_bytes: bytes) -> List[Dict]:
    """
    Scan all pages for green-colored cells in tables.
    
    Returns list of marks: [{page, row_idx, col_idx, cell_text, confidence}]
    """
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    marks: List[Dict] = []
    
    for page_num in range(len(doc)):
        page = doc[page_num]
        
        # Try to find tables on this page
        try:
            tabs = page.find_tables()
            if not tabs.tables:
                continue
                
            for tab_idx, tab in enumerate(tabs.tables):
                try:
                    # Get table cells with their bounding boxes
                    cells = tab.cells
                    if not cells:
                        continue
                    
                    # Get table data for context
                    tab_data = tab.extract()
                    
                    for row_idx, row in enumerate(cells):
                        for col_idx, cell_rect in enumerate(row):
                            # Skip header row
                            if row_idx == 0:
                                continue
                            
                            # Check if cell has green content
                            if _cell_has_green_checkmark(page, cell_rect):
                                cell_text = ""
                                if tab_data and row_idx < len(tab_data) and col_idx < len(tab_data[row_idx]):
                                    cell_text = str(tab_data[row_idx][col_idx] or "")
                                
                                marks.append({
                                    "page": page_num + 1,
                                    "table_idx": tab_idx,
                                    "row_idx": row_idx,
                                    "col_idx": col_idx,
                                    "cell_text": cell_text,
                                    "confidence": 0.85,
                                    "method": "pixel_green"
                                })
                                logger.debug(f"Page {page_num+1}, table {tab_idx}, cell ({row_idx},{col_idx}): green checkmark detected")
                
                except Exception as e:
                    logger.debug(f"Table {tab_idx} analysis failed on page {page_num+1}: {e}")
        
        except Exception as e:
            logger.debug(f"find_tables failed on page {page_num+1}: {e}")
    
    doc.close()
    return marks


def _cell_has_green_checkmark(page: fitz.Page, cell_rect: fitz.Rect) -> bool:
    """
    Check if a table cell contains green pixels (indicating a green checkmark/circle).
    """
    try:
        # Render the cell area at moderate resolution
        mat = fitz.Matrix(2, 2)  # 2x scale for better detection
        
        # Extract pixmap for just this cell
        pix = page.get_pixmap(matrix=mat, clip=cell_rect)
        
        if pix.width == 0 or pix.height == 0:
            return False
        
        # Sample pixels to check for green
        green_pixels = 0
        total_samples = 0
        
        # Sample every 3rd pixel for performance
        step = 3
        for y in range(0, pix.height, step):
            for x in range(0, pix.width, step):
                try:
                    r, g, b = pix.pixel(x, y)[:3]
                    # Check if pixel is green-ish (green > red + threshold, green > blue + threshold)
                    if g > r + 30 and g > b + 30 and g > 80:
                        green_pixels += 1
                    total_samples += 1
                except Exception:
                    pass
        
        if total_samples == 0:
            return False
        
        ratio = green_pixels / total_samples
        logger.debug(f"Cell green ratio: {ratio:.3f} ({green_pixels}/{total_samples})")
        return ratio > GREEN_RATIO_THRESHOLD
        
    except Exception as e:
        logger.debug(f"Cell analysis failed: {e}")
        return False


def _merge_visual_marks(text: str, marks: List[Dict]) -> str:
    """
    Merge visual marks into the extracted text as [VISUAL:checkmark] annotations.
    """
    if not marks:
        return text
    
    # Group marks by page for easier reading
    by_page: Dict[int, List[Dict]] = {}
    for m in marks:
        by_page.setdefault(m["page"], []).append(m)
    
    # Build annotation text
    parts = []
    parts.append("")
    parts.append("--- VISUAL MARK DETECTION ---")
    for page, page_marks in sorted(by_page.items()):
        parts.append("Page " + str(page) + ": " + str(len(page_marks)) + " green checkmarks detected")
        for m in page_marks:
            line = "  Table " + str(m["table_idx"]) + ", Row " + str(m["row_idx"]) + ", Col " + str(m["col_idx"]) + ": [VISUAL:checkmark]"
            if m["cell_text"]:
                line += " (cell content: '" + m["cell_text"] + "')"
            parts.append(line)
    parts.append("--- END VISUAL MARKS ---")
    parts.append("")
    
    return text + chr(10).join(parts)


# ---------------------------------------------------------------------------
# Docling extraction with table support
# ---------------------------------------------------------------------------

def _docling_extract(pdf_bytes: bytes) -> Tuple[List[Dict], str]:
    from docling.document_converter import DocumentConverter
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
    from docling.document_converter import PdfFormatOption

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name
    logger.info(f"PDF written to temp file: {tmp_path}")

    try:
        # Build pipeline options — enable table structure detection
        pipeline_options = PdfPipelineOptions()
        pipeline_options.do_ocr = False
        pipeline_options.generate_picture_images = False
        pipeline_options.generate_page_images = False
        pipeline_options.generate_table_images = False
        
        # Enable table structure detection
        pipeline_options.do_table_structure = True
        pipeline_options.table_structure_options.do_cell_matching = True
        pipeline_options.table_structure_options.mode = TableFormerMode.ACCURATE

        logger.info(f"Docling pipeline: do_table_structure={pipeline_options.do_table_structure}, "
                   f"table_mode={pipeline_options.table_structure_options.mode}")

        converter = DocumentConverter(
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
            }
        )
        logger.info("Starting Docling conversion...")
        result = converter.convert(tmp_path)
        doc = result.document
        logger.info("Docling conversion complete")

        elements: List[Dict] = []
        text_parts: List[str] = []
        eid = 0

        logger.info("Iterating document items...")
        for item, _level in doc.iterate_items():
            item_type = type(item).__name__
            logger.debug(f"Item {eid}: type={item_type}")

            # ---- Text content ----
            text = ""
            if hasattr(item, "export_to_markdown"):
                try:
                    text = item.export_to_markdown(doc).strip()
                except TypeError:
                    try:
                        text = item.export_to_markdown().strip()
                    except Exception as e2:
                        logger.debug(f"export_to_markdown failed for {item_type}: {e2}")
                        text = ""
            elif hasattr(item, "text") and item.text:
                text = item.text.strip()

            if not text:
                eid += 1
                continue

            logger.debug(f"Item {eid} text length: {len(text)}")

            # ---- Provenance ----
            page_no: Optional[int] = None
            bbox: Optional[Dict[str, float]] = None
            origin = "bottomleft"

            if hasattr(item, "prov") and item.prov:
                prov = item.prov[0]
                page_no = getattr(prov, "page_no", None)
                bb = getattr(prov, "bbox", None)
                if bb is not None:
                    bbox = {
                        "l": float(getattr(bb, "l", 0)),
                        "t": float(getattr(bb, "t", 0)),
                        "r": float(getattr(bb, "r", 0)),
                        "b": float(getattr(bb, "b", 0)),
                    }
                    try:
                        from docling_core.types.doc import CoordOrigin
                        if getattr(bb, "coord_origin", None) == CoordOrigin.TOPLEFT:
                            origin = "topleft"
                    except ImportError:
                        pass

            elem: Dict = {
                "id": eid,
                "type": item_type,
                "text": text,
                "page": page_no,
                "bbox": bbox,
                "origin": origin,
            }
            
            # If this is a table, try to extract structured data
            if item_type == "Table" or (hasattr(item, "label") and getattr(item, "label", None) == "table"):
                try:
                    if hasattr(item, "export_to_dataframe"):
                        df = item.export_to_dataframe(doc)
                        elem["table_data"] = {
                            "headers": df.columns.tolist(),
                            "rows": df.values.tolist(),
                            "shape": [len(df), len(df.columns)]
                        }
                        logger.info(f"Table {eid} extracted: {len(df)} rows x {len(df.columns)} cols")
                except Exception as te:
                    logger.warning(f"Failed to extract table data for item {eid}: {te}")
            
            elements.append(elem)
            text_parts.append(f"[ID:{eid}] {text}")
            eid += 1

        logger.info(f"Docling extracted {len(elements)} elements")
        return elements, "\n\n".join(text_parts)

    finally:
        os.unlink(tmp_path)
        logger.info(f"Temp file removed: {tmp_path}")


# ---------------------------------------------------------------------------
# PyMuPDF fallback extraction with table detection
# ---------------------------------------------------------------------------

def _pymupdf_extract(pdf_bytes: bytes) -> Tuple[List[Dict], str]:
    logger.info("Starting PyMuPDF extraction with table detection...")
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    elements: List[Dict] = []
    text_parts: List[str] = []
    eid = 0

    for page_num in range(len(doc)):
        page = doc[page_num]
        
        # Try table detection first
        tables_found = []
        try:
            tabs = page.find_tables()
            if tabs.tables:
                logger.info(f"Page {page_num + 1}: Found {len(tabs.tables)} tables")
                for tab in tabs.tables:
                    try:
                        tab_data = tab.extract()
                        tab_bbox = tab.bbox
                        
                        # Build markdown representation
                        md_lines = []
                        for row in tab_data:
                            md_lines.append("| " + " | ".join(str(cell or "") for cell in row) + " |")
                        
                        table_text = "\n".join(md_lines)
                        
                        elem: Dict = {
                            "id": eid,
                            "type": "Table",
                            "text": table_text,
                            "page": page_num + 1,
                            "bbox": {"l": tab_bbox[0], "t": tab_bbox[1], "r": tab_bbox[2], "b": tab_bbox[3]},
                            "origin": "topleft",
                            "table_data": {
                                "headers": tab.header.names if tab.header else [],
                                "rows": tab_data,
                                "shape": [len(tab_data), len(tab_data[0]) if tab_data else 0]
                            }
                        }
                        elements.append(elem)
                        text_parts.append(f"[ID:{eid}] {table_text}")
                        eid += 1
                        tables_found.append(tab_bbox)
                    except Exception as te:
                        logger.warning(f"Table extraction failed on page {page_num+1}: {te}")
        except Exception as e:
            logger.debug(f"find_tables failed on page {page_num+1}: {e}")

        # Extract remaining text blocks (excluding table areas)
        blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
        logger.debug(f"Page {page_num + 1}: {len(blocks)} blocks, {len(tables_found)} tables")

        for block in blocks:
            if block.get("type") != 0:
                continue

            block_bbox = fitz.Rect(block["bbox"])
            
            # Skip blocks that are inside table areas
            in_table = False
            for tab_bbox in tables_found:
                if block_bbox in fitz.Rect(tab_bbox):
                    in_table = True
                    break
            if in_table:
                continue

            lines: List[str] = []
            for line in block.get("lines", []):
                line_text = "".join(
                    span.get("text", "") for span in line.get("spans", [])
                )
                if line_text.strip():
                    lines.append(line_text.strip())

            text = "\n".join(lines).strip()
            if not text:
                continue

            x0, y0, x1, y1 = block["bbox"]

            elem = {
                "id": eid,
                "type": "TextBlock",
                "text": text,
                "page": page_num + 1,
                "bbox": {"l": x0, "t": y0, "r": x1, "b": y1},
                "origin": "topleft",
            }
            elements.append(elem)
            text_parts.append(f"[ID:{eid}] {text}")
            eid += 1

    n_pages = len(doc)
    doc.close()
    logger.info(f"PyMuPDF extracted {len(elements)} elements from {n_pages} pages")
    return elements, "\n\n".join(text_parts)