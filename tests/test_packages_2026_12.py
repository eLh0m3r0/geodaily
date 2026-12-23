"""
The 2026-12-23 review: big number, breadth of the prompt, lead / grid /
blindspot rules, storyline continuity by meaning, final fact check. Cases are
from the 11-01..12-23 issues; the suffix is the issue's date.
"""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.ai import fact_check, geo, semantic
from src.ai.continuity import ContinuityJudge, clean_label
from src.ai.editorial import content_words
from src.ai.perspective_analyzer import PerspectiveAnalyzer
from src.ai.simple_multi_stage_analyzer import SimplifiedMultiStageAnalyzer
from src.ai.storylines import StorylineIndex, distinctive_tokens, label_for
from src.content.selected_fulltext import clean_text, fetch_full_texts
from src.models import (AIAnalysis, Article, BigNumber, DevelopingItem, IssueContent, QuickHit,
                        SourceCategory)


def story(title, why="w", overlooked="o", pred="p", terms=(), sources=None, impact=8, urgency=7, novelty=7):
    return AIAnalysis(story_title=title, why_important=why, what_overlooked=overlooked, prediction=pred,
                      impact_score=impact, urgency_score=urgency, novelty_score=novelty,
                      sources=sources or ["https://x.com/" + title[:5]], signal_terms=list(terms))


def art(title, url, source="Outlet", perspective="western_mainstream", state=False, cluster=None,
        summary="", relevance=0.0):
    return Article(source=source, source_category=SourceCategory.MAINSTREAM, title=title, url=url,
                   summary=summary or title, published_date=datetime.now(timezone.utc) - timedelta(hours=2),
                   cluster_id=cluster, source_perspective=perspective, state_affiliated=state,
                   relevance_score=relevance)


class WordModel:
    """Stand-in for MiniLM: cosine of stemmed content words."""
    DIM = 4096

    def embed(self, texts):
        import zlib
        for t in texts:
            v = np.zeros(self.DIM, dtype=np.float32)
            for w in content_words(t, stem=True):
                v[zlib.crc32(w.encode()) % self.DIM] += 1
            v[0] += 1e-3
            yield v


@pytest.fixture
def embeddings():
    semantic.set_model(WordModel())
    semantic._text_vectors.clear()
    semantic._article_vectors.clear()
    yield
    semantic.set_model(None)
    semantic._text_vectors.clear()
    semantic._article_vectors.clear()


@pytest.fixture
def analyzer():
    a = SimplifiedMultiStageAnalyzer.__new__(SimplifiedMultiStageAnalyzer)
    a.mock_mode, a.history, a.meta = False, [], {}
    a.storylines = StorylineIndex([])
    return a


@pytest.fixture
def persp():
    p = PerspectiveAnalyzer.__new__(PerspectiveAnalyzer)
    p.mock_mode, p.client, p.meta = True, None, {}
    p.recent_topics, p.recent_blindspots = [], []
    p.storylines = StorylineIndex([])
    return p


def replies(analyzer, *texts):
    calls = []

    def small_call(prompt):
        calls.append(prompt)
        return texts[len(calls) - 1], 10, 5, 0.001
    analyzer._small_call = small_call
    return calls


# ---------------------------------------------------------------- package 1

def test_amount_keeps_its_currency():
    f = SimplifiedMultiStageAnalyzer._striking_figure
    assert f("The EU released 805 million euros for Kyiv")[1] == "€805 million"
    assert f("Moscow will spend 17.1 trillion rubles on its army")[1] == "17.1 trillion rubles"
    assert f("Seoul approved a 50 billion won fund")[1] == "50 billion won"
    assert f("A $12 billion missile sale")[1] == "$12 billion"
    assert f("Turnout reached 61 percent")[1] == "61%"
    assert f("They won 45 seats")[1] == "45"


def test_short_units_are_written_out_1223():
    f = SimplifiedMultiStageAnalyzer._plain_amount
    assert [f(v) for v in ("$2bn", "€1.5m", "3 tn yen", "12 m", "35%")] == \
        ["$2 billion", "€1.5 million", "3 trillion yen", "12 m", "35%"]


def test_shared_figure_blocks_only_the_same_topic_1221(analyzer):
    mine = BigNumber("50", "Miners killed when the Chinakuri coal shaft in India collapsed.")
    issue = IssueContent(stories=[story("Fresh lead")],
                         quick_hits=[QuickHit(text="Lebanon indicted 50 former officials over the 2020 Beirut port blast.")])
    assert analyzer._big_number_reason(mine, issue, {}) is None
    issue.quick_hits[0].text = "At least 50 miners died in a collapsed coal shaft at Chinakuri."
    assert analyzer._big_number_reason(mine, issue, {}) == "figure already in the issue"


