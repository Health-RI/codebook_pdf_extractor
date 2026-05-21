"""
Codebook Extractor — FastAPI backend
====================================
Serves the SPA from frontend/ and handles extraction.

Run:
    pip install -r requirements.txt
    python app.py
    -> opens http://localhost:8000 automatically
"""
from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).parent))
from pipeline.pdf_processor import extract_elements, get_page_count, render_page
from pipeline.llm_extractor import (
    call_claude, call_huggingface, call_mistral, call_kimi,
    enrich_provenance, to_csvw,
)

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# App + shared state
# ---------------------------------------------------------------------------
app = FastAPI(title="Codebook Extractor")

_state: Dict[str, Any] = {
    "pdf_bytes": None, "pdf_name": None, "total_pages": 0,
    "elements": [], "tables": [], "csvws": [],
    "extracting": False,
    "progress": {"step": 0, "total": 3, "msg": "", "done": False, "error": None},
}
_stop = threading.Event()

# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------
FRONTEND_DIR = Path(__file__).parent / "frontend"
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.post("/upload")
async def upload(file: UploadFile = File(...)):
    logger.info(f"Upload received: {file.filename}")
    data = await file.read()
    _state.update({
        "pdf_bytes": data, "pdf_name": file.filename,
        "total_pages": get_page_count(data),
        "elements": [], "tables": [], "csvws": [],
        "progress": {"step":0,"total":3,"msg":"","done":False,"error":None},
    })
    logger.info(f"Upload complete: {file.filename}, {_state['total_pages']} pages")
    return {"name": file.filename, "pages": _state["total_pages"]}


@app.get("/page/{idx}")
async def get_page(idx: int, scale: float = 2.0, highlights: str = ""):
    if not _state["pdf_bytes"]:
        raise HTTPException(404, "No PDF")
    hl = json.loads(highlights) if highlights else []
    img = render_page(_state["pdf_bytes"], idx, scale=scale, highlights=hl or None)
    return Response(img, media_type="image/png",
                    headers={"Cache-Control": "no-store"})


class ExtractCfg(BaseModel):
    provider: str = "claude"
    model: str = ""
    api_key: str = ""
    device: str = "cpu"
    icons: bool = False
    

@app.post("/extract")
async def start_extract(cfg: ExtractCfg):
    if not _state["pdf_bytes"]:
        raise HTTPException(400, "No PDF")
    if _state["extracting"]:
        return {"status": "already_running"}

    logger.info(f"Extraction started: provider={cfg.provider}, model={cfg.model}, icons={cfg.icons}")
    _stop.clear()
    _state["extracting"] = True
    _state["tables"] = []
    _state["csvws"] = []

    def _run():
        try:
            _state["progress"] = {"step":1,"total":3,"msg":"Parsing PDF with Docling...","done":False,"error":None}
            logger.info("Step 1/3: Parsing PDF...")
            els, txt = extract_elements(_state["pdf_bytes"], icons=cfg.icons)
            _state["elements"] = els
            logger.info(f"Step 1 complete: {len(els)} elements, {len(txt)} chars of text")
            if _stop.is_set(): return

            _state["progress"] = {"step":2,"total":3,"msg":f"Calling {cfg.provider} ({cfg.model})...","done":False,"error":None}
            logger.info("Step 2/3: Extracting tables via LLM...")
            if cfg.provider == "claude":
                raw = call_claude(txt, cfg.api_key, cfg.model)
            elif cfg.provider == "mistral":
                raw = call_mistral(txt, cfg.api_key, cfg.model)
            elif cfg.provider == "kimi":
                raw = call_kimi(txt, cfg.api_key, cfg.model)
            else:
                raw = call_huggingface(txt, cfg.model, cfg.device)
            logger.info(f"Step 2 complete: {len(raw)} raw tables from LLM")
            if _stop.is_set(): return

            _state["progress"] = {"step":3,"total":3,"msg":"Mapping PDF locations and building CSVW...","done":False,"error":None}
            logger.info("Step 3/3: Mapping provenance and building CSVW...")
            _state["tables"] = enrich_provenance(raw, els)
            csvw_result = to_csvw(_state["tables"])
            _state["csvws"] = csvw_result["csvws"]
            n_tables = len(_state["tables"])
            n_rows = sum(len(t.get("rows", [])) for t in _state["tables"])
            _state["progress"] = {"step":3,"total":3,"msg":f"{n_tables} tables, {n_rows} rows extracted","done":True,"error":None,"count":n_rows}
            logger.info(f"Extraction finished: {n_tables} tables, {n_rows} rows, {len(_state['csvws'])} CSVW groups")
        except Exception as exc:
            logger.error(f"Extraction failed: {exc}", exc_info=True)
            _state["progress"] = {"step":0,"total":3,"msg":str(exc),"done":True,"error":str(exc)}
        finally:
            _state["extracting"] = False

    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started"}

@app.post("/extract/stop")
async def stop_extract():
    logger.info("Extraction stop requested")
    _stop.set()
    _state["extracting"] = False
    _state["progress"].update({"done":True,"msg":"Stopped"})
    return {"status": "stopped"}


@app.get("/extract/status")
async def extract_status():
    return JSONResponse(_state["progress"])


@app.get("/tables")
async def get_tables():
    return JSONResponse(_state["tables"])


@app.get("/csvws")
async def get_csvws():
    return JSONResponse(_state["csvws"])


@app.get("/csvws/download/{idx}")
async def download_csvw(idx: int):
    """Download a specific CSVW group as JSON."""
    if idx < 0 or idx >= len(_state["csvws"]):
        raise HTTPException(404, "CSVW not found")
    return JSONResponse(_state["csvws"][idx])


@app.get("/variables")
async def get_variables():
    # Backward compatibility: flatten tables into old variable format
    variables = []
    for table in _state["tables"]:
        for row in table.get("rows", []):
            var = dict(row)
            var["category"] = table.get("table_name", "")
            var["columns"] = [c.get("name", "") for c in table.get("columns", [])]
            var["active_columns"] = row.get("available_in", [])
            variables.append(var)
    return JSONResponse(variables)


@app.get("/", response_class=HTMLResponse)
async def root():
    return FileResponse(FRONTEND_DIR / "index.html")


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import webbrowser
    threading.Timer(1.2, lambda: webbrowser.open("http://localhost:8000")).start()
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False, log_level="info")