"""
Does today's item continue something the reader already has?

Until 2026-12 this was decided by shared names filtered through long stop
lists (storylines.py). A replay of 52 issues showed both failures of that
method: it missed plain continuations that share only generic names (12-17
"Russia and Ukraine completed their largest prisoner exchange" after the
12-16 story; the 11-06 bomb hoaxes; the hacked French fridges) and it tied
unrelated items over one word (11-26 Bangladesh's garment wages to Sheikh
Hasina's return, 11-24 Tajikistan leaving the ICC to an item quoting TASS).

Now meaning decides:
1. sentence embeddings (plus shared names) pick up to three earlier items
   that COULD be the same storyline — most items have none and cost nothing;
2. one short model call says which really are, names the topic for the
   DEVELOPING label and says whether there is a new fact.

Without the model call the similarity alone decides at a stricter
threshold; without embeddings the old name rules do.
"""

import json
import logging
import re
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence

from . import semantic
from .storylines import Entry, StorylineIndex, label_for

logger = logging.getLogger(__name__)

# Replay of 11-01..12-23 (512 items): true continuations start around 0.42,
# where most pairs are still unrelated; above 0.60 nearly all are true.
CANDIDATE_COSINE = 0.42
SURE_COSINE = 0.60
# A shared name is a true link only when the texts are also about the same
# thing (false name links in the replay scored 0.13-0.38)
NAME_LINK_COSINE = 0.40
MAX_CANDIDATES = 3


@dataclass
class Link:
    """Today's item continues `entry`."""
    entry: Entry
    label: str
    new_fact: bool = True
    how: str = ""          # model | similarity | name


def clean_label(label: str) -> str:
    """A usable DEVELOPING label (1-4 words, starts with a capital), or ''."""
    label = re.sub(r"\s+", " ", str(label or "")).strip(" .:;\"'")
    if not label or len(label) > 34 or len(label.split()) > 4 or not re.search(r"[A-Za-z]{3}", label):
        return ""
    return label[:1].upper() + label[1:]


class ContinuityJudge:
    """Links between today's texts and the last issues' entries."""

    def __init__(self, index: Optional[StorylineIndex]):
        self.index = index or StorylineIndex([])
        self._vectors = None          # of index.entries
        self._tried = False
        # text -> Link | None, as decided by the model
        self.verdicts: Dict[str, Optional[Link]] = {}

    # -- similarity ----------------------------------------------------

    def _entry_vectors(self):
        if not self._tried:
            self._tried = True
            self._vectors = semantic.embed_texts([e.text for e in self.index.entries])
        return self._vectors

    def _similar(self, text: str, days: int, kinds: Optional[Iterable[str]]):
        """[(cosine, entry)] best first, or None without embeddings."""
        vectors = self._entry_vectors()
        own = semantic.embed_texts([text]) if vectors is not None else None
        if own is None:
            return None
        allowed = {id(e) for e in self.index._recent(days, kinds)}
        scores = vectors @ own[0]
        return sorted(((float(s), e) for s, e in zip(scores, self.index.entries) if id(e) in allowed),
                      key=lambda p: -p[0])

    def candidates(self, text: str, terms: Sequence[str] = (), days: int = 3,
                   kinds: Optional[Iterable[str]] = None) -> List[Entry]:
        """Earlier items worth asking the model about."""
        similar = self._similar(text, days, kinds)
        named = self.index.match(text, terms, days=days, kinds=kinds)
        out = [e for s, e in (similar or []) if s >= CANDIDATE_COSINE][:MAX_CANDIDATES]
        if named and named[0] not in out:
            out.append(named[0])
        return out

    def link(self, text: str, terms: Sequence[str] = (), days: int = 3,
             kinds: Optional[Iterable[str]] = None) -> Optional[Link]:
        """The earlier item `text` continues, or None. Uses the model's
        verdict when there is one for this text."""
        if text in self.verdicts:
            verdict = self.verdicts[text]
            if verdict is None:
                return None
            recent = {id(e) for e in self.index._recent(days, kinds)}
            return verdict if id(verdict.entry) in recent else None
        similar = self._similar(text, days, kinds)
        named = self.index.match(text, terms, days=days, kinds=kinds)
        if similar is None:
            return Link(named[0], label_for(named[1]), how="name") if named else None
        if named:
            score = next((s for s, e in similar if e is named[0]), 0.0)
            if score >= NAME_LINK_COSINE:
                return Link(named[0], label_for(named[1]), how="name")
        if similar and similar[0][0] >= SURE_COSINE:
            entry = similar[0][1]
            term = max(entry.terms, key=len) if entry.terms else ""
            return Link(entry, label_for(term) if term else "Update", how="similarity")
        return None

    # -- the model's verdict -------------------------------------------

    def judge(self, items: Sequence[dict], call: Callable[[str], str]) -> int:
        """Decide `items` ({"text", "terms", "days", "kinds"}) with one model
        call. Items with no candidate are settled without asking. On any
        failure the similarity rules in link() stay in charge. Returns the
        number of items asked about."""
        asked, entries, blocks = [], [], []
        for item in items:
            text = item["text"]
            found = self.candidates(text, item.get("terms") or (), item.get("days", 3), item.get("kinds"))
            if not found:
                if self._entry_vectors() is not None:
                    self.verdicts[text] = None
                continue
            ids = []
            for e in found:
                if e not in entries:
                    entries.append(e)
                ids.append(entries.index(e))
            asked.append((item, ids))
            blocks.append(f"[{len(asked) - 1}] TODAY: {text}\n" + "\n".join(
                f"   E{i} ({entries[i].date}): {entries[i].text}" for i in ids))
        if not asked:
            return 0
        prompt = (
            "You edit a daily world-news brief. For each item planned for TODAY, decide whether it "
            "CONTINUES one of the earlier items (E…) our readers already got.\n"
            "It continues an earlier item only when it is the same event or the next step in the same "
            "chain of events: the same negotiation, court case, election, disaster, attack and its "
            "aftermath, bill, or military operation. Sharing a country, a leader, a war or a theme is NOT "
            "enough: a new strike on another city, a different law or a different visit is a new event.\n\n"
            + "\n\n".join(blocks) +
            "\n\nReturn ONLY a JSON array with one object per item: "
            '[{"item": 0, "continues": "E3" or null, "topic": "2-4 words naming the running topic, e.g. '
            "'Serbia election', 'Gulf tanker attacks'; a topic, never just a person's name or one vague "
            'word", "new_fact": true if today\'s item tells the reader something the earlier one did not}]. '
            "No commentary.")
        cleaned = re.sub(r"```(?:json)?\s*", "", call(prompt) or "").strip("`").strip()
        match = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if not match:
            raise ValueError("no JSON in the continuity reply")
        for raw in json.loads(match.group()):
            if not isinstance(raw, dict) or not isinstance(raw.get("item"), int) \
                    or not 0 <= raw["item"] < len(asked):
                continue
            item, ids = asked[raw["item"]]
            ref = re.fullmatch(r"E?(\d+)", str(raw.get("continues") or "").strip())
            if not ref:
                self.verdicts[item["text"]] = None
            elif int(ref.group(1)) in ids:
                entry = entries[int(ref.group(1))]
                label = clean_label(raw.get("topic"))
                if not label:
                    label = label_for(max(entry.terms, key=len)) if entry.terms else "Update"
                self.verdicts[item["text"]] = Link(entry, label, raw.get("new_fact") is not False, "model")
        return len(asked)