def test_second_chance_sees_the_whole_day_and_the_whole_issue_1221(analyzer):
    shown = [art("Lead event", "https://a/0", cluster="c0"),
             art("Sudan floods displace 103,000", "https://a/1", cluster="c1")]
    pool = shown + [art("Peru's congress approves a $70 billion budget", "https://a/2", "A", "latam", cluster="c2"),
                    art("Peru approves $70 billion budget", "https://a/3", "B", "latam", cluster="c2"),
                    art("Minister gives speech", "https://a/4", cluster="c3")]
    issue = IssueContent(stories=[story("Lead event", sources=["https://a/0"])],
                         quick_hits=[QuickHit(text="Sudan's floods displaced 103,000 people.", url="https://a/1")],
                         developing=[DevelopingItem("Tigray war", "Ethiopia said 45 rebels surrendered.")])
    analyzer._bn_soft_dropped = []
    calls = replies(analyzer, json.dumps([{"value": "$70 billion", "context": "Peru's budget for 2027.",
                                           "article_index": 2}]))
    analyzer._repair_issue(issue, shown, pool=pool)
    head, listing = calls[0].split("Articles:")
    assert "103,000" in head and "45 rebels" in head
    assert "Sudan" not in listing and "speech" not in listing and listing.count("Peru") <= 2
    assert issue.big_number.value == "$70 billion"


def test_promotion_may_leave_four_quick_hits_as_a_last_resort_1221(analyzer):
    issue = IssueContent(stories=[story("Fresh lead")], quick_hits=[
        QuickHit(text="Sudan's army said floods displaced 1.4 million people in Darfur camps.")] +
        [QuickHit(text=f"Chile's foreign ministry summoned envoy {c}.") for c in "abcd"])
    analyzer._apply_editorial_rules(issue, [])
    assert issue.big_number is None
    analyzer._repair_issue(issue, [])
    assert issue.big_number.value == "1.4 million" and len(issue.quick_hits) == 4


# ---------------------------------------------------------------- package 2

def _day():
    pool = []
    persps = ["western_mainstream", "middle_east", "south_asia", "east_asia", "global_south"]
    for e in range(30):     # big Middle East / Western events, 5 outlets each
        pool += [art(f"Iran event {e} report {p}", f"https://w/{e}/{p}", f"O{i}", p, cluster=f"w{e}")
                 for i, p in enumerate(persps)]
    for region, place in (("african", "Kenya"), ("latam", "Peru"), ("south_asia", "Nepal")):
        for e in range(7):  # small regional events
            pool += [art(f"{place} parliament vote {e} by {s}", f"https://{place}/{e}/{s}", s, region,
                         cluster=f"{place}{e}") for s in "ab"]
    return pool


def test_prompt_is_broad_and_keeps_regional_slots(analyzer):
    chosen = analyzer._prefilter_articles(_day(), cap=60)
    per_event = {}
    for a in chosen:
        per_event[a.cluster_id] = per_event.get(a.cluster_id, 0) + 1
    assert len(chosen) <= 60
    assert sorted(per_event.values(), reverse=True)[:5] == [4] * 5
    assert all(n <= 2 for n in sorted(per_event.values(), reverse=True)[5:])
    for place in ("Kenya", "Peru", "Nepal"):
        assert sum(1 for c in per_event if c.startswith(place)) >= 4, place
    assert analyzer.meta["prompt_events"] == len(per_event) >= 21


def test_entertainment_never_takes_a_main_slot_1223(analyzer):
    star = _event("star", "Clint Eastwood, actor and Oscar-winning director, dies", 12, ["western_mainstream", "east_asia"])
    chosen = analyzer._prefilter_articles(star + _day(), cap=60)
    assert not any(a.cluster_id == "star" for a in chosen)


