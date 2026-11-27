"""Модели данных, которые текут по конвейеру. Все ответы ИИ проверяются этими схемами."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

SEVERITIES = ["критичная", "высокая", "средняя", "низкая"]
SEV_ORDER = {s: i for i, s in enumerate(SEVERITIES)}

# ISO/IEC/IEEE 29148:2018, п. 5.2.5: свойства отдельного требования
CRITERIA = [
    ("необходимое", "Necessary: без него система не выполнит задачу"),
    ("уместное", "Appropriate: на своём уровне детализации, без лишних проектных решений"),
    ("однозначное", "Unambiguous: понимается только одним способом"),
    ("полное", "Complete: описывает всё, что нужно, без ссылок «уточнить позже»"),
    ("единичное", "Singular: одно требование, а не несколько склеенных"),
    ("выполнимое", "Feasible: реализуемо в разумных ограничениях"),
    ("проверяемое", "Verifiable: можно однозначно проверить тестом или осмотром"),
    ("корректное", "Correct: верно отражает потребность и не противоречит фактам"),
    ("по шаблону", "Conforming: оформлено по принятому шаблону и терминологии"),
]
CRITERIA_NAMES = [c[0] for c in CRITERIA]


def norm_severity(value: Any) -> str:
    v = str(value or "").strip().lower()
    table = {
        "critical": "критичная", "blocker": "критичная", "критично": "критичная", "критический": "критичная",
        "критичный": "критичная", "high": "высокая", "major": "высокая", "высокий": "высокая",
        "medium": "средняя", "средний": "средняя", "moderate": "средняя",
        "low": "низкая", "minor": "низкая", "низкий": "низкая", "info": "низкая",
    }
    if v in SEV_ORDER:
        return v
    return table.get(v, "средняя")


class Line(BaseModel):
    n: int
    section: str = ""
    text: str


class Document(BaseModel):
    name: str
    title: str
    fmt: str
    lines: list[Line]

    def numbered(self, skip_empty: bool = True) -> str:
        out = []
        for ln in self.lines:
            if skip_empty and not ln.text.strip():
                continue
            out.append(f"L{ln.n} | {ln.text}")
        return "\n".join(out)

    def line(self, n: int) -> Line | None:
        if 1 <= n <= len(self.lines):
            return self.lines[n - 1]
        return None


class Requirement(BaseModel):
    id: str = ""
    doc_id: str | None = None
    assigned_id: str | None = None
    part: str | None = None
    type: str = "функциональное"
    section: str = ""
    line: int = 0
    summary: str = ""
    quote: str = ""
    quote_verified: bool = True

    @field_validator("doc_id", "assigned_id", "part", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        if v is None:
            return None
        s = str(v).strip()
        return None if s.lower() in ("", "null", "none", "нет", "-") else s

    @field_validator("line", mode="before")
    @classmethod
    def _line_int(cls, v):
        try:
            return int(str(v).lstrip("Ll").split()[0])
        except Exception:
            return 0

    def short(self) -> str:
        """Короткая ссылка для текста: номер в документе или присвоенный агентом."""
        return self.doc_id or self.assigned_id or "без номера"

    def label(self) -> str:
        if self.doc_id:
            return self.doc_id + (f" ({self.part})" if self.part else "")
        return f"нет ({self.assigned_id})" if self.assigned_id else "нет"


class SegmentResult(BaseModel):
    requirements: list[Requirement] = Field(default_factory=list)


class Hint(BaseModel):
    req_id: str
    word: str
    line: int = 0
    note: str = ""


class Finding(BaseModel):
    fid: str = ""
    source: str
    req_ids: list[str] = Field(default_factory=list)
    criterion: str = ""
    severity: str = "средняя"
    quotes: list[str] = Field(default_factory=list)
    lines: list[int] = Field(default_factory=list)
    problem: str
    fix: str = ""
    title: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return norm_severity(v)


# ---- ответы ИИ ----
class FindingDraft(BaseModel):
    criterion: str = ""
    severity: str = "средняя"
    quote: str = ""
    problem: str
    fix: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return norm_severity(v)


class HintDecision(BaseModel):
    word: str
    is_defect: bool = False
    why: str = ""


class SingleCheck(BaseModel):
    req_id: str = ""
    criteria: dict[str, bool] = Field(default_factory=dict)
    hints_resolved: list[HintDecision] = Field(default_factory=list)
    findings: list[FindingDraft] = Field(default_factory=list)

    @field_validator("criteria", mode="before")
    @classmethod
    def _crit(cls, v):
        if isinstance(v, list):
            out = {}
            for item in v:
                if isinstance(item, dict):
                    name = item.get("name") or item.get("criterion")
                    ok = item.get("ok", item.get("pass", item.get("value", True)))
                    if name:
                        out[str(name)] = bool(ok)
            return out
        if isinstance(v, dict):
            return {str(k): (str(val).lower() in ("true", "1", "да", "yes")) if not isinstance(val, bool) else val
                    for k, val in v.items()}
        return {}


class SetFindingDraft(BaseModel):
    type: str = ""
    req_ids: list[str] = Field(default_factory=list)
    severity: str = "средняя"
    quotes: list[str] = Field(default_factory=list)
    problem: str
    fix: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return norm_severity(v)

    @field_validator("quotes", "req_ids", mode="before")
    @classmethod
    def _listify(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return v


class SetResult(BaseModel):
    findings: list[SetFindingDraft] = Field(default_factory=list)


class CriticGroup(BaseModel):
    fids: list[str]
    keep: bool = True
    severity: str = "средняя"
    title: str = ""
    reason: str = ""
    fix: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return norm_severity(v)


class CriticResult(BaseModel):
    groups: list[CriticGroup] = Field(default_factory=list)


class MergeItem(BaseModel):
    ids: list[str]
    severity: str = ""
    title: str = ""
    fix: str = ""


class MergeResult(BaseModel):
    merges: list[MergeItem] = Field(default_factory=list)


class FinalFinding(BaseModel):
    id: str
    title: str
    kind: str  # "одно требование" | "набор" | "правило"
    criterion: str
    criteria: list[str] = Field(default_factory=list)
    severity: str
    category: str
    req_ids: list[str]
    quotes: list[str]
    lines: list[int]
    problem: str
    fix: str
    sources: list[str]
    from_fids: list[str]


class Question(BaseModel):
    """Закрытый уточняющий вопрос автору документа: ответ выбирается из вариантов."""
    id: str = ""
    kind: str = "дефект"  # "дефект": по найденному замечанию | "пробел": документ об этом молчит
    topic: str = ""
    to: list[str] = Field(default_factory=list)
    req_ids: list[str] = Field(default_factory=list)
    severity: str = "средняя"
    text: str
    options: list[str] = Field(default_factory=list)
    why: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return norm_severity(v)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, v):
        v = str(v or "").strip().lower()
        return "пробел" if v.startswith(("проб", "gap", "пропуск")) else "дефект"

    @field_validator("to", "req_ids", mode="before")
    @classmethod
    def _listify(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return [str(x) for x in v]

    @field_validator("options", mode="before")
    @classmethod
    def _options(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            v = [x for x in v.replace(" / ", ";").split(";")]
        out = []
        for item in v:
            if isinstance(item, dict):
                item = item.get("text") or item.get("label") or item.get("option") or ""
            t = str(item).strip().strip("-•").strip()
            t = t[:1].upper() + t[1:] if t else t
            if t and t.lower().rstrip(".:") not in ("другое", "другой вариант", "свой вариант", "иное") \
                    and t.lower() not in (o.lower() for o in out):
                out.append(t)
        return out[:4]


class QuestionsResult(BaseModel):
    questions: list[Question] = Field(default_factory=list)


class RevisedItem(BaseModel):
    """Одна правка документа после ответов автора: было -> стало."""
    req_id: str = ""  # REQ-NN; пусто, если это новое требование
    section: str = ""  # для нового требования: куда его добавить
    before: str = ""  # заполняет код: дословная цитата из документа
    after: str
    closes: list[str] = Field(default_factory=list)  # Д-NN
    questions: list[str] = Field(default_factory=list)  # ВN
    note: str = ""

    @field_validator("closes", "questions", mode="before")
    @classmethod
    def _listify(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return [str(x) for x in v]


class RevisionResult(BaseModel):
    items: list[RevisedItem] = Field(default_factory=list)
