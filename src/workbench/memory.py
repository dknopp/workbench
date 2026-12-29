"""Lessons and notes, searchable by meaning.

* **Lessons** (`memories`) are short and curated: agents pass a few when they finish, or call `remember`. Diffs, logs
  and code are never stored. **Notes** (`notes`) are a task's history: progress, decisions, plans and its description.
* **Embeddings:** fastembed with bge-small-en-v1.5 (384 dimensions), loaded lazily, once. Every document records the
  model that embedded it. Tests use a deterministic hashing embedder (WORKBENCH_EMBEDDER=hash).
* **Dedupe:** a lesson almost the same as an existing one of its kind bumps that one's `uses` instead.
* **Kinds:** a lesson is `code` (about the repo's code, the default) or `harness` (tools, shell, OS, test harness).
* **Scope:** a project's own lessons. Another project's are recalled only when both set `[memory] share = true`.
* **Search:** MongoDB's vector index, or exact cosine in Python when the index isn't there or isn't ready. Without the
  model there is no search: that is an error, but tasks and notes keep working.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import re
import secrets
import threading
import time
import warnings
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from workbench.config import DAY, Config, home
from workbench.exceptions import WorkbenchError
from workbench.store import Store

MODEL = os.environ.get("WORKBENCH_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
DEDUPE = 0.88  # code lessons: cosine at or above this merges into the existing one
DEDUPE_HARNESS = 0.85  # harness notes (restated more often; merging two costs less)
MIN_LESSON = 12  # shorter than this can't be a useful lesson
MAX_LESSON = 400  # characters per lesson
MAX_LESSONS = 5  # per submit
BUDGET = 6000  # characters of recalled lessons (~1,500 tokens)
HARNESS_BUDGET = 1500  # characters of recalled harness notes
KINDS = ("code", "harness")
MAX_QUIRKS = 3  # harness notes per submit
RECALL_HEADING = "# Lessons from earlier work (hints: verify before relying on them)"
HARNESS_HEADING = "# Environment notes (this harness)"
WORD = re.compile(r"[a-z0-9_]{2,}")


# --------------------------------------------------------------------------- embedders


class HashEmbedder:
    """Deterministic, dependency-free: hashed words and word pairs. Good enough to test ranking and scope."""

    name, min_score, dim = "hash-v1", 0.2, 384

    def embed(self, texts: list[str]) -> list[list[float]]:
        """One unit vector per text."""
        out = []
        for text in texts:
            words = WORD.findall(text.casefold())
            vector = [0.0] * self.dim
            for token in words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]:
                digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
                vector[int.from_bytes(digest[:4], "little") % self.dim] += 1.0 if digest[4] & 1 else -1.0
            out.append(_unit(vector))
        return out


class FastEmbedder:
    """fastembed (ONNX, CPU). The model downloads once (~65 MB) into ~/.claude/workbench/models."""

    # bge-small on lesson/task pairs (checked 2026-11-13): related 0.59-0.74, unrelated 0.33-0.50
    min_score, dim = 0.56, 384

    def __init__(self) -> None:
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        warnings.filterwarnings("ignore", message=".*progress bars.*")  # noise on every load, on stderr
        from fastembed import TextEmbedding  # noqa: PLC0415 - heavy; only when memory is actually used

        self.name = f"fastembed:{MODEL}"
        self._model = TextEmbedding(MODEL, cache_dir=str(model_dir()))

    def embed(self, texts: list[str]) -> list[list[float]]:
        """One unit vector per text."""
        return [_unit([float(x) for x in v]) for v in self._model.embed(texts)]


def model_dir() -> Path:
    """Where the embedding model is kept."""
    return home() / "models"


_LOAD, _SAVE = threading.Lock(), threading.Lock()  # tools run in parallel threads


@lru_cache(maxsize=1)
def _load() -> HashEmbedder | FastEmbedder:
    if os.environ.get("WORKBENCH_EMBEDDER") == "hash":  # tests
        return HashEmbedder()
    try:
        return FastEmbedder()
    except Exception as error:
        raise WorkbenchError(
            f"the embedding model can't load ({type(error).__name__}), so lessons and notes can't be searched or "
            f"lessons saved. The first use downloads it (about 65 MB) to {model_dir().as_posix()}: check the connection"
        ) from error


def embedder() -> HashEmbedder | FastEmbedder:
    """The configured embedder. A failure to load is an error, and the next call tries again."""
    with _LOAD:  # so that parallel first calls load the model once
        return _load()


def embed_one(text: str) -> tuple[list[float], str]:
    """(vector, model name)."""
    model = embedder()
    return model.embed([text])[0], model.name


def _unit(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / length for x in vector]


def cosine(left: list[float], right: list[float]) -> float:
    """Similarity of two unit vectors."""
    return sum(x * y for x, y in zip(left, right, strict=False))  # both are unit vectors


# --------------------------------------------------------------------------- writing


def kind_of(lesson: dict) -> str:
    """A lesson's kind; those without one are about code."""
    return lesson.get("kind") or "code"