def test_triage_drops_and_merges_1223(analyzer, embeddings):
    """The strikes on Ukraine, split into two small clusters, become one
    event with a main slot; the obituary leaves the prompt."""
    a = "Russian missile strikes kill six in Zaporizhzhia overnight"
    b = "Russian missile strikes on Zaporizhzhia kill six"
    small = _event("z1", a, 4, WIDE) + _event("z2", b, 3, ["ukrainian", "east_asia", "latam"])
    pool = _event("star", "Hollywood titan dead at 96", 12, WIDE) + _day() + small

    def small_call(prompt):
        if "pairs of headlines" in prompt:
            reply = re.findall(r"^(P\d+): .*Zaporizhzhia.* \|\| .*Zaporizhzhia", prompt, re.M)
        else:       # the merged event may be named again: must not fail
            reply = [int(re.search(r"^(\d+): Hollywood", prompt, re.M).group(1))]
        return json.dumps(reply), 10, 5, 0.001
    analyzer.MAX_PAIRS = 10_000      # the made-up day's titles are all alike
    analyzer._small_call = small_call
    analyzer._triage = analyzer._triage_events(pool)
    assert len({x.cluster_id for x in small}) == 1
    assert analyzer.meta["triage"]["merged"] and analyzer.meta["triage"]["dropped"]
    chosen = analyzer._prefilter_articles(pool, cap=60)
    assert sum(1 for x in chosen if "Zaporizhzhia" in x.title) == 4
    assert "star" not in {x.cluster_id for x in chosen}


def test_deadly_news_is_never_dropped_as_off_topic_1223(analyzer):
    pool = _event("star", "Hollywood titan dead at 96", 12, WIDE) + \
        _event("z", "Mother and two daughters killed in Russian attack on Zaporizhzhia", 11, WIDE) + _day()
    replies(analyzer, "[0, 1]", "[0, 1]")
    assert analyzer._triage_events(pool)["drop"] == {"star"}


def test_drop_answer_survives_a_failed_merge_answer_1223(analyzer, embeddings):
    pool = _event("star", "Hollywood titan dead at 96", 12, WIDE) + _day()
    replies(analyzer, "no idea", "[0]")
    triage = analyzer._triage_events(pool)
    assert triage == {"drop": {"star"}} and "merge_error" in analyzer.meta["triage"]


def test_failed_triage_leaves_report_counts_in_charge(analyzer):
    replies(analyzer, "no idea")
    analyzer._triage = analyzer._triage_events(_day())
    assert len(analyzer._prefilter_articles(_day(), cap=60)) == 60


def test_missing_comma_between_lines_does_not_cost_a_second_call_1223(analyzer):
    broken = '{"big_stories": [\n  {"a": "x"}\n  {"a": "y"\n   "b": 2}\n]}'
    assert analyzer._loads_issue(broken) == {"big_stories": [{"a": "x"}, {"a": "y", "b": 2}]}
    quoted = '{"big_stories": [\n  {\n    "a": "Trump says "no plan" on Iran, "for now"",\n    "b": 2}]}'
    assert analyzer._loads_issue(quoted) == {"big_stories": [{"a": 'Trump says "no plan" on Iran, "for now"', "b": 2}]}
    with pytest.raises(json.JSONDecodeError):
        analyzer._loads_issue('{"a": 1, "b": }')


def test_event_line_tells_how_widely_an_event_is_reported(analyzer, monkeypatch):
    from src.config import Config
    monkeypatch.setattr(Config, "ENABLE_NEWSLETTER_HISTORY", False)
    prompt = analyzer._build_single_call_prompt(analyzer._prefilter_articles(_day()), 3)
    assert "Event: w0 (reported by 5 outlets, 5 perspective groups)" in prompt
    assert "Today is " in prompt


def test_full_text_replaces_the_summary_only_when_it_is_the_article(monkeypatch):
    from src.config import Config
    monkeypatch.setattr(Config, "FETCH_FULL_CONTENT", True)
    good = art("Kenya parliament impeaches deputy president", "https://a/1")
    wall = art("Peru congress approves budget", "https://a/2")
    dead = art("Nepal votes", "https://a/3")
    body = "Kenya's parliament voted on Tuesday to impeach the deputy president over corruption claims. " * 8
    wall_text = "We use cookies to improve this site and show you relevant content every day. " * 10

    def fetch(url):
        if url.endswith("3"):
            raise OSError("403")
        return {"1": "Share this\n" + body, "2": wall_text}[url[-1]]
    stats = fetch_full_texts([good, wall, dead], fetch=fetch, budget_s=5)
    assert stats["fetched"] == 1 and good.full_content.startswith("Kenya's parliament voted")
    assert not wall.full_content and not dead.full_content


def test_boilerplate_paragraphs_are_dropped():
    assert clean_text("Menu\nSubscribe to our newsletter today for more stories like this one\n"
                      "The ministers met in Geneva on Friday to discuss the border dispute again.") == \
        "The ministers met in Geneva on Friday to discuss the border dispute again."


