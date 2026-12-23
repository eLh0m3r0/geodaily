"""
Simplified Multi-Stage AI Analyzer with SINGLE API call.

This module provides transparent multi-stage analysis but with only ONE API call
to minimize costs while maintaining decision transparency.
"""

import asyncio
import json
import re
import time
import logging
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass
from datetime import datetime

from ..models import Article, AIAnalysis, ContentType, QuickHit, BigNumber, IssueContent, DevelopingItem
from ..config import Config
from ..archiver.ai_data_archiver import ai_archiver
from .cost_controller import ai_cost_controller
from .api_utils import extract_response_text, response_tokens_and_cost, load_recent_newsletter_titles
from .llm_client import build_llm_client, ai_credentials_present
from .editorial import (format_history_block, history_texts, is_off_brand, is_repeat,
                        load_issue_history, numbers_in, overlap, reads_choppy, sentence_stats,
                        to_sentence_case, headline_overclaims, earlier_year, content_words)
from .storylines import StorylineIndex, label_for
from .continuity import ContinuityJudge, Link
from . import fact_check

logger = logging.getLogger(__name__)


class SimplifiedMultiStageAnalyzer:
    """
    Simplified multi-stage analyzer that does all analysis in a SINGLE API call.
    This maintains transparency while minimizing costs.
    """
    
    def __init__(self):
        # Poznamka: drive tu byla primo kontrola ANTHROPIC_API_KEY. Po prechodu
        # na konfigurovatelneho poskytovatele by takova kontrola poslala celou
        # analyzu do mock rezimu a vydani by vyslo s vymyslenym obsahem.
        self.mock_mode = Config.DRY_RUN or not ai_credentials_present()
        # What the last issues already told the reader (stories, quick hits,
        # big number, blindspot) — steers the prompt and the post-filters.
        self.history = []
        if Config.ENABLE_NEWSLETTER_HISTORY:
            try:
                self.history = load_issue_history(Config.NEWSLETTERS_DIR, days=Config.NEWSLETTER_HISTORY_DAYS)
            except Exception as e:
                logger.warning(f"Issue history unavailable: {e}")
        # Running storylines (names that identify an event across days): a
        # story, quick hit or blindspot that continues one is recognised even
        # when every word of the copy changed.
        self.storylines = StorylineIndex([])
        if Config.ENABLE_NEWSLETTER_HISTORY:
            try:
                self.storylines = StorylineIndex(load_issue_history(Config.NEWSLETTERS_DIR, days=5))
                self.week_history = load_issue_history(Config.NEWSLETTERS_DIR, days=7)
            except Exception as e:
                logger.warning(f"Storyline history unavailable: {e}")
        self.meta: Dict[str, Any] = {}

        if not self.mock_mode:
            try:
                self.client = build_llm_client()
                logger.info(f"Initialized simplified multi-stage analyzer "
                            f"({Config.AI_PROVIDER}, model {Config.AI_MODEL})")
            except Exception as e:
                logger.error(f"Failed to initialize AI client: {e}")
                self.mock_mode = True
                self.client = None
        else:
            self.mock_mode = True
            self.client = None
            logger.info("Using mock mode for simplified multi-stage analyzer")
    
    async def analyze_articles_single_call(self, articles: List[Article], target_stories: int = 1) -> IssueContent:
        """
        Produce one issue's content in a SINGLE API call: the big story
        (plus optional secondary stories), 6-8 quick hits, and the big number.

        Args:
            articles: List of articles to analyze
            target_stories: Number of deep-analysis stories (1 = big story only)

        Returns:
            IssueContent (stories may be empty on failure — caller decides)
        """
        print(f"🔍 Starting simplified multi-stage analysis of {len(articles)} articles")
        logger.info(f"Simplified analysis started: {len(articles)} articles → {target_stories} deep stories + quick hits")
        self.target_stories = target_stories

        start_time = time.time()

        if self.mock_mode:
            issue = self._create_mock_issue(articles, target_stories)
            self._apply_editorial_rules(issue, articles)
            issue.meta = {"provider": "mock", "model": "mock", "served_model": "mock"}
            return issue

        self._extra = [0, 0, 0.0]
        # What can never run, and which clusters are one event
        self._triage = self._triage_events(articles)
        # Event-aware pre-filter: keep corroborated, perspective-diverse events
        sorted_articles = self._prefilter_articles(articles, cap=60)
        prompt_article_count = len(sorted_articles)
        # Real article text for the few that reach the prompt (the pipeline's
        # own enrichment is skipped above 100 articles, i.e. every day)
        from ..content.selected_fulltext import fetch_full_texts
        self.meta["full_text"] = fetch_full_texts(sorted_articles)

        # Build the comprehensive prompt for single API call
        # No reserve story in the prompt: a fourth story plus extra quick hits
        # pushed DeepSeek's reasoning past 32k tokens (18-minute analysis in
        # the 10-06 shadow runs). A demotion may leave 2 stories; DEVELOPING
        # carries the running story.
        prompt = self._build_single_call_prompt(sorted_articles, target_stories)

        # Budget check before spending API tokens
        cost_estimate = ai_cost_controller.estimate_cost(len(prompt), "analysis")
        budget_check = ai_cost_controller.check_budget_allowance(cost_estimate.estimated_cost)
        if not budget_check['allowed']:
            logger.error(f"AI analysis blocked by budget: {budget_check['reason']} "
                         f"(daily ${budget_check['current_daily_cost']:.2f}/${budget_check['daily_limit']:.2f})")
            return IssueContent()

        try:
            # Archive the request
            ai_archiver.archive_ai_request(
                prompt=prompt,
                articles_summary=f"Single-call analysis of {len(sorted_articles)} articles",
                cluster_index=0,
                main_article_title="Multi-stage comprehensive analysis"
            )

            # SINGLE API CALL - does all stages internally
            print(f"📡 Making single API call for comprehensive analysis...")
            response = self.client.messages.create(
                model=Config.AI_MODEL,
                max_tokens=self._analysis_budget(),
                messages=[{"role": "user", "content": prompt}]
            )

            response_text = extract_response_text(response)
            input_tokens, output_tokens, cost = response_tokens_and_cost(response, prompt, response_text)
            served_model = self._served_model(response)

            # Parse the comprehensive response
            issue = self._parse_issue_response(response_text, sorted_articles)

            # One corrective retry if the model returned malformed JSON —
            # far better than silently publishing mock content.
            if not issue.stories:
                logger.warning("First response was not parseable JSON, retrying with corrective message")
                retry_response = self.client.messages.create(
                    model=Config.AI_MODEL,
                    max_tokens=self._analysis_budget(),
                    messages=[
                        {"role": "user", "content": prompt},
                        {"role": "assistant", "content": response_text or "(empty)"},
                        {"role": "user", "content": "Your previous reply was not valid JSON in the requested "
                                                    "format. Return ONLY the JSON object in the exact format "
                                                    "requested — no markdown fences, no commentary."}
                    ]
                )
                retry_text = extract_response_text(retry_response)
                r_in, r_out, r_cost = response_tokens_and_cost(retry_response, prompt, retry_text)
                input_tokens += r_in
                output_tokens += r_out
                cost += r_cost
                issue = self._parse_issue_response(retry_text, sorted_articles)
                if issue.stories:
                    response_text = retry_text

            # Readability gate: if the copy came back too dense, run one
            # "simplify" rewrite pass before publishing.
            if issue.stories:
                issue.stories, gate_in, gate_out, gate_cost = self._apply_readability_gate(issue.stories)
                input_tokens += gate_in
                output_tokens += gate_out
                cost += gate_cost
                self._apply_editorial_rules(issue, sorted_articles, pool=articles, judge=True)
                fix_in, fix_out, fix_cost = self._repair_issue(issue, sorted_articles, pool=articles)
                self._final_fact_check(issue, articles)
                input_tokens += fix_in + self._extra[0]
                output_tokens += fix_out + self._extra[1]
                cost += fix_cost + self._extra[2]

            total_tokens = input_tokens + output_tokens
            ai_cost_controller.record_cost(cost, total_tokens, "single_call_analysis")

            # Archive the response (one entry per analysis)
            if issue.stories:
                for i, analysis in enumerate(issue.stories):
                    ai_archiver.archive_ai_response(
                        response_text=response_text,
                        analysis=analysis,  # Single analysis instead of list
                        cluster_index=i,
                        cost=cost / len(issue.stories),
                        tokens=total_tokens // len(issue.stories)
                    )
            else:
                # Archive empty response
                ai_archiver.archive_ai_response(
                    response_text=response_text,
                    analysis=None,
                    cluster_index=0,
                    cost=cost,
                    tokens=total_tokens
                )

            elapsed = time.time() - start_time

            print(f"✅ Analysis complete in {elapsed:.1f}s")
            print(f"   • Input: {len(sorted_articles)} articles")
            print(f"   • Output: {len(issue.stories)} stories + {len(issue.quick_hits)} quick hits")
            print(f"   • Tokens: {input_tokens:,} in / {output_tokens:,} out")
            print(f"   • Cost: ${cost:.4f}")

            logger.info(f"Single-call analysis completed: {len(issue.stories)} stories, "
                        f"{len(issue.quick_hits)} quick hits, cost: ${cost:.4f}, "
                        f"provider {Config.AI_PROVIDER}, model {served_model or Config.AI_MODEL}")
            self.meta.update({
                "provider": Config.AI_PROVIDER,
                "model": Config.AI_MODEL,
                "served_model": served_model or Config.AI_MODEL,
                "analysis_input_tokens": input_tokens,
                "analysis_output_tokens": output_tokens,
                "analysis_cost_usd": round(cost, 5),
                "analysis_seconds": round(elapsed, 1),
            })
            issue.meta = dict(self.meta)
            issue.meta["prompt_articles"] = prompt_article_count

            if not issue.stories:
                # Fail loudly rather than publish generic mock text as analysis.
                logger.error("AI analysis produced no valid stories after retry — failing this run")
            return issue

        except Exception as e:
            logger.error(f"Single-call analysis failed: {e}")
            print(f"❌ Analysis failed: {e}")
            # Do NOT fall back to mock content in production — a missed issue is
            # better than a published newsletter full of fabricated analysis.
            return IssueContent()
    
    # Breadth of the prompt (2026-12-23: 60 articles came from only ~15 of
    # ~280 events because every event could bring four; Africa had 4 of 147
    # big stories in 11-12/2026)
    MAIN_EVENTS = 5            # the day's biggest events keep up to 4 articles
    MAIN_EVENT_ARTICLES = 4
    EVENT_ARTICLES = 2         # every other event
    RESERVED_REGIONS = ("africa", "latam", "asia")
    RESERVED_EVENTS = 4        # events per reserved region, main ones included
    SINGLES = 4                # single-outlet reports of high relevance

    @staticmethod
    def _event_score(members: List[Article]) -> float:
        """Corroboration x perspective diversity x source weight."""
        perspectives = {getattr(m, 'source_perspective', '') for m in members}
        return sum(m.source_weight or 1.0 for m in members) * (1 + 0.5 * (len(perspectives) - 1))

    TRIAGE_EVENTS = 40
    # Pairs of clusters this close may be one event (from 0.85 up the
    # clusterer has already merged them); the model decides each pair
    SAME_EVENT_COSINE = 0.65
    MAX_PAIRS = 10
    _DEADLY_NEWS = re.compile(
        r"\b(?:(?:kill|wound|injur)(?:s|ed|ing)|(?:air ?|drone |missile )strikes?|missiles?|shelling|bomb(?:s|ed|ing)?|"
        r"war|troops|earthquake|floods?|landslide|mudslide)\b", re.I)

    def _triage_events(self, articles: List[Article]) -> dict:
        """Two short calls over the day's biggest events, before anything is
        cut: which can never run ({"drop": event ids}), and which pairs of
        clusters are one event. Those are merged in the articles themselves,
        so coverage counts and the grid see one event.

        Report counts alone chose the prompt until the 12-23 shadow runs: a
        film star's death, a football verdict and a rocket landing held 10 of
        60 places while the day's deadly strikes on Ukraine, split into small
        clusters, never reached the model. The questions stay small on
        purpose: ranking and grouping 100 events at once used up 32,000
        tokens without an answer, 70 events and 14 pairs in one call 23,000.
        Each half fails on its own; without it report counts decide."""
        from collections import defaultdict
        events = defaultdict(list)
        for a in articles:
            if getattr(a, 'cluster_id', None):
                events[a.cluster_id].append(a)
        ranked = sorted(events, key=lambda c: -self._event_score(events[c]))
        if len(ranked) < 10:
            return {}
        titles = {c: min(ms, key=lambda m: (bool(getattr(m, 'state_affiliated', False)),
                                            -(m.source_weight or 1.0))).title[:130]
                  for c, ms in events.items()}
        shown = ranked[:self.TRIAGE_EVENTS]
        report = self.meta["triage"] = {"events": len(shown), "pairs": 0, "merged": [], "dropped": []}

        def ask(question, lines, example):
            reply = self._tracked_call(f"{question} Decide at first sight, do not deliberate.\n\n"
                                       + "\n".join(lines) + f"\n\nReturn ONLY a JSON list of ids, e.g. {example}, or [].")
            match = re.search(r"\[[^\[\]]*\]", reply or "")
            if not match:
                raise ValueError("no list in the reply")
            return {int(n) for n in re.findall(r"\d+", match.group())}

        merged: Dict[str, str] = {}
        try:
            pairs = self._close_pairs(ranked, events)
            report["pairs"] = len(pairs)
            same = ask("Which of these pairs of headlines report the same news event of the last day (one "
                       "meeting, one night of strikes, one disaster), not merely the same topic?",
                       [f"P{i}: {titles[a]} || {titles[b]}" for i, (_, a, b) in enumerate(pairs)],
                       '["P0", "P4"]') if pairs else set()
            for i, (cosine, a, b) in enumerate(pairs):
                into, gone = merged.get(a, a), merged.get(b, b)
                if i not in same or into == gone:
                    continue
                for article in events[gone]:
                    article.cluster_id = into
                events[into] = events[into] + events.pop(gone)
                merged = {k: (into if v == gone else v) for k, v in merged.items()}
                merged[gone] = into
                report["merged"].append(f"{cosine:.2f} {titles[a][:60]} + {titles[b][:60]}")
        except Exception as e:
            logger.warning(f"Merging split events failed: {e}")
            report["merge_error"] = str(e)[:120]
        try:
            out = ask("Which of these headlines can never run in a daily world-affairs brief: sports, "
                      "entertainment, celebrities and their deaths, lifestyle, space launches, yearbooks, "
                      "photo series? People killed by an attack, a war or a disaster are always world news.",
                      [f"{i}: {titles[c]}" for i, c in enumerate(shown)], "[3, 9]")
            # "Mother and two daughters killed in Russian attack" was named too
            dropped = [shown[i] for i in sorted(out)
                       if i < len(shown) and not self._DEADLY_NEWS.search(titles[shown[i]])]
            report["dropped"] = [titles[c][:60] for c in dropped]
            return {"drop": {merged.get(c, c) for c in dropped}}
        except Exception as e:
            logger.warning(f"Event triage failed, report counts decide: {e}")
            report["error"] = str(e)[:120]
            return {}

    def _close_pairs(self, ranked: List[str], events: Dict[str, List[Article]]) -> List[Tuple[float, str, str]]:
        """(cosine, bigger event, smaller event) of clusters whose centres
        are close enough to be one event, closest first."""
        from . import semantic
        ranked = ranked[:150]
        if semantic.article_vectors([a for c in ranked for a in events[c]]) is None:
            return []
        import numpy as np
        centres = np.vstack([semantic.article_vectors(events[c]).mean(axis=0) for c in ranked])
        norms = np.linalg.norm(centres, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        centres = centres / norms
        scores = centres @ centres.T
        pairs = [(float(scores[i, j]), ranked[i], ranked[j]) for i in range(len(ranked))
                 for j in range(i + 1, len(ranked)) if scores[i, j] >= self.SAME_EVENT_COSINE]
        return sorted(pairs, key=lambda p: -p[0])[:self.MAX_PAIRS]

    def _prefilter_articles(self, articles: List[Article], cap: int = 60) -> List[Article]:
        """Event-aware pre-filter to keep the prompt affordable and broad.

        Events rank by corroboration x perspective diversity x source weight.
        The top MAIN_EVENTS bring up to 4 articles from distinct
        perspectives; then Africa, Latin America and Asia are filled up to
        RESERVED_EVENTS each; the remaining events follow with up to 2
        articles, and a few high-relevance single reports close the list."""
        from collections import defaultdict
        from ..perspectives import group_of
        from .geo import region_of
        # Sports and entertainment can never run, but a film star's death is
        # reported everywhere and took main-event slots (12-23 shadow run)
        from .perspective_analyzer import PerspectiveAnalyzer
        triage = getattr(self, "_triage", None) or {}
        titles = defaultdict(list)
        for a in articles:
            titles[getattr(a, 'cluster_id', None) or a.url].append(
                PerspectiveAnalyzer._off_topic(a) or bool(is_off_brand(a.title)))
        on_topic = [a for a in articles
                    if sum(t := titles[getattr(a, 'cluster_id', None) or a.url]) * 2 < len(t)
                    and getattr(a, 'cluster_id', None) not in triage.get("drop", ())]
        if len(on_topic) >= cap:
            articles = on_topic
        events = defaultdict(list)
        singles = []
        for a in articles:
            if getattr(a, 'cluster_id', None):
                events[a.cluster_id].append(a)
            else:
                singles.append(a)
        # shown on each article's Event line, so the model can see how widely
        # an event is reported (it picks the lead)
        self._event_stats = {
            cid: (len({m.source for m in ms}),
                  len({group_of(getattr(m, 'source_perspective', '')) for m in ms}))
            for cid, ms in events.items()}
        if len(articles) <= cap:
            return articles

        def event_region(members):
            regions = [r for r in (region_of(m.title, m.summary) for m in members) if r]
            return max(set(regions), key=regions.count) if regions else None

        def pick(members, limit):
            """Distinct perspectives first, non-state before state."""
            ranked = sorted(members, key=lambda m: (bool(getattr(m, 'state_affiliated', False)),
                                                    -(m.source_weight or 1.0)))
            chosen, seen_p = [], set()
            for m in ranked:
                p = getattr(m, 'source_perspective', '')
                if p not in seen_p:
                    chosen.append(m)
                    seen_p.add(p)
                if len(chosen) == limit:
                    break
            return chosen

        ranked = sorted(events.items(), key=lambda kv: -self._event_score(kv[1]))
        regions = {cid: event_region(ms) for cid, ms in ranked}
        by_relevance = sorted(singles, key=lambda a: -(getattr(a, 'relevance_score', 0) or 0))
        selected: List[Article] = []
        taken = set()

        def add(cid, members, limit):
            if cid in taken or len(selected) >= cap:
                return
            taken.add(cid)
            selected.extend(pick(members, limit)[:cap - len(selected)])

        for cid, members in ranked[:self.MAIN_EVENTS]:
            add(cid, members, self.MAIN_EVENT_ARTICLES)
        used_singles = []
        for region in self.RESERVED_REGIONS:
            have = sum(1 for cid in taken if regions[cid] == region)
            for cid, members in ranked:
                if have >= self.RESERVED_EVENTS:
                    break
                if cid not in taken and regions[cid] == region:
                    add(cid, members, self.EVENT_ARTICLES)
                    have += 1
            for a in by_relevance:
                if have >= self.RESERVED_EVENTS or len(selected) >= cap:
                    break
                if a not in used_singles and region_of(a.title, a.summary) == region:
                    used_singles.append(a)
                    selected.append(a)
                    have += 1
        for cid, members in ranked:
            if len(selected) >= cap - min(self.SINGLES, len(singles) - len(used_singles)):
                break
            add(cid, members, self.EVENT_ARTICLES)
        rest = [a for a in by_relevance if a not in used_singles]
        selected.extend(rest[:max(0, cap - len(selected))])
        self.meta["prompt_events"] = len({a.cluster_id or a.url for a in selected})
        print(f"📊 Pre-filtered {len(articles)} articles to {len(selected)} "
              f"from {self.meta['prompt_events']} events ({len(events)} events considered)")
        return selected

    def _build_single_call_prompt(self, articles: List[Article], target_stories: int) -> str:
        """Build comprehensive prompt for single API call."""

        # Prepare article summaries
        article_texts = []
        for i, article in enumerate(articles):
            # Use full_content if available, otherwise summary
            content = getattr(article, 'full_content', None) or article.summary
            # Enough context for real analytical judgment without blowing the budget
            if len(content) > 600:
                content = content[:597] + "..."

            weight = getattr(article, 'source_weight', 1.0) or 1.0
            perspective = getattr(article, 'source_perspective', 'western_mainstream')
            state_label = ", state-affiliated" if getattr(article, 'state_affiliated', False) else ""
            event = getattr(article, 'cluster_id', None)
            outlets, groups = (getattr(self, "_event_stats", None) or {}).get(event, (0, 0))
            event_line = (f"Event: {event}" + (f" (reported by {outlets} outlets, {groups} perspective groups)"
                                               if outlets > 1 else "") + "\n") if event else ""
            # Safely format article info avoiding f-string issues with braces in content
            article_info = """
[{}] {}
Source: {} (perspective: {}{}, editorial weight {:.1f})
{}Content: {}
URL: {}
""".format(i, article.title, article.source, perspective, state_label, weight, event_line, content, article.url)
            article_texts.append(article_info)

        articles_section = "\n".join(article_texts)

        # Recent coverage context so the briefing doesn't repeat itself day to
        # day: stories AND quick hits, big number and blindspot (the 2026-09
        # review found quick hits and big numbers rerun on consecutive days
        # because only story titles were shown here).
        history_block = ""
        if Config.ENABLE_NEWSLETTER_HISTORY:
            history_block = format_history_block(self.history)
            if not history_block:
                titles = load_recent_newsletter_titles()
                if titles:
                    history_block = ("\nRECENT NEWSLETTER COVERAGE (do NOT re-select these topics unless "
                                     "there is a genuinely new development):\n" + titles + "\n")
            history_block += self._running_storylines_block()
        history_block = f"\nToday is {datetime.now().strftime('%A, %d %B %Y')}.\n" + history_block

        # Use string formatting to avoid f-string issues with article content containing braces
        template = """You write a daily world-news brief for smart readers who are NOT foreign-policy professionals. Each issue has: THE BIG STORY (the one thing worth full attention today), MORE TOP STORIES (the next most consequential distinct events, covered more briefly), ALSO TODAY (a quick world roundup so the reader feels caught up), and THE BIG NUMBER (one striking figure from today's news).
{}
ARTICLES TO ANALYZE:
{}

Build today's issue from the above articles. Deep stories to select: {}.

WRITING STYLE (strict — this is the product):
- Plain English, active voice, US grade 8-9 reading level — reached with plain WORDS, not by chopping sentences.
- Sentences of 12-18 words with a natural rhythm, one idea each, and none over 22 words: split a long sentence at "and", "while", "as" or a semicolon. Never write fragments or strings of 4-7-word sentences ("Kyiv is short. It needs more. Factories take months.") — that reads as a telegram, not journalism. Never open consecutive sentences with "Also".
- Prefer the short common word: "talks" not "negotiations", "help" not "assistance", "about" not "approximately", "use" not "utilize", "end" not "terminate", "rules" not "regulations".
- Headlines in sentence case: capitalize only the first word and proper nouns ("Trump rejects Iran's truce offer", never "Trump Rejects Iran's Truce Offer"). A headline must be literally true to the body: no "record", "first" or superlative the body does not support.
- A headline claims only what is confirmed. If an action is planned, threatened, claimed by one side or not yet confirmed, the headline says so ("plans to", "says", "claims", "threatens", "agrees to discuss") — never "Pakistan and Turkey send troops" when the body says no deployment is confirmed.
- Your own voice states facts only. Judgments ("shows Israel is isolated", "unusually high turnout") must be attributed to whoever makes them, or cut.
- Banned jargon: "inflection point", "strategic calculus", "paradigm", "escalatory dynamics", "operational tempo", "recalibrate", "posture", "leverage" (as a verb), "signal" (as a verb), "underscore". Say what happened in real words.
- Concrete beats abstract: "Iran said it will stop all Gulf oil exports" beats "Tehran signaled export disruption".
- Direct and conversational is good. Vague is not.

SOURCE RULES:
- Articles marked with the same "Event:" id cover the SAME event — treat them as one story and list ALL supporting indices in article_indices.
- article_indices must come from DIFFERENT outlets whenever possible. Never build a story on two articles from the same outlet if any alternative exists.
- Every outlet is a lens, not an oracle. State-affiliated sources are marked — useful for what a government wants amplified, but NEVER the sole basis of a fact anywhere in the issue: not in a story, not in what_overlooked, not in a quick hit or the big number. If only state media report something, attribute it in the text ("TASS reports ...") or leave it out. For a quick hit or the big number, point article_index at a non-state article whenever one covers the event. Reflect single-perspective sourcing in a lower credibility_score.
- The "editorial weight" (0.7-1.3) reflects past reliability — a mild tiebreaker, not a ranking rule. A well-corroborated wire story beats a single-source think-tank essay.

Return this EXACT JSON structure — a single JSON object, no other text:

{{
  "email_subject": "Inbox subject line for the issue, max 45 CHARACTERS. Concrete and curiosity-driven, but NOT a copy of the big story title — say the sharpest fact or stake in fewer words. No emoji, no date, no ALL CAPS.",
  "preheader": "The snippet shown next to the subject in inboxes, max 85 characters. One sentence that CONTINUES the subject with new information — never repeats it.",
  "big_stories": [
    {{
      "article_indices": [0, 3, 5],
      "story_title": "Clear, specific, sentence-case title a non-expert understands — no clichés like 'tensions rise', no jargon",
      "content_type": "breaking_news or analysis or trend",
      "region": "europe or middle_east or indo_pacific or americas or africa or central_asia or global",
      "actor_type": "state or non_state or international_org or mixed",
      "event_type": "diplomatic or military or economic or informational_cyber or humanitarian or political",
      "why_important": "2-3 sentences: what happened and why a smart reader should care. Max 60 words.",
      "what_overlooked": "1-2 sentences that ADD something why_important does not say: a missing fact, a claim nobody has verified (and who makes it), a consequence most coverage skips, or context that changes the meaning. Never restate why_important. Max 35 words.",
      "prediction": "The next concrete event in this story — a vote, meeting, deadline, ruling, report or delivery — with its date when an article gives one, and what its outcome would show. Never invent a date, and never write 'in the next 72 hours' or make silence the outcome. It appears under the heading 'What to watch', so do NOT start with 'Watch'. Max 25 words.",
      "signal_terms": ["2-4 proper nouns that identify THIS event the way a prediction market or news search would name it: countries, leaders, places, organizations (e.g. Iran, Strait of Hormuz). Never generic words like US, war, strikes, talks."],
      "impact_score": 8,
      "urgency_score": 7,
      "scope_score": 8,
      "novelty_score": 6,
      "credibility_score": 9,
      "confidence": 0.85,
      "selection_reasoning": "Why this story over the other candidates"
    }}
  ],
  "quick_hits": [
    {{
      "text": "One sentence, max 25 words, concrete facts: who did what, with a number or name in it.",
      "region": "europe or middle_east or indo_pacific or americas or africa or central_asia or global",
      "article_index": 7
    }}
  ],
  "big_number": {{
    "value": "35%",
    "context": "One sentence: what this number is and why it is striking. Max 25 words.",
    "article_index": 12
  }},
  "big_number_backup": {{
    "value": "1.2 million",
    "context": "Same rules, from a DIFFERENT event than big_number. Used only if big_number cannot run.",
    "article_index": 31
  }}
}}

CONTENT RULES:
1. big_stories: exactly the number of deep stories requested, ranked by geopolitical consequence — most consequential FIRST. Each must cover a DIFFERENT event. The first is THE story of the day — the one a busy reader must know; give it your fullest why_important. Pick it among events reported by at least 5 outlets from 3 perspective groups (see the Event lines), because the issue compares how the world covers it; only an extraordinary event with fewer reports may lead. For stories after the first, keep why_important to max 50 words. The ranking and the scores must agree: no story may have a higher impact_score than a story ranked above it.
2. quick_hits: 8 items, never about a story or storyline the reader already got (listed above), each about a DIFFERENT event than ALL of the big_stories and than each other — never restate any selected story as a quick hit, not even from a different angle — and never a rerun of a quick hit from recent issues (a follow-up is fine only when it states the new fact). Every quick hit must involve a government, an international organization, an armed group or a cross-border consequence, and must NAME the actor ("Japan's foreign ministry protested…", never "Leaders visited…" or "Officials said…"); science prizes, domestic health alerts and markets news without a state actor do not qualify. Together they must span at least 4 distinct regions — this is the reader's "I'm caught up on the world" section, so favor geographic spread (Africa, Latin America and Asia are chronically under-covered; include them when the material exists).
3. big_number: one genuinely striking, verifiable figure taken from one of the articles, about something NOT already covered by a story or quick hit in this issue (a number from the big story repeated as the big number wastes the slot) and not used in recent issues. The figure must describe TODAY's event itself — never background from an earlier year ("6% vote share in 2024") or a past disaster's toll. If no such number exists, use null. big_number_backup follows the same rules but must come from a DIFFERENT event than big_number (and than the stories); it runs only if big_number has to be dropped. Neither may come from a story the reader already followed (listed above) — those numbers belong to that storyline.
4. NO sports, entertainment, celebrity or human-interest items, and NO single-country domestic crime, court cases, executions, campus scandals, accidents or space launches ANYWHERE in the issue — not as a story, not as a quick hit, not as the big number — unless the event has direct geopolitical consequences (state action, sanctions, boycotts, diplomatic fallout, cross-border impact). An athlete retiring, a film winning awards, a botched execution in one US state or a university fraternity case is never news for this brief; a world-roundup item must matter beyond its own country's borders. Sports never run, not even with a political angle (a broadcaster dropping a football league, a sponsor dropping a player, a tournament boycott).
5. All scores integers 1-10 — use the whole scale. impact_score 9-10: changes the course of a war, a great-power relationship or the world economy (a few times a month, not daily); 7-8: a major national or regional development; 5-6: notable but contained. article_index values must reference the list above.
6. Return ONLY the raw JSON object — no markdown, no explanations, no code blocks.

FIELD DEFINITIONS:
- content_type: breaking_news=a discrete event of the last 48 hours; analysis=the news IS a report, study, investigation, leaked document or official statistic; trend=a multi-week pattern made newsworthy today
- region: europe=EU/NATO/Russia; middle_east=MENA/GCC/Iran/Turkey; indo_pacific=China/Japan/Koreas/SE Asia/India; americas=US/LatAm; africa=SSA/Horn/Sahel; central_asia=ex-Soviet stans/Afghanistan; global=multi-region simultaneous
- actor_type: state=governments+militaries; non_state=armed groups/corps/NGOs; international_org=UN/NATO/EU/WTO; mixed=combination
- event_type: diplomatic=summits/treaties/negotiations; military=conflict/deployments/weapons; economic=trade/energy/sanctions; informational_cyber=disinformation/hacking; humanitarian=refugees/famine/disaster; political=elections/coups/protests"""

        return template.format(history_block, articles_section, target_stories)
    
    def _running_storylines_block(self) -> str:
        groups = (getattr(self, "storylines", None) or StorylineIndex([])).running_storylines(days=3)
        if not groups:
            return ""
        lines = []
        for g in groups:
            names = ", ".join(label_for(t) for t in sorted(g["terms"], key=len)[:4])
            dates = ", ".join(sorted(g["dates"]))
            lines.append(f"- {names} (big story on {dates}; latest: {g['latest']})")
        return ("\nSTORIES THE READER ALREADY FOLLOWED as big stories in the last issues "
                "(give big-story slots to fresh events first; one of these may lead only if today's "
                "development is the biggest news of the day):\n" + "\n".join(lines) + "\n")

    @staticmethod
    def _analysis_budget() -> int:
        return max(Config.AI_MAX_TOKENS or 16000, getattr(Config, "ANALYSIS_MAX_TOKENS", 32000))

    @staticmethod
    def _served_model(response) -> str:
        """The model the provider actually ran (OpenRouter reports it), if known."""
        for attr in ("served_model", "model"):
            value = getattr(response, attr, None)
            if isinstance(value, str) and value:
                return value
        return ""

    @staticmethod
    def _copy_texts(analyses: List[AIAnalysis]) -> List[str]:
        return [t for a in analyses for t in (a.why_important, a.what_overlooked, a.prediction)]

    def _apply_readability_gate(self, analyses: List[AIAnalysis]) -> Tuple[List[AIAnalysis], int, int, float]:
        """Rewrite the generated copy in plainer language when it tests too dense.

        Returns (analyses, extra_input_tokens, extra_output_tokens, extra_cost).
        One rewrite attempt only. The rewrite is ACCEPTED only when it lowers
        the grade without chopping the copy into fragments — in 2026-09 every
        accepted rewrite turned ~13-word sentences into ~9-word telegrams
        ("Kyiv is short of these interceptors. They are the only reliable
        defense."), which is worse than a slightly dense original.
        """
        from .readability import combined_grade

        texts = self._copy_texts(analyses)
        grade = combined_grade(texts)
        avg_len, frag = sentence_stats(texts)
        self.meta["readability"] = {"grade": grade, "avg_sentence_words": avg_len,
                                    "fragment_share": frag, "rewrite": "not_needed"}
        if grade is None:
            return analyses, 0, 0, 0.0
        if grade <= Config.READABILITY_MAX_GRADE:
            logger.info(f"Readability gate passed: grade {grade:.1f} <= {Config.READABILITY_MAX_GRADE} "
                        f"({avg_len} words/sentence)")
            return analyses, 0, 0, 0.0

        logger.warning(f"Readability gate triggered: grade {grade:.1f} > {Config.READABILITY_MAX_GRADE} "
                       f"({avg_len} words/sentence), requesting rewrite")
        tot_in = tot_out = 0
        tot_cost = 0.0
        best, best_grade, outcomes = analyses, grade, []
        for attempt in (1, 2):
            candidate, info, in_tok, out_tok, cost = self._rewrite_attempt(best, best_grade, attempt)
            tot_in, tot_out, tot_cost = tot_in + in_tok, tot_out + out_tok, tot_cost + cost
            outcomes.append(info["outcome"])
            if candidate is not None:
                best, best_grade = candidate, info["grade"]
                self.meta["readability"].update({
                    "rewrite_grade": info["grade"], "rewrite_avg_sentence_words": info["avg"],
                    "rewrite_fragment_share": info["frag"]})
            # A second pass only when the first one worked but left the copy
            # above the target (10-28..11-02: DeepSeek 1017 drafts graded
            # 11.2-12.3 and one rewrite left them at 10.7-11.6).
            if candidate is None or best_grade <= Config.READABILITY_MAX_GRADE:
                break
        passes = sum(1 for o in outcomes if o == "applied")
        self.meta["readability"]["rewrite"] = (
            "applied (2 passes)" if passes == 2 else "applied" if passes == 1 else outcomes[0])
        self.meta["readability"]["rewrite_attempts"] = outcomes
        return best, tot_in, tot_out, tot_cost

    def _rewrite_attempt(self, analyses: List[AIAnalysis], grade: float, attempt: int):
        """One simplify pass. Returns (candidate or None, info, in_tok,
        out_tok, cost); info has outcome, grade, avg, frag. The candidate is
        returned only when it lowers the grade without turning choppy or
        dropping a figure."""
        from .readability import combined_grade, hardest_parts

        texts = self._copy_texts(analyses)
        avg_len, _ = sentence_stats(texts)
        payload = [
            {
                "index": i,
                "why_important": a.why_important,
                "what_overlooked": a.what_overlooked,
                "prediction": a.prediction,
            }
            for i, a in enumerate(analyses)
        ]
        focus = ""
        if attempt > 1:
            long_sents, hard_words = hardest_parts(texts)
            if long_sents:
                focus += "Split or shorten these sentences first:\n" + "\n".join(f"- {x}" for x in long_sents) + "\n"
            if hard_words:
                focus += "Replace these long words with plain ones where meaning allows: " + ", ".join(hard_words) + "\n"
            focus = ("This is a SECOND pass: the copy still tests at grade {:.1f}.\n".format(grade) + focus + "\n") if focus else ""
        rewrite_prompt = (
            "These newsletter passages test at US reading grade {:.1f}; the target is 8-9 "
            "for smart non-expert readers. Edit them like a senior copy editor.\n{}"
            "How: swap long or technical WORDS for plain ones, unpack jargon, and split "
            "sentences over 22 words. Keep sentences 12-18 words with a natural rhythm. Do NOT "
            "chop the text into short fragments — merge any sentence under 8 words into its "
            "neighbour. Keep every fact, name, number and attribution exactly; add nothing. "
            "Active voice. The prediction must not start with 'Watch'. Word limits: "
            "why_important max 60, what_overlooked max 35, prediction max 25.\n\n{}\n\n"
            "Return ONLY a JSON array of objects with fields: index, why_important, "
            "what_overlooked, prediction. No markdown, no commentary."
        ).format(grade, focus, json.dumps(payload, ensure_ascii=False, indent=1))

        info = {"outcome": "failed", "grade": None, "avg": None, "frag": None}
        try:
            response = self.client.messages.create(
                model=Config.AI_MODEL,
                max_tokens=Config.AI_MAX_TOKENS or 16000,
                messages=[{"role": "user", "content": rewrite_prompt}],
            )
            text = extract_response_text(response)
            in_tok, out_tok, cost = response_tokens_and_cost(response, rewrite_prompt, text)

            import re
            cleaned = re.sub(r'```(?:json)?\s*', '', text.strip()).strip('`').strip()
            match = re.search(r'\[.*\]', cleaned, re.DOTALL)
            if not match:
                logger.warning(f"Readability rewrite {attempt} returned no JSON — keeping the copy")
                return None, info, in_tok, out_tok, cost

            import copy
            candidate = copy.deepcopy(analyses)
            for item in json.loads(match.group()):
                idx = item.get("index")
                if isinstance(idx, int) and 0 <= idx < len(candidate):
                    candidate[idx].why_important = item.get("why_important") or candidate[idx].why_important
                    candidate[idx].what_overlooked = item.get("what_overlooked") or candidate[idx].what_overlooked
                    candidate[idx].prediction = item.get("prediction") or candidate[idx].prediction

            new_texts = self._copy_texts(candidate)
            new_grade = combined_grade(new_texts)
            new_avg, new_frag = sentence_stats(new_texts)
            info.update(grade=new_grade, avg=new_avg, frag=new_frag)
            improved = new_grade is not None and new_grade < grade
            choppy = reads_choppy(new_texts) and not reads_choppy(texts)
            lost_numbers = numbers_in(" ".join(texts)) - numbers_in(" ".join(new_texts))
            if improved and not choppy and not lost_numbers:
                logger.info(f"Readability rewrite {attempt} applied: grade {grade:.1f} -> {new_grade:.1f}, "
                            f"{avg_len} -> {new_avg} words/sentence")
                info["outcome"] = "applied"
                return candidate, info, in_tok, out_tok, cost

            reason = ("no grade improvement" if not improved else
                      "copy turned choppy" if choppy else
                      f"figures dropped: {sorted(lost_numbers)}")
            logger.warning(f"Readability rewrite {attempt} rejected ({reason}): grade {grade:.1f} -> {new_grade}, "
                           f"{avg_len} -> {new_avg} words/sentence")
            info["outcome"] = f"rejected: {reason}"
            return None, info, in_tok, out_tok, cost
        except Exception as e:
            logger.warning(f"Readability rewrite {attempt} failed, keeping the copy: {e}")
            return None, info, 0, 0, 0.0

    # ------------------------------------------------------------------
    # Editorial guardrails (post-generation)
    # ------------------------------------------------------------------

    def _apply_editorial_rules(self, issue: IssueContent, articles: List[Article],
                               pool: Optional[List[Article]] = None, judge: bool = False) -> None:
        """Enforce what the prompt asks but models don't always deliver:
        sentence-case headlines, no quick hit or big number rerun from recent
        issues, a big number that isn't already in the issue, and non-state
        links for quick hits whenever the event has a non-state source.

        `pool`: the whole day's articles (`articles` are the ones the prompt
        showed). `judge`: ask the model which items continue a storyline;
        off in mock runs, where the word rules decide."""
        # Headlines: one house style (sentence case). Case evidence comes from
        # running text only — feed titles are often Title Case themselves.
        corpus = " ".join(
            [f"{s.why_important} {s.what_overlooked} {s.prediction}" for s in issue.stories]
            + [h.text for h in issue.quick_hits]
            + [(getattr(a, 'full_content', None) or a.summary or "")[:600] for a in articles])
        for story in issue.stories:
            fixed = to_sentence_case(story.story_title, corpus)
            if fixed != story.story_title:
                logger.info(f"Headline normalized to sentence case: {story.story_title!r} -> {fixed!r}")
                story.story_title = fixed

        by_url = {a.url: a for a in articles}

        # Quick hits and the big number: the link must be about the text.
        # The model's article_index is sometimes off (10-06 shadow runs linked
        # a 'super El Nino' quick hit to a pre-COP fossil-fuel article twice).
        for item in list(issue.quick_hits) + [b for b in (issue.big_number, getattr(issue, 'big_number_backup', None)) if b]:
            text = getattr(item, 'text', None) or f"{getattr(item, 'value', '')} {getattr(item, 'context', '')}"
            better = self._better_link(text, by_url.get(item.url), articles)
            if better is not None:
                self._note(f"Link fixed ({by_url[item.url].source if item.url in by_url else 'unknown'}"
                           f" -> {better.source}): {text[:70]}")
                item.url = better.url

        # Quick hits: link a non-state outlet when the same event has one
        for hit in issue.quick_hits:
            art = by_url.get(hit.url)
            if art is None or not getattr(art, 'state_affiliated', False):
                continue
            cid = getattr(art, 'cluster_id', None)
            alt = next((a for a in articles
                        if cid and getattr(a, 'cluster_id', None) == cid
                        and not getattr(a, 'state_affiliated', False)), None)
            if alt:
                logger.info(f"Quick hit relinked from state outlet {art.source} to {alt.source}")
                hit.url = alt.url

        # Quick hits: no restatement of a story from 3-7 issues ago, beyond the
        # prompt's 2-issue window (11-01: "Lula won the runoff with nearly
        # 52%" reran the 10-26 lead). Word overlap alone also matches unrelated
        # items ("Pope votes in US election" vs "Israelis vote"), so a shared
        # capitalised word is required too.
        older = [(day.get("date", ""), title) for day in (getattr(self, "week_history", None) or [])[2:]
                 for title in day.get("stories", []) or []]
        if older:
            fresh = []
            for hit in issue.quick_hits:
                caps = set(re.findall(r"\b[A-Z][\w'’-]+", hit.text)[1:])
                stale = next(((d, t) for d, t in older if overlap(hit.text, t) >= self.STALE_RERUN_OVERLAP
                              and caps & set(re.findall(r"\b[A-Z][\w'’-]+", t))), None)
                if stale:
                    self._note(f"Quick hit dropped (restates the {stale[0]} story '{stale[1][:50]}'): {hit.text[:70]}")
                    continue
                fresh.append(hit)
            issue.quick_hits = fresh

        # Quick hits: no reruns of what recent issues already said
        prior_hits = history_texts(self.history, "quick_hits", "big_number", "blindspot")
        kept = []
        for hit in issue.quick_hits:
            repeat = is_repeat(hit.text, prior_hits)
            if repeat:
                self._note(f"Quick hit dropped (rerun of a recent issue): {hit.text[:70]}")
                continue
            kept.append(hit)
        issue.quick_hits = kept

        # Quick hits: domestic crime / entertainment fare is not world news,
        # however new the "new fact" is (see editorial.is_off_brand)
        kept = []
        for hit in issue.quick_hits:
            marker = is_off_brand(hit.text)
            if marker:
                self._note(f"Quick hit dropped (off-brand: {marker}): {hit.text[:70]}")
                continue
            kept.append(hit)
        issue.quick_hits = kept

        if judge:
            self._judge_continuity(issue)
            self._ensure_covered_lead(issue, pool or articles)
        self._apply_storyline_rules(issue)

        # Big number: must add something the issue doesn't already say. The
        # backup candidate runs only when the first one is dropped.
        candidates = [b for b in (issue.big_number, getattr(issue, 'big_number_backup', None)) if b]
        if not candidates:
            self._note("Big number: the analyzer returned none")
        issue.big_number = None
        soft_dropped = []
        for rank, bn in enumerate(candidates):
            reason = self._big_number_reason(bn, issue, by_url)
            if reason:
                self._note(f"Big number{' backup' if rank else ''} dropped ({reason}): "
                           f"{bn.value} — {bn.context[:60]}")
                if reason in self.BIG_NUMBER_SOFT_REASONS:
                    soft_dropped.append((reason, bn))
                continue
            if rank:
                self._note(f"Big number backup used: {bn.value} — {bn.context[:60]}")
            issue.big_number = bn
            break
        issue.big_number_backup = None
        # Fallbacks (13 of 41 issues in 11-03..12-13 ran without one): a quick
        # hit's own figure, moved out of ALSO TODAY so nothing is said twice.
        # _repair_issue() then asks the model once more and, last, runs a
        # candidate dropped only for a running storyline or a story's event.
        if issue.big_number is None:
            promoted = self._big_number_from_quick_hit(issue, by_url)
            if promoted is not None:
                issue.big_number = promoted
        self._bn_soft_dropped = soft_dropped

        # Ranking sanity: order is editorial, but flag a contradiction
        for i in range(1, len(issue.stories)):
            if issue.stories[i].impact_score > issue.stories[0].impact_score:
                logger.warning(f"Story #{i + 1} scores higher impact ({issue.stories[i].impact_score}) "
                               f"than the lead ({issue.stories[0].impact_score}) — lead choice may be off")

        # Headlines that state as fact what the body calls unconfirmed —
        # surfaced in the issue's quality report (meta.quality_flags)
        flags = self.meta.setdefault("quality_flags", [])
        for story in issue.stories:
            if headline_overclaims(story.story_title, story.why_important, story.what_overlooked):
                logger.warning(f"Headline may overstate an unconfirmed claim: {story.story_title}")
                flags.append(f"headline_overclaims: {story.story_title}")

    # Max one big story may continue a storyline that was a big story in the
    # last two issues; max DEVELOPING lines per issue.
    MAX_CONTINUING_STORIES = 1
    MAX_DEVELOPING = 3
    MAX_QUICK_HITS = 8

    LINK_MISMATCH = 0.2   # share of the item's words its linked article has
    LINK_BETTER = 0.4     # a replacement must clearly be about the item

    @staticmethod
    def _link_score(words, article) -> float:
        if not words or article is None:
            return 0.0
        art_words = content_words(f"{article.title} {(article.summary or '')[:400]}", stem=True)
        return len(words & art_words) / len(words)

    STALE_RERUN_OVERLAP = 0.4

    def _small_call(self, prompt: str):
        """One short model call: (text, in_tok, out_tok, cost)."""
        start = time.time()
        response = self.client.messages.create(
            model=Config.AI_MODEL,
            max_tokens=Config.AI_MAX_TOKENS or 16000,
            messages=[{"role": "user", "content": prompt}],
        )
        text = extract_response_text(response)
        in_tok, out_tok, cost = response_tokens_and_cost(response, prompt, text)
        print(f"   • Small call ({' '.join(prompt.split()[:7])} …): {in_tok:,} in / {out_tok:,} out, "
              f"{time.time() - start:.0f}s")
        return text, in_tok, out_tok, cost

    def _repair_issue(self, issue: IssueContent, articles: List[Article],
                      pool: Optional[List[Article]] = None) -> Tuple[int, int, float]:
        """Second chances after the editorial screens, each one short model
        call made only when needed: a big number when none survived, and a
        hedged headline when one states as fact what its body calls
        unconfirmed. Returns (in_tok, out_tok, cost)."""
        total = [0, 0, 0.0]

        def call(prompt):
            text, i, o, c = self._small_call(prompt)
            total[0] += i
            total[1] += o
            total[2] += c
            return text

        if getattr(self, "_lead_changed", False):
            try:
                self._subject_for_new_lead(issue, call)
            except Exception as e:
                logger.warning(f"Subject for the new lead failed, headline is used: {e}")

        pool = pool or articles
        if issue.big_number is None and pool:
            try:
                self._big_number_second_chance(issue, pool, call)
            except Exception as e:
                logger.warning(f"Big number second chance failed: {e}")
        # Then a quick hit's figure even if that leaves four hits (12-21 went
        # out without a number because the floor was five), and last a
        # candidate dropped only for a running storyline.
        if issue.big_number is None:
            issue.big_number = self._big_number_from_quick_hit(
                issue, {a.url: a for a in pool or []}, floor=self.MIN_QUICK_HITS_LAST_RESORT)
        if issue.big_number is None and getattr(self, "_bn_soft_dropped", None):
            reason, bn = self._bn_soft_dropped[0]
            self._note(f"Big number fallback used (only {reason}): {bn.value} — {bn.context[:60]}")
            issue.big_number = bn
        if issue.big_number is None:
            self._note("Big number: none passed the screens — section omitted")

        overclaiming = [i for i, st in enumerate(issue.stories)
                        if headline_overclaims(st.story_title, st.why_important, st.what_overlooked)]
        if overclaiming:
            try:
                self._hedge_headlines(issue, overclaiming, call)
            except Exception as e:
                logger.warning(f"Headline rewrite failed: {e}")
        return total[0], total[1], round(total[2], 6)

    BIG_NUMBER_POOL = 45

    def _big_number_pool(self, issue: IssueContent, articles: List[Article]) -> List[Tuple[int, Article]]:
        """(position, article) of the reports a big number may come from: one
        per event, with a striking figure, from any event of the day the
        issue does not already carry; widely reported events first."""
        used = {u for s in issue.stories for u in (s.sources or [])}
        used |= {i.url for i in list(issue.quick_hits) + list(issue.developing or []) if i.url}
        used_events = {getattr(a, 'cluster_id', None) for a in articles if a.url in used} - {None}
        outlets: Dict[str, set] = {}
        for a in articles:
            if getattr(a, 'cluster_id', None):
                outlets.setdefault(a.cluster_id, set()).add(a.source)
        best: Dict[str, Tuple[tuple, int, Article]] = {}
        for i, a in enumerate(articles):
            event = getattr(a, 'cluster_id', None)
            if a.url in used or event in used_events:
                continue
            if not self._striking_figure(f"{a.title} {(a.summary or '')[:300]}") or is_off_brand(a.title):
                continue
            rank = (-len(outlets.get(event, ())), bool(getattr(a, 'state_affiliated', False)),
                    -(getattr(a, 'relevance_score', 0) or 0))
            key = event or a.url
            if key not in best or rank < best[key][0]:
                best[key] = (rank, i, a)
        ranked = sorted(best.values(), key=lambda t: (t[0], t[1]))
        return [(i, a) for _, i, a in ranked[:self.BIG_NUMBER_POOL]]

    def _big_number_second_chance(self, issue: IssueContent, articles: List[Article], call) -> None:
        """Ask for three big-number candidates from any event of the day the
        issue does not carry; run the first that passes every screen."""
        pool = self._big_number_pool(issue, articles)
        if not pool:
            return
        listing = "\n".join(f"[{i}] {a.source}: {a.title} — {(a.summary or '')[:300]}" for i, a in pool)
        # The whole issue, not just its stories: on 12-21 all three proposals
        # repeated quick hits and DEVELOPING lines the prompt never showed.
        covered = "\n".join(f"- {t}" for t in
                            [s.story_title for s in issue.stories] + [h.text for h in issue.quick_hits]
                            + [d.text for d in issue.developing or []])
        prompt = (
            "You pick THE BIG NUMBER for a world-news brief: one striking, verifiable figure from one "
            "of the articles below that tells the reader something about a world event of the last day. "
            "Rules: the figure must appear in the article text; it must describe today's event, not a "
            "past year's background; no zero; no sports, entertainment, celebrity, domestic crime or "
            "accidents; not about any of these items, which the issue already carries:\n" + covered + "\n\n"
            "Articles:\n" + listing + "\n\n"
            "Return ONLY a JSON array of up to 3 candidates from DIFFERENT events, best first: "
            '[{"value": "1.4 million", "context": "One sentence, max 25 words: what the number is and '
            'why it is striking.", "article_index": 12}]. No markdown, no commentary.')
        text = call(prompt)
        cleaned = re.sub(r"```(?:json)?\s*", "", text or "").strip("`").strip()
        match = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if not match:
            self._note("Big number second chance: no JSON in the reply")
            return
        by_url = {a.url: a for a in articles}
        for raw in json.loads(match.group()):
            if not (isinstance(raw, dict) and raw.get("value") and raw.get("context")):
                continue
            bn = BigNumber(value=self._plain_amount(raw["value"]), context=str(raw["context"]).strip(),
                           url=self._article_url(raw.get("article_index"), articles))
            if not bn.url:
                continue
            art = by_url[bn.url]
            # the figure must be in the source, not invented
            figures = numbers_in(bn.value)
            if not figures or not figures <= numbers_in(
                    f"{art.title} {art.summary or ''} {getattr(art, 'full_content', None) or ''}"):
                self._note(f"Big number second chance dropped (figure not in its article): {bn.value}")
                continue
            reason = self._big_number_reason(bn, issue, by_url)
            if reason:
                self._note(f"Big number second chance dropped ({reason}): {bn.value} — {bn.context[:60]}")
                continue
            self._note(f"Big number second chance used: {bn.value} — {bn.context[:60]}")
            issue.big_number = bn
            return

    def _hedge_headlines(self, issue: IssueContent, indexes: List[int], call) -> None:
        """Rewrite headlines that state an unconfirmed claim as fact so they
        attribute it; keep the original (and its quality flag) when the
        rewrite still overclaims or is too long."""
        items = [{"index": i, "headline": issue.stories[i].story_title,
                  "body": f"{issue.stories[i].why_important} {issue.stories[i].what_overlooked}"[:1200]}
                 for i in indexes]
        prompt = (
            "Each headline below states as fact something its own body says is unconfirmed. Rewrite "
            "each headline so it is accurate: attribute the claim (\"X says …\", \"reports: …\") or "
            "state only what is confirmed. Keep it concrete, sentence case, max 60 characters, no "
            "question marks, no clickbait.\n\n" + json.dumps(items, ensure_ascii=False, indent=1) +
            "\n\nReturn ONLY a JSON array: [{\"index\": 0, \"headline\": \"...\"}]. No commentary.")
        text = call(prompt)
        cleaned = re.sub(r"```(?:json)?\s*", "", text or "").strip("`").strip()
        match = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if not match:
            self._note("Headline rewrite: no JSON in the reply")
            return
        flags = self.meta.setdefault("quality_flags", [])
        for raw in json.loads(match.group()):
            idx = raw.get("index") if isinstance(raw, dict) else None
            if idx not in indexes:
                continue
            story = issue.stories[idx]
            new = str(raw.get("headline") or "").strip().strip('"').rstrip(".")
            if not new or len(new) > 70 or "?" in new or \
                    headline_overclaims(new, story.why_important, story.what_overlooked):
                self._note(f"Headline rewrite rejected: {new[:70]!r}")
                continue
            old = story.story_title
            story.story_title = new
            flag = f"headline_overclaims: {old}"
            if flag in flags:
                flags.remove(flag)
            self._note(f"Headline hedged (body calls the claim unconfirmed): {old!r} -> {new!r}")
            # the inbox subject usually restates the lead's claim
            if idx == 0 and issue.email_subject and len(new) <= 60 and \
                    headline_overclaims(issue.email_subject, story.why_important, story.what_overlooked):
                self._note(f"Email subject replaced by the hedged headline: {issue.email_subject!r}")
                issue.email_subject = new

    _TALLY = re.compile(r"(?<![\w.,])\d{1,3}\s?[-–]\s?\d{1,3}(?![\w.,%-])")

    # Reasons a dropped big number may still run when nothing else can
    BIG_NUMBER_SOFT_REASONS = ("part of a running storyline", "same event as a story")
    MIN_QUICK_HITS_AFTER_PROMOTION = 5
    MIN_QUICK_HITS_LAST_RESORT = 4

    _FIGURE = re.compile(
        r"(?<![\w.,/-])([$€£¥]\s?)?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
        r"(\s?(?:%|percent\b|per cent\b)|\s?(?:bn|tn)\b|\s(?:million|billion|trillion)\b)?"
        r"(?:\s(euros?|dollars?|pounds?|yen|yuan|won|rubles?|roubles?|rupees?|pesos?|reais|reals?|"
        r"shillings?|naira|rand|francs?|riyals?|dirhams?|lira|hryvnias?|kronor|kroner|zloty|forints?)\b)?"
        r"(?![\w-]*\d)")
    _CURRENCY_SIGNS = {"euro": "€", "euros": "€", "dollar": "$", "dollars": "$",
                       "pound": "£", "pounds": "£", "yen": "¥"}

    _SHORT_UNITS = {"bn": "billion", "b": "billion", "tn": "trillion", "trn": "trillion",
                    "mn": "million", "m": "million"}

    @classmethod
    def _plain_amount(cls, value) -> str:
        """'$2bn' -> '$2 billion', as the rest of the issue writes amounts.
        A bare b or m counts only after a currency sign ('5m' may be metres)."""
        def full(m):
            return f"{m.group(1)} {cls._SHORT_UNITS[m.group(2).lower()]}"
        text = re.sub(r"(\d)\s?(bn|tn|trn|mn)\b", full, str(value).strip(), flags=re.I)
        return re.sub(r"([$€£¥]\s?[\d.,]*\d)\s?([bm])\b", full, text, flags=re.I)

    @classmethod
    def _striking_figure(cls, text: str) -> Optional[Tuple[float, str]]:
        """(strength, display value) of the most striking figure in `text`:
        an amount, share or count of 10+, never a year, a one-digit count or
        zero. None when the text has no such figure."""
        best, signs = None, cls._CURRENCY_SIGNS
        for m in cls._FIGURE.finditer(text or ""):
            cur, num, unit = m.group(1) or "", m.group(2), (m.group(3) or "").strip()
            try:
                n = float(num.replace(",", ""))
            except ValueError:
                continue
            if n == 0:
                continue
            if not cur and not unit and "," not in num and re.fullmatch(r"(19|20)\d\d", num):
                continue  # a year
            if unit in ("percent", "per cent"):
                unit = "%"
            unit = {"bn": "billion", "tn": "trillion"}.get(unit, unit)
            # "805 million euros" keeps its currency (12-2026 showed "805 million")
            money = (m.group(4) or "") if unit != "%" and not cur else ""
            cur = cur or signs.get(money, "")
            money = "" if cur else money
            if cur or money or unit in ("million", "billion", "trillion"):
                strength = 3.0
            elif unit == "%":
                strength = 2.5
            elif n >= 1000:
                strength = 2.0
            elif n >= 10:
                strength = 1.0
            else:
                continue
            value = f"{cur}{num}{'%' if unit == '%' else (' ' + unit if unit else '')}{' ' + money if money else ''}"
            if best is None or strength > best[0]:
                best = (strength, value)
        return best

    def _big_number_from_quick_hit(self, issue, by_url, floor: Optional[int] = None):
        """Move the quick hit with the most striking figure into the big
        number slot (the hit leaves ALSO TODAY), or None. At least `floor`
        quick hits stay."""
        if len(issue.quick_hits) <= (floor or self.MIN_QUICK_HITS_AFTER_PROMOTION):
            return None
        ranked = []
        for i, hit in enumerate(issue.quick_hits):
            fig = self._striking_figure(hit.text)
            if fig:
                ranked.append((-fig[0], i, fig[1], hit))
        for _, i, value, hit in sorted(ranked, key=lambda r: (r[0], r[1])):
            bn = BigNumber(value=value, context=hit.text, url=hit.url)
            rest = issue.quick_hits[:i] + issue.quick_hits[i + 1:]
            kept, issue.quick_hits = issue.quick_hits, rest
            reason = self._big_number_reason(bn, issue, by_url)
            if reason is None:
                self._note(f"Big number taken from a quick hit (moved out of ALSO TODAY): {value} — {hit.text[:60]}")
                return bn
            issue.quick_hits = kept
        return None

    def _big_number_reason(self, bn, issue, by_url) -> Optional[str]:
        """Why this big number cannot run, or None."""
        issue_texts = ([f"{s.story_title} {s.why_important} {s.what_overlooked}" for s in issue.stories]
                       + [h.text for h in issue.quick_hits]
                       + [d.text for d in getattr(issue, 'developing', []) or []])
        bn_text = f"{bn.value} {bn.context}"
        # A one-digit count ("3 drones") turns up in any text; only figures
        # with two or more digits identify a repeat (10-31 shadow run dropped
        # "3 drones" because a quick hit mentioned 3 of something else)
        bn_figures = {n for n in numbers_in(bn.value) if len(n.replace(".", "")) >= 2}
        story_urls = {u for s in issue.stories for u in (s.sources or [])}
        story_clusters = {getattr(by_url[u], 'cluster_id', None) for u in story_urls if u in by_url} - {None}
        bn_article = by_url.get(bn.url)
        # A vote tally or score ("a 50-47 vote") is not a figure the big
        # number can repeat (12-21: the Chinakuri mine's 50 dead were dropped
        # over a Senate quick hit's "50-47 vote")
        # ... and a figure is a repeat only when the text is about the same
        # thing: "50" dead in a mine is not the "50" ships of another item.
        if bn_figures and any(self._same_figure_topic(bn_figures & numbers_in(self._TALLY.sub(" ", t)), bn_text, t)
                              for t in issue_texts):
            return "figure already in the issue"
        if bn.url and (bn.url in story_urls or
                       (bn_article and getattr(bn_article, 'cluster_id', None) in story_clusters)):
            return "same event as a story"
        if any(overlap(bn_text, t) >= 0.6 for t in issue_texts):
            return "restates a story or quick hit"
        if is_repeat(bn_text, history_texts(self.history, "big_number", "quick_hits")):
            return "rerun of a recent issue"
        if is_off_brand(bn_text):
            return f"off-brand: {is_off_brand(bn_text)}"
        if earlier_year(bn.context):
            return f"background figure from {earlier_year(bn.context)}, not today's event"
        if not re.search(r"\d", bn.value or ""):
            return "not a figure"
        # 11-26 ran "0" as the big number: zero is an absence, not a figure
        if not re.search(r"[1-9]", bn.value or ""):
            return "zero is not a striking figure"
        if self._continues(bn_text, days=3):
            return "part of a running storyline"
        return None

    # Words that measure or report; sharing them does not make two texts
    # about the same thing
    _FIGURE_FURNITURE = content_words(
        "million billion trillion people percent said says report reported government country countries world "
        "global national first largest highest lowest years months weeks days since nearly almost least total "
        "number figure amount killed dead died deaths wounded injured minister ministry president officials "
        "official police army military state states united", stem=True)

    @classmethod
    def _same_figure_topic(cls, figures, a: str, b: str) -> bool:
        """Two texts sharing `figures` are about the same thing: they also
        share two identifying words (one when the figure itself is as
        specific as 17,100)."""
        if not figures:
            return False
        shared = {w for w in content_words(a, stem=True) & content_words(b, stem=True)
                  if not w[0].isdigit()} - cls._FIGURE_FURNITURE
        specific = any(len(n.replace(".", "")) >= 4 for n in figures)
        return len(shared) >= (1 if specific else 2)

    def _better_link(self, text, current, articles):
        """An article that matches `text` clearly better than its current
        link does, or None when the link is fine or nothing fits better."""
        words = content_words(text, stem=True)
        if len(words) < 4:
            return None
        current_score = self._link_score(words, current)
        if current is not None and current_score >= self.LINK_MISMATCH:
            return None
        best, best_score = None, 0.0
        for a in articles:
            score = self._link_score(words, a)
            # prefer non-state outlets on ties
            if score > best_score or (score == best_score and best is not None
                                      and getattr(best, 'state_affiliated', False)
                                      and not getattr(a, 'state_affiliated', False)):
                best, best_score = a, score
        if best is not None and best is not current and best_score >= self.LINK_BETTER \
                and best_score >= current_score + 0.2:
            return best
        return None

    def _note(self, action: str) -> None:
        """Record an editorial decision in the issue's meta (the JSON logger
        does not carry module loggers, so shadow runs could not show them)."""
        logger.info(action)
        self.meta.setdefault("editorial_actions", []).append(action[:200])

    CONTINUITY_KINDS = frozenset({"story", "quick_hit", "developing", "blindspot"})

    def _continues(self, text: str, terms=(), days: int = 3, kinds=None) -> Optional[Link]:
        """The recent item `text` continues: the model's verdict when
        _judge_continuity ran, else shared names."""
        judge = getattr(self, "_judge", None)
        if judge is not None:
            return judge.link(text, terms, days=days, kinds=kinds)
        m = (getattr(self, "storylines", None) or StorylineIndex([])).match(text, terms, days=days, kinds=kinds)
        return Link(m[0], label_for(m[1]), how="name") if m else None

    def _tracked_call(self, prompt: str) -> str:
        """A small model call whose usage lands in the issue's totals."""
        text, in_tok, out_tok, cost = self._small_call(prompt)
        extra = getattr(self, "_extra", None) or [0, 0, 0.0]
        self._extra = [extra[0] + in_tok, extra[1] + out_tok, extra[2] + cost]
        return text

    def _judge_continuity(self, issue: IssueContent) -> None:
        """Which of today's items continue something from the last issues,
        by meaning (see continuity.py)."""
        judge = ContinuityJudge(getattr(self, "storylines", None))
        items = [{"text": s.story_title, "terms": s.signal_terms, "days": 2, "kinds": {"story"}}
                 for s in issue.stories]
        items += [{"text": h.text, "days": 3, "kinds": self.CONTINUITY_KINDS} for h in issue.quick_hits]
        items += [{"text": f"{b.value} {b.context}", "days": 3}
                  for b in (issue.big_number, getattr(issue, 'big_number_backup', None)) if b]
        try:
            asked = judge.judge(items, self._tracked_call)
            self.meta["continuity"] = {"items": len(items), "asked": asked,
                                       "continuing": sum(1 for v in judge.verdicts.values() if v)}
        except Exception as e:
            logger.warning(f"Continuity check by model failed, similarity rules decide: {e}")
            self.meta["continuity"] = {"items": len(items), "error": str(e)[:120]}
        self._judge = judge

    LEAD_MIN_OUTLETS = 5
    LEAD_MIN_GROUPS = 3

    def _ensure_covered_lead(self, issue: IssueContent, pool: List[Article]) -> None:
        """The lead carries the perspective grid, so it needs an event many
        sides report: 5 outlets from 3 perspective groups. A thin lead gives
        way to the next story that has it (fresh, impact 7+ and at most one
        point lower). An extraordinary event leads whatever its coverage:
        impact 10, or 9+ on impact, urgency and novelty alike."""
        if len(issue.stories) < 1:
            return
        from .perspective_analyzer import PerspectiveAnalyzer
        analyzer = PerspectiveAnalyzer.__new__(PerspectiveAnalyzer)
        analyzer.mock_mode, analyzer.meta = self.mock_mode, {}

        def coverage(story):
            counts, outlets = analyzer.coverage_counts(story, pool)
            return outlets, len(counts)

        def enough(cov):
            return cov[0] >= self.LEAD_MIN_OUTLETS and cov[1] >= self.LEAD_MIN_GROUPS

        try:
            lead = issue.stories[0]
            cov = coverage(lead)
            if enough(cov):
                return
            thin = f"{cov[0]} outlets, {cov[1]} groups"
            if lead.impact_score >= 10 or min(lead.impact_score, lead.urgency_score, lead.novelty_score) >= 9:
                self._note(f"Lead kept with thin coverage ({thin}; extraordinary event): {lead.story_title}")
                return
            for i, story in enumerate(issue.stories[1:], start=1):
                if story.impact_score < max(7, lead.impact_score - 1) or not enough(coverage(story)):
                    continue
                if self._continues(story.story_title, story.signal_terms, days=2, kinds={"story"}):
                    continue
                issue.stories.insert(0, issue.stories.pop(i))
                self._lead_changed = True
                self._note(f"Lead changed ({thin}): {lead.story_title!r} -> {story.story_title!r}")
                return
            self._note(f"Lead has thin coverage ({thin}), no better story to lead: {lead.story_title}")
            self.meta.setdefault("quality_flags", []).append(f"thin_lead: {thin}")
        except Exception as e:
            logger.warning(f"Lead coverage check failed: {e}")

    def _subject_for_new_lead(self, issue: IssueContent, call) -> None:
        """The subject and preheader were written for the old lead; without a
        usable reply both stay empty and the headline is the subject."""
        issue.email_subject = issue.preheader = ""
        lead = issue.stories[0]
        text = call(
            "Write the inbox subject and preheader for a daily world-news brief whose lead story is:\n"
            f"{lead.story_title}\n{lead.why_important}\n\n"
            "subject: max 45 characters, concrete, the sharpest fact in fewer words than the headline, no "
            "emoji. preheader: max 85 characters, one sentence that continues the subject with new "
            'information. Return ONLY {"subject": "...", "preheader": "..."}.')
        match = re.search(r"\{.*\}", text or "", re.DOTALL)
        data = json.loads(match.group()) if match else {}
        if data.get("subject"):
            issue.email_subject = str(data["subject"]).strip().strip('"')[:60]
            issue.preheader = str(data.get("preheader") or "").strip().strip('"')[:110]

    def _final_fact_check(self, issue: IssueContent, articles: List[Article]) -> None:
        """Compare the finished copy with its sources (see fact_check.py). A
        failed check ships the copy as it is and says so in the meta."""
        try:
            summary = fact_check.check_issue(issue, articles, self._tracked_call, self._note,
                                             datetime.now().strftime('%A, %d %B %Y'))
            self.meta["fact_check"] = summary
            flags = self.meta.setdefault("quality_flags", [])
            flags.extend(f"fact_check: {u}" for u in summary["unresolved"])
        except Exception as e:
            logger.warning(f"Final fact check failed: {e}")
            self.meta["fact_check"] = {"error": str(e)[:120]}
            return
        if issue.big_number is None:
            issue.big_number = self._big_number_from_quick_hit(
                issue, {a.url: a for a in articles}, floor=self.MIN_QUICK_HITS_LAST_RESORT)
        for story in issue.stories:
            if fact_check.VAGUE_OUTLOOK.search(story.prediction or ""):
                flags.append(f"vague_outlook: {story.story_title}")

    def _apply_storyline_rules(self, issue: IssueContent) -> None:
        """Running stories get one DEVELOPING line, not a story or quick-hit
        slot. 2026-09-30..10-06 ran flydubai and the French school protests
        four days in a row and Tigray as a big story in 4 of 6 issues — each
        time "with a new fact", so the repeat filters let it through."""
        developing: List[DevelopingItem] = []
        seen_labels = set()

        def add(item: DevelopingItem, front: bool = False, link: Optional[Link] = None) -> bool:
            keys = {item.storyline.lower()} | ({link.entry.text} if link else set())
            if keys & seen_labels or len(developing) >= self.MAX_DEVELOPING:
                return False
            seen_labels.update(keys)
            developing.insert(0, item) if front else developing.append(item)
            return True

        # 1) Big stories continuing a storyline that was a big story lately
        continuing = []
        for i, story in enumerate(issue.stories):
            m = self._continues(story.story_title, story.signal_terms, days=2, kinds={"story"})
            if m:
                continuing.append((i, m))
        demotable = max(0, len(issue.stories) - 2)  # an issue keeps >= 2 stories
        # Only the LEAD may continue a running storyline (the prompt allows it
        # only when it is the day's most consequential news); a continuing
        # story further down the ranking is a running story, not news.
        extra = [c for c in continuing if c[0] != 0]
        if continuing and continuing[0][0] == 0:
            extra = continuing[self.MAX_CONTINUING_STORIES:]
        for i, link in sorted(extra, key=lambda c: -c[0])[:demotable]:
            story = issue.stories.pop(i)
            self._note(f"Story demoted to DEVELOPING (running storyline '{link.label}'): {story.story_title}")
            add(DevelopingItem(storyline=link.label, text=story.story_title.rstrip(".") + ".",
                               region=story.region, url=(story.sources or [""])[0]), front=True, link=link)

        # 2) The model's own DEVELOPING items: one per storyline, new facts only
        prior = history_texts(self._storyline_history(), "developing", "quick_hits")
        for item in issue.developing:
            if is_repeat(item.text, prior):
                self._note(f"Developing item dropped (no new fact): {item.text[:70]}")
                continue
            add(item)

        # 3) Quick hits that belong to today's stories or a running storyline
        today = StorylineIndex([{"date": "today", "stories": [s.story_title for s in issue.stories],
                                 "story_terms": [s.signal_terms for s in issue.stories]}])
        by_meaning = ContinuityJudge(today) if getattr(self, "_judge", None) else None
        kept = []
        for hit in issue.quick_hits:
            m = self._continues(hit.text, days=3, kinds=self.CONTINUITY_KINDS)
            if m and not m.new_fact:
                self._note(f"Quick hit dropped (no new fact since {m.entry.date}, '{m.label}'): {hit.text[:70]}")
                continue
            if m:
                moved = add(DevelopingItem(storyline=m.label, text=hit.text,
                                           region=hit.region, url=hit.url), link=m)
                self._note(f"Quick hit {'moved to DEVELOPING' if moved else 'dropped'} "
                           f"(running storyline '{m.label}'): {hit.text[:70]}")
                continue
            if (by_meaning.link(hit.text, days=1) if by_meaning else
                    today.match(hit.text, days=1, kinds={"story"})):
                self._note(f"Quick hit dropped (same storyline as a story today): {hit.text[:70]}")
                continue
            kept.append(hit)
        # 4) The reserve story: published only if a demotion made room;
        # otherwise it leads ALSO TODAY as a one-sentence item.
        target = getattr(self, "target_stories", len(issue.stories)) or len(issue.stories)
        while len(issue.stories) > max(1, target):
            reserve = issue.stories.pop()
            first = re.split(r"(?<=[.!?])\s+", (reserve.why_important or "").strip())[0]
            text = first if len(first.split()) >= 6 else reserve.story_title.rstrip(".") + "."
            kept.insert(0, QuickHit(text=text, region=reserve.region,
                                    url=(reserve.sources or [""])[0]))
            self._note(f"Reserve story moved to ALSO TODAY: {reserve.story_title}")
        issue.quick_hits = kept[:self.MAX_QUICK_HITS]
        issue.developing = developing

    def _storyline_history(self) -> List[dict]:
        """Raw history behind the storyline index (for text-level repeat checks)."""
        return getattr(getattr(self, "storylines", None), "history", []) or self.history

    def _story_from_data(self, data: Dict[str, Any], articles: List[Article]) -> AIAnalysis:
        """Build one AIAnalysis from a parsed story dict."""
        from ..newsletter.source_display import registrable_domain

        # Get source URLs from article indices, never citing the same
        # outlet twice under one story (repeated domains read as bias).
        source_urls = []
        seen_domains = set()
        for idx in data.get('article_indices', []):
            if isinstance(idx, int) and 0 <= idx < len(articles):
                url = articles[idx].url
                domain = registrable_domain(url)
                if domain in seen_domains:
                    continue
                seen_domains.add(domain)
                source_urls.append(url)

        content_type_str = data.get('content_type', 'analysis')
        content_type = ContentType.BREAKING_NEWS if 'breaking' in content_type_str else \
                      ContentType.TREND if 'trend' in content_type_str else \
                      ContentType.ANALYSIS

        analysis = AIAnalysis(
            story_title=data.get('story_title', 'Untitled Story'),
            why_important=data.get('why_important', 'Important geopolitical development'),
            what_overlooked=data.get('what_overlooked', 'Broader strategic implications'),
            prediction=data.get('prediction', 'Situation likely to evolve'),
            impact_score=int(data.get('impact_score', 7)),
            urgency_score=int(data.get('urgency_score', 5)),
            scope_score=int(data.get('scope_score', 6)),
            novelty_score=int(data.get('novelty_score', 5)),
            credibility_score=int(data.get('credibility_score', 7)),
            impact_dimension_score=int(data.get('impact_dimension_score', data.get('impact_score', 7))),
            content_type=content_type,
            sources=source_urls or ['No source'],
            confidence=float(data.get('confidence', 0.7)),
            region=data.get('region', 'global'),
            actor_type=data.get('actor_type', 'state'),
            event_type=data.get('event_type', 'political'),
        )
        raw_terms = data.get('signal_terms') or []
        if isinstance(raw_terms, list):
            analysis.signal_terms = [str(t).strip() for t in raw_terms
                                     if isinstance(t, str) and len(t.strip()) >= 3][:4]
        reasoning = data.get('selection_reasoning', 'Selected based on impact')
        logger.info(f"Selected story: {analysis.story_title} - {reasoning}")
        return analysis

    def _article_url(self, idx, articles: List[Article]) -> str:
        if isinstance(idx, int) and 0 <= idx < len(articles):
            return articles[idx].url
        return ""

    @staticmethod
    def _content_words(text: str) -> set:
        import re
        return {w for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) > 3}

    def _filter_hits_against_stories(self, quick_hits: List[QuickHit],
                                     stories: List[AIAnalysis],
                                     articles: List[Article]) -> List[QuickHit]:
        """Belt-and-suspenders dedup: the prompt forbids restating a selected
        story as a quick hit, but models drift — so also drop any hit that
        (a) links a URL cited by a story, (b) links into a story's event
        cluster, or (c) shares most of its content words with a story title."""
        if not stories or not quick_hits:
            return quick_hits
        story_urls = set()
        for s in stories:
            story_urls.update(s.sources or [])
        url_cluster = {a.url: getattr(a, 'cluster_id', None) for a in articles}
        story_clusters = {url_cluster.get(u) for u in story_urls} - {None}
        title_words = [self._content_words(s.story_title) for s in stories]

        kept = []
        for hit in quick_hits:
            if hit.url and (hit.url in story_urls or url_cluster.get(hit.url) in story_clusters):
                logger.info(f"Quick hit dropped (same event as a story): {hit.text[:70]}")
                continue
            hit_words = self._content_words(hit.text)
            overlap = False
            for tw in title_words:
                base = min(len(tw), len(hit_words))
                if base >= 3 and len(tw & hit_words) / base >= 0.6:
                    overlap = True
                    break
            if overlap:
                logger.info(f"Quick hit dropped (restates a story title): {hit.text[:70]}")
                continue
            kept.append(hit)
        return kept

    @staticmethod
    def _loads_issue(text: str) -> dict:
        """json.loads that repairs the two defects seen in real replies: a
        comma missing at a line end ("...}\\n  {") and an unescaped quote inside
        a text ("Trump says "no plan" on Iran"). Each cost a second full
        analysis call (12-23 shadow runs). Any other defect still raises, and
        the corrective retry takes over."""
        for _ in range(40):
            try:
                return json.loads(text)
            except json.JSONDecodeError as e:
                before = text[:e.pos].rstrip()
                gap = text[len(before):e.pos]
                if not e.msg.startswith("Expecting ',' delimiter"):
                    raise
                if "\n" in gap and before[-1:] in '"}]0123456789' and text[e.pos:e.pos + 1] in '"{':
                    text = before + "," + text[len(before):]
                elif "\n" not in gap and before[-1:] == '"':
                    # the text went on after this quote, so it did not end there
                    text = before[:-1] + '\\"' + text[len(before):]
                else:
                    raise
        return json.loads(text)

    def _parse_issue_response(self, response_text: str, articles: List[Article]) -> IssueContent:
        """Parse the issue-format response (object with big_stories/quick_hits/
        big_number). Falls back to the legacy array-of-stories format."""
        try:
            logger.info(f"API Response (first 1000 chars): {response_text[:1000]}...")

            import re
            cleaned = response_text.strip()
            cleaned = re.sub(r'```(?:json)?\s*', '', cleaned).strip('`').strip()

            # Legacy fallback: a bare JSON array of stories
            obj_match = re.search(r'\{.*\}', cleaned, re.DOTALL)
            arr_match = re.search(r'\[.*\]', cleaned, re.DOTALL)
            if not obj_match or (arr_match and arr_match.start() < obj_match.start()):
                stories = self._parse_single_response(response_text, articles)
                return IssueContent(stories=stories)

            try:
                data = self._loads_issue(obj_match.group())
            except json.JSONDecodeError as je:
                logger.error(f"JSON decode error: {je} near {je.doc[max(0, je.pos - 60):je.pos + 40]!r}")
                return IssueContent()

            stories = [self._story_from_data(s, articles)
                       for s in data.get('big_stories', []) if isinstance(s, dict)]

            quick_hits = []
            seen_texts = set()
            for hit in data.get('quick_hits', []):
                if not isinstance(hit, dict):
                    continue
                text = (hit.get('text') or '').strip()
                if not text or text.lower() in seen_texts:
                    continue
                seen_texts.add(text.lower())
                quick_hits.append(QuickHit(
                    text=text,
                    region=hit.get('region', 'global'),
                    url=self._article_url(hit.get('article_index'), articles),
                ))
            quick_hits = self._filter_hits_against_stories(quick_hits, stories, articles)

            developing = []
            for item in data.get('developing', []) or []:
                if not isinstance(item, dict):
                    continue
                text = (item.get('text') or '').strip()
                label = (item.get('storyline') or '').strip()
                if text and label:
                    developing.append(DevelopingItem(
                        storyline=label[:40], text=text, region=item.get('region', 'global'),
                        url=self._article_url(item.get('article_index'), articles)))

            def _bn(raw):
                if isinstance(raw, dict) and raw.get('value') and raw.get('context'):
                    return BigNumber(value=self._plain_amount(raw['value']), context=str(raw['context']).strip(),
                                     url=self._article_url(raw.get('article_index'), articles))
                return None
            big_number = _bn(data.get('big_number'))
            big_number_backup = _bn(data.get('big_number_backup'))

            email_subject = str(data.get('email_subject') or "").strip().strip('"')[:60]
            preheader = str(data.get('preheader') or "").strip().strip('"')[:110]

            return IssueContent(stories=stories, quick_hits=quick_hits, big_number=big_number,
                                big_number_backup=big_number_backup, developing=developing,
                                email_subject=email_subject, preheader=preheader)

        except Exception as e:
            logger.error(f"Failed to parse issue response: {e}", exc_info=True)
            logger.error(f"Response text was: {response_text[:1000] if response_text else 'None'}")
            return IssueContent()

    def _parse_single_response(self, response_text: str, articles: List[Article]) -> List[AIAnalysis]:
        """Parse the legacy array-format response into AIAnalysis objects."""
        try:
            import re
            cleaned = response_text.strip()
            cleaned = re.sub(r'```(?:json)?\s*', '', cleaned).strip('`').strip()
            json_match = re.search(r'\[.*\]', cleaned, re.DOTALL)
            if not json_match:
                logger.error(f"No JSON array found in response. Full response: {cleaned[:500]}")
                return []

            try:
                analyses_data = json.loads(json_match.group())
            except json.JSONDecodeError as je:
                logger.error(f"JSON decode error: {je}")
                return []

            if not isinstance(analyses_data, list):
                logger.error(f"Expected list, got {type(analyses_data)}")
                return []

            return [self._story_from_data(d, articles) for d in analyses_data if isinstance(d, dict)]

        except Exception as e:
            logger.error(f"Failed to parse response: {e}", exc_info=True)
            return []
    
    def _create_mock_issue(self, articles: List[Article], target_stories: int = 1) -> IssueContent:
        """Mock issue in the new format for DRY_RUN and tests.

        Mirrors real selection: one story per DISTINCT event cluster, and
        quick hits run through the same dedup filter as production."""
        n = max(1, min(3, target_stories))
        story_articles, seen_clusters, leftovers = [], set(), []
        for a in articles:
            cid = getattr(a, 'cluster_id', None)
            if len(story_articles) < n and (cid is None or cid not in seen_clusters):
                story_articles.append(a)
                if cid:
                    seen_clusters.add(cid)
            else:
                leftovers.append(a)
        stories = self._create_mock_analyses(story_articles)
        regions = ["europe", "middle_east", "indo_pacific", "americas", "africa", "central_asia", "global"]
        quick_hits = [
            QuickHit(
                text=(a.title if len(a.title.split()) <= 25 else " ".join(a.title.split()[:25]) + "..."),
                region=regions[i % len(regions)],
                url=a.url,
            )
            for i, a in enumerate(leftovers[:10])
        ]
        quick_hits = self._filter_hits_against_stories(quick_hits, stories, articles)[:8]
        big_number = None
        if len(leftovers) > 10:
            big_number = BigNumber(
                value="61",
                context="Sources now feeding this brief across 14 global perspectives (mock).",
                url=leftovers[10].url,
            )
        title_words = (stories[0].story_title.split() if stories else ["World", "brief"])
        return IssueContent(stories=stories, quick_hits=quick_hits, big_number=big_number,
                            email_subject=" ".join(title_words[:6])[:45],
                            preheader="Plus a world roundup and one number worth knowing (mock).")

    def _create_mock_analyses(self, articles: List[Article]) -> List[AIAnalysis]:
        """Create BETTER mock analyses as fallback."""
        logger.warning("Using improved mock analyses as fallback")
        analyses = []
        
        # Different templates for variety
        templates = [
            {
                'why': "This development signals a major shift in regional power dynamics that could reshape international relations",
                'what': "The second-order effects on neighboring states and global supply chains",
                'pred': "Expect escalating tensions and diplomatic realignment in coming weeks"
            },
            {
                'why': "This economic development has immediate implications for global markets and strategic resource allocation",
                'what': "The underlying structural changes that mainstream media tends to overlook",
                'pred': "Watch for policy responses from major powers within days"
            },
            {
                'why': "This diplomatic move represents a calculated strategic gambit with far-reaching consequences",
                'what': "The historical context and long-term strategic calculations behind this decision",
                'pred': "Anticipate countermoves from rival powers and regional realignment"
            },
            {
                'why': "This security development threatens to upset the established balance of power in the region",
                'what': "The military capabilities gap and deterrence implications",
                'pred': "Increased military posturing and alliance strengthening likely"
            }
        ]
        
        for i, article in enumerate(articles[:4]):
            template = templates[i % len(templates)]
            content_type = ContentType.BREAKING_NEWS if i == 0 else ContentType.ANALYSIS
            
            # Generate more varied scores based on source and position
            base_score = 8 - i  # Higher scores for earlier articles
            
            analysis = AIAnalysis(
                story_title=article.title[:60] if len(article.title) > 60 else article.title,
                why_important=template['why'],
                what_overlooked=template['what'],
                prediction=template['pred'],
                impact_score=max(5, base_score),
                urgency_score=max(4, base_score - 1),
                scope_score=max(5, base_score - 1),
                novelty_score=max(4, base_score - 2),
                credibility_score=7 if article.source_category.value in ['think_tank', 'analysis'] else 6,
                impact_dimension_score=max(5, base_score),
                content_type=content_type,
                sources=[article.url],
                confidence=0.75
            )
            analyses.append(analysis)
        
        return analyses