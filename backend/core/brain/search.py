"""Local BM25 over the vault: no model, no network, rebuilt only when a note changes.
Ranking is nudged by usage — notes that get opened rise, notes that keep being ignored sink."""
from __future__ import annotations

import math
import re
from collections import Counter

from . import config, notes, usage

STOP = set("""a an and are as at be but by can do does for from has have how i if in into is it its me my no not of
on or our so that the their them then there these they this to too was we were what when where which who why will
with you your just also any all some more most such than very via per use using used get got make made need want
let lets ok yes please thanks hey hi im dont cant wont thing things stuff something""".split())
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.\-]*[a-z0-9]|[a-z0-9]")
FIELDS = (("title", 3.0), ("tags", 2.0), ("summary", 2.0), ("body", 1.0))
UNSEARCHED = {"moc", "dashboard", "pref", "health"}
K1, B = 1.2, 0.75


def tokens(text: str) -> list[str]:
    out = []
    for word in _TOKEN.findall(text.lower()):
        parts = [word] + ([part for part in re.split(r"[._\-]", word) if part] if re.search(r"[._\-]", word) else [])
        out.extend(part for part in parts if len(part) > 1 and part not in STOP)
    return out


class Index:
    def __init__(self, docs):
        self.docs = docs
        self.freqs, self.lengths, df = [], [], Counter()
        for note in docs:
            weighted = Counter()
            for name, weight in FIELDS:
                text = (note.title if name == "title" else " ".join(note.listed("tags")) if name == "tags"
                        else note.summary if name == "summary" else notes.clean(note.body)[:4000])
                for term in tokens(text):
                    weighted[term] += weight
            self.freqs.append(weighted)
            self.lengths.append(sum(weighted.values()) or 1.0)
            df.update(weighted.keys())
        count = len(docs) or 1
        self.idf = {term: math.log(1 + (count - n + 0.5) / (n + 0.5)) for term, n in df.items()}
        self.avg = sum(self.lengths) / count if docs else 1.0

    def score(self, query_terms: set[str], index: int) -> tuple[float, int]:
        freq, length, total, matched = self.freqs[index], self.lengths[index], 0.0, 0
        for term in query_terms:
            tf = freq.get(term)
            if tf:
                matched += 1
                total += self.idf[term] * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / self.avg))
        return total, matched


_index: dict = {"version": None, "value": None}


def index() -> Index:
    version = notes.version()
    if _index["version"] != version:
        docs = [note for note in notes.all_notes() if note.kind not in UNSEARCHED and note.rel != "00 Home.md"]
        _index.update(version=version, value=Index(docs))
    return _index["value"]


def search(text: str, limit: int = config.SEARCH_RESULTS, exclude: set[str] = frozenset(),
           min_score: float = config.MIN_SCORE) -> list[tuple]:
    """[(note, score)] above the relevance floor, best first. Empty when nothing is clearly relevant."""
    terms = set(tokens(text[:4000]))
    if not terms:
        return []
    built, stats = index(), usage.note_stats()
    need = min(2, len(terms))
    hits = []
    for position, note in enumerate(built.docs):
        if note.rel in exclude:
            continue
        score, matched = built.score(terms, position)
        if matched < need:
            continue
        injected, used = stats.get(note.rel, (0, 0))
        score *= 1 + 0.2 * math.log1p(used)
        if injected >= 4 and used == 0:
            score *= 0.7
        if note.kind == "session":
            score *= 0.6
        if score >= min_score:
            hits.append((note, score))
    hits.sort(key=lambda hit: hit[1], reverse=True)
    return hits[:limit]