# ---------------------------------------------------------------- package 3

def _event(cid, title, n, perspectives):
    return [art(f"{title} {i}", f"https://{cid}/{i}", f"{cid}-{i}", perspectives[i % len(perspectives)], cluster=cid)
            for i in range(n)]


WIDE = ["western_mainstream", "middle_east", "south_asia"]


def test_thin_lead_gives_way_to_a_widely_reported_story_1221(analyzer):
    analyzer.mock_mode = True
    pool = _event("a", "Senate blocks defense bill", 4, WIDE) + _event("b", "Senate passes chip controls", 11, WIDE)
    issue = IssueContent(stories=[story("US Senate blocks defense bill", sources=["https://a/0"], impact=9),
                                  story("Senate passes AI chip controls", sources=["https://b/0"], impact=8)])
    analyzer._ensure_covered_lead(issue, pool)
    assert issue.stories[0].story_title == "Senate passes AI chip controls" and analyzer._lead_changed
    replies(analyzer, '{"subject": "Chip curbs pass", "preheader": "Beijing vows a response."}')
    issue.email_subject = "The defense bill falls"
    analyzer._bn_soft_dropped = []
    analyzer._repair_issue(issue, [])
    assert issue.email_subject == "Chip curbs pass"


@pytest.mark.parametrize("scores,second", [
    ({"impact": 9, "urgency": 9, "novelty": 9}, 9),   # 12-19: ships hit in Romanian waters
    ({"impact": 9}, 6),                               # 11-01: Hormuz vs riots in Frankfurt
])
def test_extraordinary_or_much_bigger_lead_stays(analyzer, scores, second):
    analyzer.mock_mode = True
    pool = _event("a", "Drones hit ships", 4, WIDE) + _event("b", "Other", 11, WIDE)
    issue = IssueContent(stories=[story("Drones hit ships", sources=["https://a/0"], **scores),
                                  story("Other", sources=["https://b/0"], impact=second)])
    analyzer._ensure_covered_lead(issue, pool)
    assert issue.stories[0].story_title == "Drones hit ships"


def test_grid_groups_carry_every_outlet(persp):
    members = _event("a", "Kenya vote", 8, ["western_mainstream"])
    assert len(persp._group_articles(members)["western"]) == 8


def test_reports_outside_the_cluster_join_the_story(persp, embeddings):
    persp.mock_mode = False
    inside = [art("Drone strikes hit merchant ships in Romanian Black Sea waters", f"https://a/{i}", f"S{i}",
                  "middle_east", cluster="c") for i in range(2)]
    split = art("Merchant ships hit by drone strikes in Romanian Black Sea waters", "https://b/1", "BBC")
    other = art("Romanian parliament debates pension reform", "https://b/2", "Euronews")
    s = story("Drone strikes hit three merchant ships in Romanian waters", sources=["https://a/0"],
              terms=["Romania", "Black Sea"])
    urls = {a.url for a in persp.story_articles(s, inside + [split, other])}
    assert urls == {"https://a/0", "https://a/1", "https://b/1"}


@pytest.mark.parametrize("title,acts", [
    ("US imposes sanctions on Iran's shadow banking networks", True),     # 11-24
    ("OpenAI launches GPT-6.3 Astra", True),                             # 12-11
    ("UK sanctions eight Israeli companies over settlements", True),     # 11-15
    ("Tanker seized by US navy off Oman", True),
    ("Kenya protests US visa rules", False),
    ("Taiwanese voters back ending nuclear-free policy", False),
    ("Tell us about life in Lagos", False),
])
def test_western_actor(title, acts):
    assert bool(geo.western_actor(title)) is acts


def test_western_step_and_lead_topic_are_no_blindspots(persp):
    lead = story("Oil tankers catch fire in Strait of Hormuz after hitting mines, Iran says",
                 why="Iran and the United States trade blame. More.", terms=["Iran", "Strait of Hormuz"])

    def candidate(cid, a, b):
        return [art(a, f"https://{cid}/1", "Dawn", "south_asia", cluster=cid),
                art(b, f"https://{cid}/2", "Al-Monitor", "middle_east", cluster=cid)]
    arts = candidate("e1", "US revokes visas of nine Latin Americans", "US revokes nine visas over China links") + \
        candidate("e2", "Tehran orders forces to target US ships", "Iran security chief: orders given on US ships") + \
        candidate("e3", "Eleven coal miners killed in Balochistan", "Gunmen kill 11 coal miners in Kohlu")
    found = persp._blindspot_candidates([lead], arts)
    assert [c[0].cluster_id for c in found] == ["e3"]
    assert any("a step by United States" in a for a in persp.meta["grid_actions"])


