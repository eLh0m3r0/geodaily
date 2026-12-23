"""
Final fact check: every sentence of the issue against its own sources.

The copy is written by one long call, then rewritten for readability and
edited by the guardrails; until 2026-12 nothing compared the result with the
articles again. One model call now gets each text next to the articles it
links and reports only errors: a contradiction, or a specific figure, date,
name, title or quote its sources do not contain. Fixes are checked in code
before they are accepted (no figure that is in neither the sources nor the
original), and an item that cannot be fixed is dropped where the issue can
spare it. The same call replaces vague outlooks ("in the next 72 hours",
60 of 147 predictions in 11-12/2026) with the next concrete event.
"""

import json
import logging
import re
from typing import Callable, Dict, List

from ..models import Article, IssueContent
from .editorial import numbers_in, overlap

logger = logging.getLogger(__name__)

STORY_SOURCES = 5
STORY_SOURCE_CHARS = 1600
ITEM_SOURCE_CHARS = 900
MIN_QUICK_HITS = 4
ITEMS_PER_CALL = 5
STORY_FIELDS = {"headline": "story_title", "why": "why_important",
                "overlooked": "what_overlooked", "watch": "prediction"}
# What the inbox shows about the lead (field of the issue, longest allowed)
INBOX_FIELDS = {"S0.subject": ("email_subject", 60), "S0.preheader": ("preheader", 110)}

# An outlook that names no event: a time window, or silence as the outcome
VAGUE_OUTLOOK = re.compile(
    r"\b(?:(?:next|coming|within|in) (?:the )?(?:next |coming )?(?:\d+|few|two|three|several) (?:hours|days)|"
    r"72 hours|silence (?:would|will|from)|if (?:nothing|no one) )", re.I)


def _source_text(article: Article, chars: int) -> str:
    body = getattr(article, "full_content", None) or ""
    summary = article.summary or ""
    text = body if len(body) > len(summary) else summary
    return f"{article.title}. {text}"[:chars]


def _label(article: Article) -> str:
    when = getattr(article, "published_date", None)
    return article.source + (f" ({when.strftime('%d %b %H:%M')})" if when else "")


def _story_articles(story, by_url: Dict[str, Article], articles: List[Article]) -> List[Article]:
    """The story's cited articles, then other reports of the same event."""
    cited = [by_url[u] for u in (story.sources or []) if u in by_url]
    clusters = {getattr(a, "cluster_id", None) for a in cited} - {None}
    more = [a for a in articles if getattr(a, "cluster_id", None) in clusters and a not in cited]
    more.sort(key=lambda a: -len(getattr(a, "full_content", None) or ""))
    return (cited + more)[:STORY_SOURCES]


