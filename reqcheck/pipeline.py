"""Конвейер из 8 шагов. Каждый шаг записывает свой вход и выход: их показывает веб-интерфейс."""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .check_set import HYBRID_ROLES, PIPELINE_CHECKS, check_set
from .check_single import check_each
from .config import Settings, agent_version
from .critic import critic
from .gaps import checklist_for_ui
from .linter import RULES_FOR_UI, lint
from .llm import LLMError, Stats
from .loader import load_document
from .questions import make_questions
from .report import build_report
from .schemas import CRITERIA
from .segmenter import segment

STEPS = [
    ("load", "Загрузка", "code", "Загрузчик (код, без ИИ): переводит файл в текст, где у каждой строки есть номер и раздел."),
    ("segment", "Нарезка", "ai", "Аналитик-нарезчик: заводит на каждое требование карточку с номером, цитатой и местом. Код проверяет, что цитата дословно есть в документе."),
    ("lint", "Линтер", "code", "Линтер (код, без ИИ): ловит то, что видно простыми правилами (заглушки, пустые разделы, GET для изменения, коды ответа), и подсказывает рецензентам подозрительные слова."),
    ("single", "ИИ: каждое отдельно", "ai", "Рецензент требований: проверяет каждую карточку по 9 критериям ISO 29148 (п. 5.2.5), по запросу на карточку."),
    ("set", "ИИ: всё вместе", "ai", "Команда экспертов (бизнес-аналитик, QA-инженер, архитектор, специалист по ИБ, методолог) смотрит на набор целиком после шага 4 и ищет противоречия и пробелы между пунктами, каждый в своей зоне."),
    ("critic", "Критик", "mix", "Модератор ревью: код проверяет цитаты, ИИ склеивает дубли от разных участников, отсеивает ошибки и придирки, выравнивает критичность."),
    ("questions", "Вопросы", "ai", "Аналитик по работе с заказчиком: готовит закрытые вопросы автору ТЗ с вариантами ответа, по дефектам и по пробелам."),
    ("report", "Отчёт", "code", "Отчёт (код, без ИИ): собирает всё в report.md, report.html и report.json по структуре из ТЗ."),
]
STATS_KEY = {"segment": "segment", "single": "single", "set": "set", "critic": "critic", "questions": "questions"}


def dump(x: Any) -> Any:
    if hasattr(x, "model_dump"):
        return x.model_dump()
    if isinstance(x, list):
        return [dump(i) for i in x]
    if isinstance(x, dict):
        return {k: dump(v) for k, v in x.items()}
    return x


@dataclass
class StepState:
    key: str
    title: str
    kind: str
    role: str
    status: str = "pending"  # pending | running | done | error | skipped
    started: float | None = None
    finished: float | None = None
    summary: str = ""
    progress: dict | None = None
    input: dict = field(default_factory=dict)
    output: dict = field(default_factory=dict)
    stats: dict | None = None
    prompt: dict | None = None
    error: str | None = None

    @property
    def duration(self) -> float | None:
        if self.started is None:
            return None
        return round((self.finished or time.time()) - self.started, 1)


@dataclass
class Job:
    id: str
    mode: str
    model: str
    demo: bool
    doc_name: str
    out_md: str
    created: str = field(default_factory=lambda: datetime.now().strftime("%d.%m.%Y %H:%M"))
    status: str = "queued"  # queued | running | done | error
    error: str | None = None
    steps: list[StepState] = field(default_factory=lambda: [StepState(k, t, kind, r) for k, t, kind, r in STEPS])
    result: dict | None = None
    log: list[dict] = field(default_factory=list)
    started: float | None = None
    finished: float | None = None
    stats: dict | None = None
    transcript: Any = field(default=None, repr=False)  # журнал запросов к ИИ (llm.Transcript)
    llm: Any = field(default=None, repr=False)  # клиент модели: нужен для правок по ответам автора
    ctx: dict | None = field(default=None, repr=False)  # документ, карточки, замечания, вопросы
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def to_dict(self, full: bool = True) -> dict:
        with self.lock:
            steps = []
            for s in self.steps:
                d = asdict(s)
                d["duration"] = s.duration
                if not full:
                    d.pop("input")
                    d.pop("output")
                    d.pop("prompt")
                steps.append(d)
            return {"id": self.id, "mode": self.mode, "model": self.model, "demo": self.demo,
                    "doc_name": self.doc_name, "created": self.created, "status": self.status,
                    "error": self.error, "steps": steps, "result": self.result, "log": self.log[-200:],
                    "duration": round((self.finished or time.time()) - self.started, 1) if self.started else None,
                    "stats": self.stats,
                    "llm_calls": len(self.transcript.items) if self.transcript is not None else 0}

    def say(self, text: str):
        with self.lock:
            self.log.append({"t": datetime.now().strftime("%H:%M:%S"), "text": text})