# ---------------------------------------------------------------- package 4

HISTORY = [{"date": "2026-12-16",
            "stories": ["Russia and Ukraine begin largest prisoner exchange of the war"],
            "story_terms": [["Russia", "Ukraine"]],
            "quick_hits": ["Ousted Bangladeshi leader Sheikh Hasina plans to return from exile in India."],
            "developing": [], "big_number": "", "blindspot": ""}]


def test_continuation_with_only_generic_names_is_found_1217(embeddings):
    text = "Russia and Ukraine completed their largest prisoner exchange of the war, US envoys said."
    index = StorylineIndex(HISTORY)
    assert index.match(text) is None            # the word lists missed it
    link = ContinuityJudge(index).link(text)
    assert link and link.entry.date == "2026-12-16"


def test_one_shared_name_no_longer_ties_unrelated_items_1126(embeddings):
    text = "Bangladesh raises garment wages 36% after protests as unrest spreads under Hasina's rivals"
    index = StorylineIndex(HISTORY)
    assert index.match(text)
    assert ContinuityJudge(index).link(text) is None


def test_model_verdict_decides_and_names_the_topic(embeddings, analyzer):
    analyzer.storylines = StorylineIndex(HISTORY)
    swap = "Russia and Ukraine completed their largest prisoner exchange of the war."
    stale = "Sheikh Hasina plans to return from exile in India."
    fresh = "Peru's congress approved a budget."
    calls = replies(analyzer, json.dumps([
        {"item": 0, "continues": "E0", "topic": "Ukraine prisoner swap", "new_fact": True},
        {"item": 1, "continues": "E1", "topic": "Hasina's return", "new_fact": False}]))
    issue = IssueContent(stories=[story("Volcano erupts in Iceland")],
                         quick_hits=[QuickHit(text=t) for t in (swap, stale, fresh)])
    analyzer._judge_continuity(issue)
    assert len(calls) == 1 and "Peru" not in calls[0] and "Volcano" not in calls[0]
    analyzer._apply_storyline_rules(issue)
    assert [d.storyline for d in issue.developing] == ["Ukraine prisoner swap"]
    assert [h.text for h in issue.quick_hits] == [fresh]
    assert analyzer.meta["continuity"] == {"items": 4, "asked": 2, "continuing": 2}


def test_failed_model_call_leaves_the_similarity_rules_in_charge(embeddings, analyzer):
    analyzer.storylines = StorylineIndex(HISTORY)
    replies(analyzer, "sorry")
    hit = QuickHit(text="Russia and Ukraine completed their largest prisoner exchange of the war.")
    issue = IssueContent(stories=[story("Volcano erupts in Iceland")], quick_hits=[hit])
    analyzer._judge_continuity(issue)
    analyzer._apply_storyline_rules(issue)
    assert len(issue.developing) == 1 and "error" in analyzer.meta["continuity"]


def test_labels():
    for term, label in [("tel aviv", "Tel Aviv"), ("abu dhabi", "Abu Dhabi"), ("los angeles", "Los Angeles"),
                        ("raf fairford", "RAF Fairford"), ("abelardo de la espriella", "Abelardo de la Espriella")]:
        assert label_for(term) == label
    distinctive_tokens("COP31")
    assert label_for("cop31") == "COP31"
    assert clean_label("serbia election.") == "Serbia election"
    assert clean_label("a much too long label for this section") == ""


def _checked(analyzer, issue, arts, reply):
    analyzer._bn_soft_dropped = []
    stories = [r for r in reply if r["id"].startswith("S")]
    # one call per story, then the short items in groups of five
    calls = replies(analyzer, *([json.dumps(stories)] * len(issue.stories)),
                    json.dumps([r for r in reply if r not in stories]), "[]", "[]")
    analyzer._final_fact_check(issue, arts)
    return calls