def clean(text: str) -> str:
    """A lesson as it is stored: one line, no list marker, cut to the maximum length."""
    cleaned = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", str(text or "")).strip()
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= MAX_LESSON else cleaned[: MAX_LESSON - 1].rstrip() + "…"


@dataclass(frozen=True)
class LessonOptions:
    """How lessons are saved."""

    kind: str = "code"
    task: int | None = None
    shared: bool = False
    cap: int = 2000  # lessons kept per project
    dedupe: float = DEDUPE  # a lesson at least this similar is merged into the existing one

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in KINDS:
            raise WorkbenchError(f"kind must be one of: code, harness (got {self.kind!r})")

    @classmethod
    def from_settings(cls, settings: Config, kind: str, task: int | None) -> LessonOptions:
        """The project's settings for one kind of lesson."""
        options = settings.memory
        dedupe = options["dedupe_harness" if kind == "harness" else "dedupe"]
        return cls(kind, task, options["share"], options["cap"], dedupe)


def remember(store: Store, project: str, texts: list[str], options: LessonOptions = LessonOptions()) -> list[dict]:
    """Save lessons; returns what happened to each: {"text", "id", "merged"}."""
    texts = [text for text in map(clean, texts) if len(text) >= MIN_LESSON]
    if not texts:
        return []
    model = embedder()
    vectors = model.embed(texts)
    with _SAVE:
        existing = [lesson for lesson in store.memories(project) if kind_of(lesson) == options.kind]
        saved = []
        for text, vector in zip(texts, vectors, strict=True):
            lesson = _new_lesson(text, vector, model.name, options)
            saved.append(_save(store, project, lesson, existing, options))
        trim(store, project, options.cap)
    return saved


def _new_lesson(text: str, vector: list[float], model: str, options: LessonOptions) -> dict:
    now = time.time()
    return {
        "_id": secrets.token_hex(8),
        "text": text,
        "vec": vector,
        "model": model,
        "task": options.task,
        "source": "lesson",
        "kind": options.kind,
        "shared": options.shared,
        "at": now,
        "updated": now,
        "uses": 1,
        "recalled": 0,
    }


def _save(store: Store, project: str, lesson: dict, existing: list[dict], options: LessonOptions) -> dict:
    """Merge the lesson into the closest existing one, or add it to the database and to `existing`."""
    best = max(existing, key=lambda other: _similarity(lesson, other), default=None)
    if best is not None and _similarity(lesson, best) >= options.dedupe:
        fields = {"updated": lesson["updated"], "shared": options.shared or best.get("shared", False)}
        store.update_memory(project, best["_id"], fields, {"uses": 1})
        return {"text": lesson["text"], "id": best["_id"], "merged": True}
    store.add_memory(project, lesson)
    existing.append({**lesson, "project": project})
    return {"text": lesson["text"], "id": lesson["_id"], "merged": False}


def _similarity(lesson: dict, other: dict) -> float:
    """Cosine when the same model embedded both; otherwise 1 for the same text and 0 for any other."""
    if other.get("vec") and other.get("model") == lesson["model"]:
        return cosine(lesson["vec"], other["vec"])
    return float(lesson["text"].casefold().split() == other["text"].casefold().split())


