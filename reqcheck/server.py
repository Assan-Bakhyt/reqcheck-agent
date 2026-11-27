"""Локальный веб-интерфейс: загрузка документа, живой прогресс 8 шагов, просмотр и скачивание отчёта.

Запуск: python -m reqcheck.server   (или run.bat / run.command)
"""
from __future__ import annotations

import argparse
import json
import re
import time
from urllib.parse import quote
import socket
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import MODEL_PRESETS, PKG, ROOT, agent_version, get_settings
from .demo_llm import DemoLLM
from .journal import to_markdown
from .llm import LLMClient, LLMError, LLMFatal
from .revise import revise, to_markdown as revise_md
from .loader import SUPPORTED
from .pipeline import Job, new_job, run_pipeline, save_job_json

WEB = PKG / "web"
RUNS = ROOT / "runs"
REPORTS = ROOT / "reports"
SAMPLE = ROOT / "samples" / "requirements.md"

app = FastAPI(title="ReqCheck", version=__version__)
app.mount("/static", StaticFiles(directory=str(WEB)), name="static")
JOBS: dict[str, Job] = {}


def _safe_name(name: str) -> str:
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    stem = re.sub(r"[^\w\-. ]+", "_", stem, flags=re.UNICODE).strip(" .") or "document"
    return stem[:80] + ext


@app.middleware("http")
async def no_stale_static(request, call_next):
    """Браузер не должен держать старые app.js и styles.css после обновления кода."""
    response = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def _asset_version() -> str:
    """Версия статики по времени изменения файлов: новая версия = новый адрес = никакого старого кэша."""
    stamp = max(int((WEB / n).stat().st_mtime) for n in ("app.js", "styles.css", "index.html"))
    return f"{__version__}-{stamp}"


@app.get("/")
def index():
    html = (WEB / "index.html").read_text(encoding="utf-8").replace("__V__", _asset_version())
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/api/config")
def config():
    s = get_settings()
    return {"model": s.model, "provider": s.provider, "has_key": s.has_key, "version": __version__,
            "agent": agent_version(), "sample": SAMPLE.exists(), "formats": list(SUPPORTED),
            "workers": s.max_workers, "presets": MODEL_PRESETS, "reasoning": s.reasoning,
            "temperature": s.temperature}