def new_job(doc_name: str, out_md: str, mode: str, model: str, demo: bool) -> Job:
    return Job(id=uuid.uuid4().hex[:10], mode=mode, model=model, demo=demo, doc_name=doc_name, out_md=out_md)


def run_pipeline(job: Job, input_path: str | Path, llm, settings: Settings | None = None,
                 printer=None) -> Job:
    stats: Stats = llm.stats
    job.transcript = stats.transcript
    job.llm = llm
    workers = settings.max_workers if settings else 8
    steps = {s.key: s for s in job.steps}
    job.status = "running"
    job.started = time.time()

    def start(key: str, inp: dict | None = None):
        s = steps[key]
        with job.lock:
            s.status = "running"
            s.started = time.time()
            s.input = dump(inp or {})
        job.say(f"Шаг {list(steps).index(key) + 1}: {s.title}")
        if printer:
            printer(f"[{list(steps).index(key) + 1}/8] {s.title}...")

    def progress_of(key: str):
        def cb(done: int, total: int):
            with job.lock:
                steps[key].progress = {"done": done, "total": total}
        return cb

    def finish(key: str, out: dict, summary: str):
        s = steps[key]
        with job.lock:
            s.status = "done"
            s.finished = time.time()
            s.output = dump(out)
            s.summary = summary
            if key in STATS_KEY:
                s.stats = stats.step(STATS_KEY[key])
                s.prompt = stats.examples.get(STATS_KEY[key])
        job.say(f"Готово: {s.title}: {summary}")
        if printer:
            printer(f"      {summary} ({s.duration} c)")

    current = "load"
    try:
        # 1. Загрузка
        p = Path(input_path)
        start("load", {"file": job.doc_name, "format": p.suffix.lstrip(".").lower(),
                       "size_kb": round(p.stat().st_size / 1024, 1)})
        doc = load_document(p)
        doc.name = job.doc_name
        nonempty = [ln for ln in doc.lines if ln.text.strip()]
        finish("load", {"title": doc.title, "lines_total": len(doc.lines), "nonempty": len(nonempty),
                        "lines": [ln.model_dump() for ln in doc.lines]},
               f"{len(doc.lines)} строк, {len(nonempty)} с текстом")

        # 2. Нарезка
        current = "segment"
        numbered = doc.numbered()
        start("segment", {"numbered_text": numbered, "chars": len(numbered)})
        cards = segment(doc, llm, progress=progress_of("segment"), workers=workers)
        if not cards:
            raise LLMError("Нарезка не нашла ни одного требования. Проверьте, что в файле есть текст.")
        unverified = sum(1 for c in cards if not c.quote_verified)
        finish("segment", {"cards": cards, "unverified": unverified},
               f"{len(cards)} карточек" + (f", {unverified} с неточной цитатой" if unverified else ""))

        # 3. Линтер
        current = "lint"
        start("lint", {"cards": len(cards), "rules": RULES_FOR_UI})
        lint_findings, hints = lint(doc, cards)
        finish("lint", {"findings": lint_findings, "hints": hints},
               f"+{len(lint_findings)} замечаний, {len(hints)} подсказок для ИИ")

        # 4. Каждое требование отдельно
        current = "single"
        start("single", {"cards": len(cards), "criteria": [{"name": n, "about": a} for n, a in CRITERIA],
                         "hints": hints, "workers": workers})
        per_card, single_findings = check_each(doc, cards, hints, llm, workers=workers,
                                               progress=progress_of("single"))
        errors = sum(1 for r in per_card if r.get("error"))
        finish("single", {"results": per_card, "findings": single_findings},
               f"+{len(single_findings)} замечаний по {len(cards)} карточкам" +
               (f", {errors} не проверено" if errors else ""))

        # 5. Набор целиком: ждёт шаг 4 и видит его находки, чтобы не повторять их и искать проблемы МЕЖДУ пунктами
        current = "set"
        tasks = HYBRID_ROLES if job.mode == "hybrid" else PIPELINE_CHECKS
        known = lint_findings + single_findings
        start("set", {"mode": "гибрид: команда экспертов" if job.mode == "hybrid" else "пайплайн: тематические проверки",
                      "tasks": [{"name": k, "focus": v} for k, v in tasks.items()],
                      "known_findings": len(known), "cards": len(cards)})
        per_task, set_findings = check_set(doc, cards, known, llm, mode=job.mode, workers=workers,
                                           progress=progress_of("set"))
        failed_tasks = [t["check"] for t in per_task if t.get("error")]
        finish("set", {"tasks": per_task, "findings": set_findings},
               f"+{len(set_findings)} замечаний от {len(tasks) - len(failed_tasks)} из {len(tasks)} " +
               ("экспертов" if job.mode == "hybrid" else "проверок") +
               (f", упали: {', '.join(failed_tasks)}" if failed_tasks else ""))

        # 6. Критик
        current = "critic"
        all_findings = lint_findings + single_findings + set_findings
        start("critic", {"findings": all_findings})
        crit = critic(all_findings, doc, cards, llm, workers=min(workers, 6))
        finish("critic", crit,
               f"{crit['input_count']} → {len(crit['confirmed'])} подтверждённых, "
               f"отсеяно {len(crit['dropped'])}, склеено групп {len(crit['merges'])}" +
               ("" if crit["llm_used"] else ", ИИ-критик не ответил"))

        # 7. Вопросы
        current = "questions"
        final = crit["confirmed"]
        start("questions", {"confirmed": [{"id": f.id, "severity": f.severity, "title": f.title} for f in final],
                            "checklist": checklist_for_ui(doc)})
        questions, q_err, gaps = make_questions(final, doc, llm, cards)
        n_gap = sum(1 for q in questions if q.kind == "пробел")
        finish("questions", {"questions": questions, "gaps": [g.topic for g in gaps], "error": q_err},
               f"{len(questions)} вопросов: {len(questions) - n_gap} по дефектам, {n_gap} по пробелам")

        # 8. Отчёт
        current = "report"
        start("report", {"cards": len(cards), "confirmed": len(final), "questions": len(questions),
                         "template": "templates/report.md.j2 + report.html.j2"})
        job.stats = stats.total()
        job.finished = time.time()
        warnings = []
        if errors:
            warnings.append(f"Шаг 4: {errors} требований не проверены: модель не ответила.")
        for t in per_task:
            if t.get("error"):
                warnings.append(f"Шаг 5: проверка «{t['check']}» не выполнена: {t['error']}")
        warnings += crit.get("warnings", [])
        if not crit.get("llm_used") and crit["input_count"]:
            warnings.append("Шаг 6: ИИ-критик не ответил, дубли склеены упрощённо кодом, отсева нет.")
        if q_err:
            warnings.append(f"Шаг 7: вопросы собраны запасным способом: {q_err}")
        passport = {
            "document": doc.title, "file": job.doc_name, "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "model": llm.model_name, "provider": settings.provider if settings and not llm.is_demo else "нет",
            "agent": agent_version(), "mode": ("гибрид: команда экспертов (бизнес-аналитик, QA-инженер, системный архитектор, специалист по ИБ, методолог требований)") if job.mode == "hybrid" else "пайплайн: тематические проверки",
            "duration": round(job.finished - job.started, 1), "llm_calls": job.stats["calls"],
            "tokens": job.stats["prompt_tokens"] + job.stats["completion_tokens"], "demo": llm.is_demo,
            "failed_calls": job.stats.get("failed", 0), "cached_calls": job.stats.get("cached", 0),
            "warnings": warnings, "raw_findings": crit["input_count"],
            "settings": (f"температура {settings.temperature}, seed {settings.seed}, рассуждения "
                         f"{settings.reasoning}" if settings and not llm.is_demo else ""),
        }
        job.ctx = {"doc": doc, "cards": cards, "final": final, "questions": questions}
        files = build_report(job.out_md, passport, doc, cards, per_card, final, questions, crit["dropped"],
                             per_task)
        job.result = {"verdict": files["verdict"], "summary": files["summary"], "files": files["paths"],
                      "warnings": warnings}
        finish("report", {"verdict": files["verdict"], "summary": files["summary"], "files": files["paths"]},
               files["verdict"]["label"])
        job.status = "done"
        job.result["files"]["llm"] = str(save_transcript(stats, job.out_md))
    except Exception as e:  # noqa: BLE001
        msg = str(e) if isinstance(e, (LLMError, FileNotFoundError, ValueError)) else f"{type(e).__name__}: {e}"
        with job.lock:
            s = steps[current]
            s.status = "error"
            s.error = msg
            s.finished = time.time()
            for other in job.steps:
                if other.status in ("pending", "running") and other is not s:
                    other.status = "skipped"
            job.status = "error"
            job.error = msg
            job.finished = time.time()
        job.say("Ошибка: " + msg)
        if printer:
            printer("ОШИБКА: " + msg)
            if not isinstance(e, (LLMError, FileNotFoundError, ValueError)):
                printer(traceback.format_exc())
    return job


def save_transcript(stats: Stats, out_md: str | Path) -> Path:
    """Журнал запросов к ИИ рядом с отчётом: report-x.llm.json."""
    path = Path(out_md).with_suffix(".llm.json")
    path.write_text(json.dumps(stats.transcript.dump(), ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def save_job_json(job: Job, path: Path):
    path.write_text(json.dumps(job.to_dict(), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