def test_fact_check_fixes_errors_and_rejects_invented_figures(analyzer):
    arts = [art("Senate votes 50-47 on bill", "https://a/0", cluster="c",
                summary="The Senate voted 50-47 to block the bill on Friday. A new vote is due on January 12."),
            art("Peru budget", "https://a/1", summary="Peru's congress approved a $70 billion budget.")]
    s = story("Senate blocks bill", why="The Senate voted 52-47 to block the bill on Friday, ending a long streak.",
              pred="In the next 72 hours, silence would suggest talks have stalled.", sources=["https://a/0"])
    issue = IssueContent(stories=[s], quick_hits=[
        QuickHit(text="Peru's congress approved a $90 billion budget.", url="https://a/1")])
    calls = _checked(analyzer, issue, arts, [
        {"id": "S0.why", "error": "contradiction", "detail": "vote was 50-47",
         "fix": "The Senate voted 50-47 to block the bill on Friday, ending a long streak."},
        {"id": "S0.watch", "error": "vague", "detail": "no event",
         "fix": "A new Senate vote is due on January 12; a second defeat would push the bill into next year."},
        {"id": "H0", "error": "contradiction", "detail": "wrong sum",
         "fix": "Peru's congress approved an $80 billion budget."}])
    assert "S0.why:" in calls[0] and "SOURCES:" in calls[0]
    assert "50-47" in s.why_important and "January 12" in s.prediction
    assert "$90 billion" in issue.quick_hits[0].text      # the invented 80 was refused ...
    assert any("H0" in u for u in analyzer.meta["fact_check"]["unresolved"])   # ... and flagged
    assert analyzer.meta["fact_check"]["fixed"] == 2


def test_corrected_toll_reaches_the_preheader_1223(analyzer):
    a = art("Strikes on Kyiv kill 14", "https://a/0", summary="At least 14 people were killed.", cluster="c")
    s = story("Strikes hit Kyiv", why="At least 10 people were killed in the strikes.", sources=["https://a/0"])
    issue = IssueContent(stories=[s], preheader="At least 10 killed as missiles hit Kyiv.")
    _checked(analyzer, issue, [a], [
        {"id": "S0.why", "error": "contradiction", "detail": "14 killed", "fix": "At least 14 people were killed in the strikes."},
        {"id": "S0.preheader", "error": "contradiction", "detail": "14 killed", "fix": "At least 14 killed as missiles hit Kyiv."}])
    assert "14" in s.why_important and issue.preheader == "At least 14 killed as missiles hit Kyiv."


def test_excerpt_blindness_is_not_an_error_1223(analyzer):
    long_text = "Filler sentence about the region. " * 80 + "It was a 'heinous and inhumane crime' that wounded 20 people."
    a = art("Strikes hit Paktika", "https://a/0", cluster="c")
    a.full_content = long_text
    s = story("Strikes hit Paktika", why="Kabul called it a 'heinous and inhumane crime' and said 20 people were wounded.",
              sources=["https://a/0"])
    _checked(analyzer, IssueContent(stories=[s]), [a], [
        {"id": "S0.why", "error": "unsupported", "detail": "quote not in sources",
         "fix": "Kabul condemned it and said people were wounded in the strikes."}])
    assert "heinous" in s.why_important
    assert analyzer.meta["fact_check"]["unresolved"] == [] and analyzer.meta["fact_check"]["fixed"] == 0


def test_fact_check_drops_wrong_items_but_keeps_four_quick_hits(analyzer):
    arts = [art(f"Item {i}", f"https://a/{i}") for i in range(6)]
    issue = IssueContent(stories=[story("Lead", sources=["https://a/5"])],
                         quick_hits=[QuickHit(text=f"Item {i} happened in Chile.", url=f"https://a/{i}") for i in range(5)],
                         big_number=BigNumber("45", "People.", "https://a/5"))
    _checked(analyzer, issue, arts, [{"id": k, "error": "contradiction", "fix": "drop"} for k in ("H1", "H3", "B")])
    assert len(issue.quick_hits) == 4 and issue.big_number is None
    assert analyzer.meta["fact_check"]["dropped"] == 2


def test_failed_fact_check_ships_the_issue(analyzer):
    def boom(prompt):
        raise RuntimeError("timeout")
    analyzer._small_call = boom
    issue = IssueContent(stories=[story("Lead", sources=["https://a/0"])])
    analyzer._final_fact_check(issue, [art("Lead", "https://a/0")])
    assert issue.stories and "error" in analyzer.meta["fact_check"]


@pytest.mark.parametrize("text,vague", [
    ("In the next 72 hours, watch for a reply.", True),
    ("Silence from Tehran would suggest talks stalled.", True),
    ("The ceasefire starts on December 24; strikes after that would break it.", False),
])
def test_vague_outlook(text, vague):
    assert bool(fact_check.VAGUE_OUTLOOK.search(text)) is vague