def check_issue(issue: IssueContent, articles: List[Article], call: Callable[[str], str],
                note: Callable[[str], None], today: str) -> dict:
    """Run the check and apply accepted corrections in place. Returns a
    summary for the issue's meta; raises only if the model call does."""
    by_url = {a.url: a for a in articles}
    texts, sources = {}, {}
    story_blocks, item_blocks = [], []

    for i, story in enumerate(issue.stories):
        arts = _story_articles(story, by_url, articles)
        lines = []
        for key, attr in STORY_FIELDS.items():
            texts[f"S{i}.{key}"] = getattr(story, attr)
            sources[f"S{i}.{key}"] = " ".join(_source_text(a, 20000) for a in arts)
            lines.append(f"S{i}.{key}: {getattr(story, attr)}")
        if i == 0:
            # A corrected toll left the old one in the preheader (12-23 shadow run)
            for key, (attr, _) in INBOX_FIELDS.items():
                if getattr(issue, attr, ""):
                    texts[key], sources[key] = getattr(issue, attr), sources["S0.why"]
                    lines.append(f"{key}: {texts[key]}")
        story_blocks.append("\n".join(lines) + "\nSOURCES:\n" + "\n".join(
            f"- {_label(a)}: {_source_text(a, STORY_SOURCE_CHARS)}" for a in arts))

    singles = [(f"H{i}", h.text, h.url) for i, h in enumerate(issue.quick_hits)]
    singles += [(f"D{i}", d.text, d.url) for i, d in enumerate(issue.developing or [])]
    if issue.big_number:
        singles.append(("B", f"{issue.big_number.value} — {issue.big_number.context}", issue.big_number.url))
    for key, text, url in singles:
        art = by_url.get(url)
        if art is None:
            continue
        # Tolls differ between reports, so the other headlines count as well
        event = getattr(art, "cluster_id", None)
        others = [a for a in articles if event and getattr(a, "cluster_id", None) == event and a is not art][:4]
        texts[key] = text
        sources[key] = " ".join([_source_text(art, 20000)] + [_source_text(a, 2000) for a in others])
        item_blocks.append(f"{key}: {text}\nSOURCE: {_label(art)}: {_source_text(art, ITEM_SOURCE_CHARS)}"
                           + "".join(f"\nALSO: {_label(a)}: {a.title}" for a in others))
    summary = {"checked": len(texts), "fixed": 0, "dropped": 0, "unresolved": []}
    # Small questions: three stories in one call took 29,600 output tokens and
    # ten short items 27,200 (12-23 shadow runs), beyond the 16k budget, and
    # one unusable reply does not lose the rest
    chunks = [item_blocks[i:i + ITEMS_PER_CALL] for i in range(0, len(item_blocks), ITEMS_PER_CALL)]
    answers = []
    for blocks in [[b] for b in story_blocks] + chunks:
        found = _ask(blocks, call, today)
        if found is None:
            note("Fact check: no JSON in a reply")
            summary["unresolved"].append("no reply")
        else:
            answers.extend(found)

    drops = []
    for raw in answers:
        if not isinstance(raw, dict) or raw.get("id") not in texts:
            continue
        key, old = raw["id"], texts[raw["id"]]
        fix = str(raw.get("fix") or "").strip().strip('"')
        why = f"{raw.get('error', 'error')}: {str(raw.get('detail') or '')[:80]}"
        if fix.lower() == "drop":
            if key[0] in "HDB":
                drops.append((key, why))
            else:
                summary["unresolved"].append(f"{key} {why}")
            continue
        if key == "B":
            fix = re.sub(r"^\s*" + re.escape(issue.big_number.value) + r"\s*[—–-]\s*", "", fix)
            old = issue.big_number.context
        problem = _fix_problem(key, old, fix, sources[key])
        if not problem and raw.get("error") == "unsupported" and _supported(old, fix, sources[key]):
            problem = "the sources do contain it"
        if problem:
            note(f"Fact check fix rejected for {key} ({problem}) — {why}")
            if raw.get("error") != "vague" and problem not in ("the sources do contain it", "no change"):
                summary["unresolved"].append(f"{key} {why}")
            continue
        _set(issue, key, fix)
        summary["fixed"] += 1
        note(f"Fact check fixed {key} — {why}")

    # from the back, so earlier positions stay valid
    for key, why in sorted(drops, key=lambda d: (d[0][0], -int(d[0][1:] or 0))):
        if key[0] == "H":
            if len(issue.quick_hits) <= MIN_QUICK_HITS:
                summary["unresolved"].append(f"{key} {why}")
                continue
            text = issue.quick_hits.pop(int(key[1:])).text
        elif key[0] == "D":
            text = issue.developing.pop(int(key[1:])).text
        else:
            text, issue.big_number = issue.big_number.value, None
        summary["dropped"] += 1
        note(f"Fact check dropped {key} — {why}: {text[:60]}")
    return summary