def trim(store: Store, project: str, cap: int) -> int:
    """Keep at most `cap` memories: the least used, then oldest, go first."""
    lessons = store.memories(project)
    extra = len(lessons) - cap
    if extra <= 0:
        return 0
    for lesson in sorted(
        lessons, key=lambda lesson: (lesson.get("uses", 1) + lesson.get("recalled", 0), lesson.get("updated", 0))
    )[:extra]:
        store.delete_memory(project, lesson["_id"])
    return extra


# --------------------------------------------------------------------------- recall


def search(  # noqa: PLR0913
    store: Store,
    project: str,
    query: str,
    *,
    limit: int = 5,
    share: bool = False,
    kind: str | None = None,
    min_score: float | None = None,
) -> list[tuple[dict, float]]:
    """Memories ranked for `query`: [(memory, score)], best first, above the relevance floor.

    `kind` limits to one kind (None: all). `min_score` replaces the embedder's floor when given."""
    model = embedder()
    floor = model.min_score if min_score is None else min_score
    vector = model.embed([query])[0]
    try:
        hits = store.vector_search(project, vector, model.name, limit * 4, include_shared=share, kind=kind)
    except NotImplementedError:
        hits = [
            (lesson, cosine(vector, lesson["vec"]))
            for lesson in store.memories(project, include_shared=share)
            if lesson.get("vec") and lesson.get("model") == model.name
        ]
    if kind is not None:
        hits = [(lesson, score) for lesson, score in hits if kind_of(lesson) == kind]
    now = time.time()

    def rank(hit: tuple[dict, float]) -> float:
        lesson, score = hit
        age_days = (now - (lesson.get("updated") or lesson.get("at") or now)) / DAY
        use = lesson.get("uses", 1) + lesson.get("recalled", 0)
        return score + 0.03 * math.exp(-age_days / 90) + 0.02 * min(1.0, math.log1p(use) / math.log(20))

    return sorted(((lesson, score) for lesson, score in hits if score >= floor), key=rank, reverse=True)[:limit]


def search_notes(store: Store, project: str, query: str, *, limit: int = 5) -> list[tuple[dict, float]]:
    """A project's task notes (and task descriptions) closest in meaning to `query`, best first."""
    vector, model = embed_one(query)
    notes = store.collection("notes")
    for note in list(notes.find({"project": project, "vec": None})):  # saved while the model couldn't load
        fields = dict(zip(("vec", "model"), embed_one(note["text"]), strict=True))
        notes.update_one({"_id": note["_id"]}, {"$set": fields})
    try:
        hits = store.vector_search(project, vector, model, limit * 2, collection_name="notes")
    except NotImplementedError:
        hits = [(n, cosine(vector, n["vec"])) for n in notes.find({"project": project, "model": model})]
    floor = embedder().min_score
    return sorted((h for h in hits if h[1] >= floor), key=lambda h: -h[1])[:limit]


def _block(store: Store, project: str, heading: str, hits: list[tuple[dict, float]], budget: int) -> str:
    lines, used = [], 0
    for lesson, score in hits:
        where = (lesson.get("project") or project) + (f" T{lesson['task']}" if lesson.get("task") else "")
        line = (
            f"- {lesson['text']}  _({where}, {time.strftime('%Y-%m-%d', time.localtime(lesson.get('at') or 0))}, "
            f"{lesson.get('source', 'lesson')}, match {score:.2f})_"
        )
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        with contextlib.suppress(Exception):
            store.update_memory(
                lesson.get("project") or project, lesson["_id"], {"last_recalled": time.time()}, {"recalled": 1}
            )
    return heading + "\n" + "\n".join(lines) + "\n" if lines else ""


def recall(  # noqa: PLR0913
    store: Store, project: str, query: str, *, limit: int = 5, harness_limit: int = 2, share: bool = False
) -> str:
    """The memory blocks for a task's brief: code lessons, then harness notes ("" when none)."""
    blocks = [
        _block(
            store, project, RECALL_HEADING, search(store, project, query, limit=limit, share=share, kind="code"), BUDGET
        )
    ]
    if harness_limit > 0:
        hits = search(store, project, query, limit=harness_limit, share=share, kind="harness", min_score=-1.0)
        blocks.append(_block(store, project, HARNESS_HEADING, hits, HARNESS_BUDGET))
    return "\n".join(b for b in blocks if b)