@app.post("/api/run")
async def run(file: UploadFile | None = File(None), sample: bool = Form(False), mode: str = Form("hybrid"),
              demo: bool = Form(False), model: str = Form("")):
    if any(j.status == "running" for j in JOBS.values()):
        raise HTTPException(409, "Уже идёт прогон. Дождитесь окончания.")
    mode = "pipeline" if mode == "pipeline" else "hybrid"
    settings = get_settings(model or None)
    try:
        llm = DemoLLM() if demo else LLMClient(settings)
    except LLMError as e:
        raise HTTPException(400, str(e))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    if sample or file is None:
        if not SAMPLE.exists():
            raise HTTPException(400, "Нет файла и нет примера.")
        name = SAMPLE.name
        src = run_dir / name
        src.write_bytes(SAMPLE.read_bytes())
    else:
        name = _safe_name(file.filename or "document")
        if Path(name).suffix.lower() not in SUPPORTED:
            raise HTTPException(400, f"Формат не поддерживается. Нужен: {', '.join(SUPPORTED)}")
        src = run_dir / name
        src.write_bytes(await file.read())

    REPORTS.mkdir(exist_ok=True)
    out_md = REPORTS / f"report-{Path(name).stem}-{stamp}.md"
    job = new_job(name, str(out_md), mode, llm.model_name, llm.is_demo)
    JOBS[job.id] = job

    def work():
        run_pipeline(job, src, llm, settings)
        try:
            save_job_json(job, run_dir / "job.json")
            (run_dir / "llm_transcript.json").write_text(
                json.dumps(job.transcript.dump(), ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass

    threading.Thread(target=work, daemon=True).start()
    return {"id": job.id}


def _job(job_id: str) -> Job:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Прогон не найден (сервер перезапускали?)")
    return job


@app.get("/api/jobs/{job_id}")
def job_state(job_id: str, full: int = 0):
    return JSONResponse(_job(job_id).to_dict(full=bool(full)))


@app.get("/api/jobs/{job_id}/steps/{key}")
def job_step(job_id: str, key: str):
    data = _job(job_id).to_dict(full=True)
    for s in data["steps"]:
        if s["key"] == key:
            return JSONResponse(s)
    raise HTTPException(404, "Нет такого шага")


@app.get("/api/jobs/{job_id}/file/{kind}")
def job_file(job_id: str, kind: str, download: int = 0):
    job = _job(job_id)
    if not job.result or kind not in ("md", "html", "json", "revised") or kind not in job.result.get("files", {}):
        raise HTTPException(404, "Отчёт ещё не готов")
    path = Path(job.result["files"][kind])
    media = {"md": "text/markdown; charset=utf-8", "html": "text/html; charset=utf-8",
             "json": "application/json", "revised": "text/markdown; charset=utf-8"}[kind]
    if download:
        return FileResponse(path, media_type=media, filename=path.name)
    return FileResponse(path, media_type=media)


@app.get("/api/jobs/{job_id}/llm")
def llm_list(job_id: str, since: int = 0):
    """Список запросов к ИИ (кратко). since: вернуть только записи с номером больше since и все незавершённые."""
    job = _job(job_id)
    if job.transcript is None:
        return {"items": [], "total": 0}
    items = job.transcript.list()
    if since:
        items = [i for i in items if i["n"] > since or i["status"] == "running"]
    return {"items": items, "total": len(job.transcript.items)}


@app.get("/api/jobs/{job_id}/llm/{n}")
def llm_item(job_id: str, n: int):
    job = _job(job_id)
    rec = job.transcript.get(n) if job.transcript is not None else None
    if not rec:
        raise HTTPException(404, "Нет такого запроса")
    return JSONResponse(rec)


@app.get("/api/jobs/{job_id}/llm-export")
def llm_export(job_id: str, fmt: str = "json"):
    job = _job(job_id)
    items = job.transcript.dump() if job.transcript is not None else []
    stem = Path(job.out_md).stem.replace("report-", "llm-")
    if fmt == "md":
        body = to_markdown(items, job.doc_name, full=False)
        return Response(body, media_type="text/markdown; charset=utf-8", headers=_attachment(stem + ".md"))
    body = json.dumps({"job": job.id, "document": job.doc_name, "model": job.model, "mode": job.mode,
                       "items": items}, ensure_ascii=False, indent=1)
    return Response(body, media_type="application/json", headers=_attachment(stem + ".json"))


@app.post("/api/jobs/{job_id}/revise")
def revise_job(job_id: str, body: dict = Body(...)):
    """Ответы автора на вопросы -> черновик исправленных требований (было / стало)."""
    job = _job(job_id)
    if job.status != "done" or not job.ctx:
        raise HTTPException(409, "Прогон ещё не закончен")
    answers = {str(k): str(v) for k, v in (body.get("answers") or {}).items() if str(v).strip()}
    if not answers:
        raise HTTPException(400, "Нет ответов: выберите хотя бы один вариант")
    ctx = job.ctx
    try:
        items = revise(ctx["doc"], ctx["cards"], ctx["final"], ctx["questions"], answers, job.llm)
    except LLMFatal as e:
        raise HTTPException(400, str(e)) from e
    except LLMError as e:
        raise HTTPException(502, f"Модель не ответила: {e}") from e
    text = revise_md(ctx["doc"], items, ctx["cards"], answers, ctx["questions"])
    path = Path(job.out_md).with_suffix(".revised.md")
    path.write_text(text, encoding="utf-8")
    job.result.setdefault("files", {})["revised"] = str(path)
    by_id = {c.id: c for c in ctx["cards"]}
    return {"items": [it.model_dump() | {"label": by_id[it.req_id].label() if it.req_id else "",
                                         "line": by_id[it.req_id].line if it.req_id else None} for it in items],
            "file": f"/api/jobs/{job.id}/file/revised?download=1"}


def _attachment(name: str) -> dict:
    ascii_name = name.encode("ascii", "ignore").decode() or "download"
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"}


def _free_port(start: int) -> int:
    for port in range(start, start + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start


def main():
    import uvicorn

    ap = argparse.ArgumentParser(description="ReqCheck: веб-интерфейс")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    port = _free_port(args.port or get_settings().port)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  ReqCheck запущен: {url}\n  Остановить: Ctrl+C\n")
    if not args.no_browser:
        def open_when_ready():
            # браузер открываем, только когда сервер уже принимает соединения
            for _ in range(100):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    if sock.connect_ex(("127.0.0.1", port)) == 0:
                        webbrowser.open(url)
                        return
                time.sleep(0.2)
        threading.Thread(target=open_when_ready, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