def _ask(blocks: List[str], call: Callable[[str], str], today: str):
    """The errors the model reports for these blocks, None without JSON."""
    prompt = (
        f"You are the fact checker of a daily world-news brief. Today is {today}. Compare each text "
        "below ONCE with its own source articles and report ONLY clear errors; a detail that is merely "
        "left out, rounded or worded differently is not an error:\n"
        "1. \"contradiction\": the sources say something different (who did it, what, where, when, how "
        "many, what is confirmed and what is only claimed). When sources differ, trust the later report: "
        "'did not comment' is outdated once another source quotes a comment, and a higher toll replaces "
        "a lower one.\n"
        "2. \"unsupported\": a specific figure, date, name, title or quotation that is nowhere in the "
        "sources. Excerpts are incomplete, so general background you know to be true is NOT an error.\n"
        "3. \"vague\": only for .watch texts — the text names no concrete upcoming event, or uses a time "
        "window (\"in the next 72 hours\") or silence as the outcome. Replace it with the next scheduled "
        "or expected event in the sources (a vote, meeting, deadline, ruling, report), with its date if "
        "a source gives one, and what its outcome would show. If the sources schedule nothing, name the "
        "next decision or act the parties have announced or face. A mere comment, reply, confirmation "
        "or clarification by someone is never the event. Never invent a date. Max 25 words.\n"
        "For every error write \"fix\": the COMPLETE corrected text, changed as little as possible, in "
        "plain English, no longer than the original; for B give only the corrected sentence after the "
        "dash. The texts of one story (S0.headline, S0.why, ...) must agree with each other: when a "
        "correction makes another of them wrong, correct that one too. Use \"fix\": \"drop\" only when "
        "an H, D or B text is wrong at its core.\n\n"
        + "\n\n".join(blocks) +
        '\n\nReturn ONLY a JSON array, [] if everything is right: [{"id": "S0.why", "error": '
        '"contradiction", "detail": "max 15 words", "fix": "..."}]. No commentary.')
    cleaned = re.sub(r"```(?:json)?\s*", "", call(prompt) or "").strip("`").strip()
    match = re.search(r"\[.*\]", cleaned, re.DOTALL)
    try:
        return json.loads(match.group()) if match else None
    except json.JSONDecodeError:
        return None


def _supported(old: str, fix: str, source: str) -> bool:
    """Everything specific the fix removes (figures, quotations) is in the
    full source after all: the model only saw excerpts of it."""
    def quotes(text):
        return {q.lower() for q in re.findall(r"['\"‘“]([^'\"’”]{8,})['\"’”]", text)}
    gone_figures = numbers_in(old) - numbers_in(fix)
    gone_quotes = quotes(old) - quotes(fix)
    if not gone_figures and not gone_quotes:
        return False
    plain = re.sub(r"\s+", " ", source).lower()
    return gone_figures <= numbers_in(source) and all(q in plain for q in gone_quotes)


def _fix_problem(key: str, old: str, fix: str, source: str) -> str:
    """Why a proposed correction cannot be used, or ''."""
    if not fix or fix == old:
        return "no change"
    if len(fix.split()) > len(old.split()) * 1.25 + 6:
        return "too long"
    new_figures = numbers_in(fix) - numbers_in(old) - numbers_in(source)
    if new_figures:
        return f"figure not in the sources: {sorted(new_figures)}"
    if key in INBOX_FIELDS and len(fix) > INBOX_FIELDS[key][1]:
        return "too long for the inbox"
    if key.endswith(".watch"):
        return "still vague" if VAGUE_OUTLOOK.search(fix) else ""
    if key.endswith(".headline") and (len(fix) > 90 or fix.endswith("?")):
        return "not a headline"
    if overlap(old, fix) < 0.3:
        return "a different text"
    return ""


def _set(issue: IssueContent, key: str, text: str) -> None:
    if key in INBOX_FIELDS:
        setattr(issue, INBOX_FIELDS[key][0], text)
    elif key[0] == "S":
        index, _, field = key[1:].partition(".")
        if field == "headline":
            text = text.rstrip(".")
        setattr(issue.stories[int(index)], STORY_FIELDS[field], text)
    elif key[0] == "H":
        issue.quick_hits[int(key[1:])].text = text
    elif key[0] == "D":
        issue.developing[int(key[1:])].text = text
    else:
        issue.big_number.context = text
