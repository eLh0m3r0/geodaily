# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Development Commands

### Environment Setup
```bash
# Create virtual environment (Python 3.11+ required)
python -m venv geodaily-env
source geodaily-env/bin/activate  # On Windows: geodaily-env\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### Testing Commands
```bash
# Run full test suite
python -m pytest tests/ -v

# Test individual components
python test_simple_collection.py      # Test data collection
python test_deduplication.py          # Test processing and dedup rate
python test_newsletter.py             # Test newsletter generation
python test_complete_pipeline.py      # Test end-to-end pipeline

# Test specific modules
python tests/test_environment.py      # Test environment setup
python tests/test_collectors.py       # Test collection system
python tests/test_rss_collector.py    # Test RSS feed collection
python tests/test_web_scraper.py      # Test web scraping
python tests/test_processors.py       # Test processing pipeline
python tests/test_ai_analyzer.py      # Test AI analysis
python tests/test_resilience.py       # Test resilience framework
python tests/test_metrics.py          # Test metrics collection
python tests/test_notifications.py    # Test notification system
python -m pytest tests/test_packages_2026_12.py  # Test the 2026-12-23 editorial rules (breadth, lead, continuity, fact check)

# Test archiver and dashboard system
python test_archiver_suite.py         # Test complete archiver functionality
python tests/test_archiver.py         # Test AI data archiver core features
python tests/test_archive_utilities.py # Test cleanup and dashboard utilities

# Weekly digest (Sundays via weekly_digest.yml; DRY_RUN builds without sending)
python -m src.weekly_digest

# Test X.com thread generation
python test_x_threads.py              # Test thread generation (mock + real if API key available)

# Test enhanced content extraction
python test_enhanced_content.py      # Test full article content fetching

# Run with coverage
python -m pytest tests/ --cov=src --cov-report=html
```

### Main Pipeline Commands
```bash
# Run complete pipeline (uses DRY_RUN=true by default)
python src/main_pipeline.py

# Run with API calls (requires API keys)
DRY_RUN=false python src/main_pipeline.py

# Allow overwriting existing newsletter (for debugging)
ALLOW_OVERWRITE=true python src/main_pipeline.py

# Test individual components
python src/test_simple_collection.py   # Test collection from all 26 sources
python src/test_complete_pipeline.py   # End-to-end test

# Run via GitHub Actions (manually trigger)
# Go to Actions tab and run "Daily Geopolitical Newsletter" workflow
```

### Utility Commands
```bash
# AI Archive Management
python cleanup_archives.py                    # Clean old archive data (30 days retention)
python cleanup_archives.py --days 14         # Keep 14 days of data
python cleanup_archives.py --dry-run         # Preview what would be deleted
python cleanup_archives.py --deep-clean      # Aggressive cleanup (remove failed runs)
python cleanup_archives.py --force           # Skip confirmation prompts

# Dashboard Generation (Unified)
python generate_unified_dashboard.py        # Generate unified dashboard to docs/dashboard.html
python scripts/rebuild_site.py               # Re-render docs/ (issue, story, index, archive, about, how-it-works, dashboard, CSS) from the issue JSONs after a template/CSS change — no pipeline run, no AI; needs BUTTONDOWN_USERNAME for the subscribe form
python src/cleanup.py                        # Legacy cleanup (keeps 30 days)
python src/sitemap_generator.py             # Generate sitemap for GitHub Pages
```

## Architecture Overview

### Pipeline Flow
1. **Collection Layer** (`src/collectors/`): Collects from 87 sources (85 RSS + 2 web scraping) across 14 global perspectives — 52 of the RSS feeds are non-Western
2. **Processing Layer** (`src/processors/`): Semantic event clustering (fastembed MiniLM + HDBSCAN in `embedding_clusterer.py`, then a conservative fragment repair: clusters with centroid cosine ≥0.85 merge, noise articles ≥0.75 from a centroid join it — so one event's Western and non-Western reports land in one grid; title-similarity fallback), dedup and scoring
3. **AI Analysis Layer** (`src/ai/`): Claude API with cost controls — one issue call (3 ranked stories + quick hits + big number, `simple_multi_stage_analyzer.py`; no sports/celebrity, quick hits deduped against story events by URL/cluster/title-overlap) plus one perspective-grid call (`perspective_analyzer.py`), with a Flesch-Kincaid readability gate (`readability.py`) whose single rewrite is ACCEPTED only if it lowers the grade without turning the copy choppy (avg sentence < 10.5 words or > 25% fragments) or dropping figures; post-generation guardrails in `src/ai/editorial.py` (sentence-case headlines by case evidence, no quick hit / big number rerun from the last issues unless it carries a new figure, big number must not repeat a figure already in the issue, quick hits relinked from state to non-state outlets of the same event; quick hits and the big number dropped when `is_off_brand` matches a domestic-crime/entertainment marker such as death row, botched execution, fraternity, lottery — Christa Pike ran 3 days as a 'follow-up', 2026-10-01..04); the prompt sees the last issues' stories, quick hits, big number and blindspot (`load_issue_history`)
4. **Newsletter Generation** (`src/newsletter/`): Hybrid issue format = THE BIG STORY (full treatment: 'How the World Covers It' perspective grid + signals) + MORE TOP STORIES (2 compact stories, each with a computed coverage mini-bar — no extra AI call) + DEVELOPING (max 3 one-line updates on RUNNING storylines — see Storylines below) + ALSO TODAY quick hits + THE BLINDSPOT (own section — by construction a DIFFERENT event than the stories, never rendered inside a story) + THE BIG NUMBER; story order is editorial (analyzer ranking, never re-sorted by score); web + email-safe renderers, named source links (`source_display.py`), machine-readable issue JSON (`issue_store.py`) including `meta` (provider, requested/served model, tokens, billed cost, readability before/after rewrite, grid cost) — check `meta` first when reviewing which model wrote an issue. Grid rows with no editorial angle (`wire_copy`) collapse into one 'Straight news, no distinct angle' line; coverage legends say 'N reports from M outlets'; the blindspot text never says who did/didn't cover it — the renderer adds 'Reported by … — no Western outlet we track' from `blindspot_outlets`. Blindspot candidates must have ≥2 outlets incl. a non-state one and must not overlap today's stories or the last 3 issues' stories/blindspots (the repeat screen compares content words minus `BLINDSPOT_FRAMING_WORDS` — the 'why it matters / security risks / global trade' boilerplate every blindspot shares once rejected an unrelated event, 2026-10-02 — and the shared words must include a proper noun or figure, so a thematic twin like Nigeria's fuel measures after Brazil's fuel tax cuts is not a repeat, 2026-10-12). The grid call makes up to 3 attempts (the third only after a `stop_reason=length` budget cut-off) and `_parse_json_object` takes the first complete JSON object via `raw_decode`, so a doubled object or trailing prose no longer sinks the grid (2026-10-03). Polymarket signals (`src/enrichment/signals.py`) need a hit on a specific term — names in `_GENERIC_TERMS` (Trump, Russia, China, EU …) alone never select a market. Shared render helpers live in `src/perspectives.py` (web, email and Pages renderers all use them)
5. **AI Archive Layer** (`src/archiver/`): Comprehensive data archiving and retention management
6. **Unified Dashboard Layer** (`src/dashboard/`): Single streamlined dashboard for GitHub Pages
7. **Publishing Layer** (`src/publishers/`): GitHub Pages deployment and email notifications
8. **Metrics & Monitoring**: Performance tracking, cost monitoring, health checks

### Key Components

#### Data Collection
- **RSS Collector** (`src/collectors/rss_collector.py`): Handles the 85 tier1 RSS feeds with enhanced content extraction
- **Web Scraper** (`src/collectors/web_scraper.py`): Scrapes 2 tier2 sources with SSL bypass for certificate issues
- **Main Collector** (`src/collectors/main_collector.py`): Parallel collection orchestration
- **Article Content Fetcher** (`src/collectors/article_content_fetcher.py`): Advanced full-text extraction from URLs
- **Connection Pooling**: Optimized HTTP connections for performance

#### Enhanced Content Extraction (NEW)
- **Multi-strategy extraction**: Uses newspaper3k, readability-lxml, and BeautifulSoup in order of preference
- **Parallel fetching**: Fetches full article content for up to 5 articles simultaneously  
- **Smart caching**: 24-hour cache to reduce redundant requests
- **Quality scoring**: Scores content quality (0.0-1.0) based on length, structure, and variety
- **Automatic enhancement**: Enhances short RSS summaries (<200 chars) with full article content
- **Configurable**: Enable/disable with `FETCH_FULL_CONTENT` environment variable

#### Data Processing
- **Deduplicator** (`src/processors/deduplicator.py`): Title similarity-based deduplication (0.85 threshold)
- **Clusterer** (`src/processors/clusterer.py`): Groups related articles
- **Content Validator** (`src/processors/content_quality_validator.py`): Quality assessment
- **Main Processor** (`src/processors/main_processor.py`): Processing pipeline coordinator

#### AI Integration
- **Claude Analyzer** (`src/ai/claude_analyzer.py`): Anthropic Claude API integration with multi-dimensional scoring
- **Cost Controller** (`src/ai/cost_controller.py`): Budget tracking and spending limits
- Mock analysis fallback for testing and API failures
- Configurable token limits (default: 16000 for Sonnet 5 — new tokenizer + adaptive thinking need headroom)
- Enhanced debug logging for API requests/responses
- **AI Data Archiver** (`src/archiver/ai_data_archiver.py`): Comprehensive data archiving for transparency

#### AI Archive System
- **Archive Management**: Tracks all collected articles, clusters, AI requests/responses, and newsletters
- **Retention Policies**: Configurable retention periods (default: 30 days) with intelligent cleanup
- **Data Transparency**: Complete audit trail of what data was sent to AI for analysis
- **Statistics Tracking**: Cost monitoring, request/response times, model usage metrics
- **Storage Optimization**: JSON-based storage with optional compression for old data
- **Structured Organization**: Date-based directory structure with unique run IDs

#### Unified Dashboard System
- **Unified Dashboard** (`src/dashboard/unified_dashboard.py`): Single streamlined dashboard generator
- **GitHub Pages Integration**: Generates directly to `docs/dashboard.html` for seamless publishing
- **Minimalist Design**: Clean, functional interface with essential metrics only
- **Latest Run Data**: Shows most recent pipeline execution results
- **Summary Statistics**: 7-day success rates, cost tracking, performance metrics
- **Real-time Updates**: Automatic generation with each pipeline run

#### AI Scoring Dimensions
The AI analyzer now evaluates stories across multiple dimensions:
- **urgency_score**: Time sensitivity (1=long-term, 10=immediate)
- **scope_score**: Geographic/political impact (1=local, 10=global)
- **novelty_score**: Unexpectedness (1=expected, 10=unprecedented)
- **credibility_score**: Source reliability (1=unverified, 10=confirmed)
- **impact_dimension_score**: Overall geopolitical significance (1=minor, 10=world-changing)
- **content_type**: Classification as breaking_news, analysis, or trend

#### Resilience Framework
- **Circuit Breakers** (`src/resilience/circuit_breaker.py`): Prevent cascading failures
- **Retry Logic** (`src/resilience/retry_logic.py`): Exponential backoff with jitter
- **Rate Limiter** (`src/resilience/rate_limiter.py`): API rate control
- **Graceful Degradation** (`src/resilience/graceful_degradation.py`): Fallback mechanisms
- **Health Monitor** (`src/resilience/health_monitor.py`): System health tracking

#### Publishing & Notifications
- **GitHub Publisher** (`src/publishers/github_publisher.py`): GitHub Pages deployment
- **Email Notifier** (`src/notifications/email_notifier.py`): Newsletter distribution
- **Dashboard Generator** (`src/metrics/dashboard_generator.py`): Performance visualization

#### Website (GitHub Pages, `docs/`)
- **Stylesheet**: `src/publishers/site.css` is the source of truth (copied to `docs/assets/style.css` on publish; light + dark). Archived issue/story pages keep their old markup, so classes they use must stay styled
- **Shell**: every page goes through `site_pages.page_shell` (masthead, one `NAV_ITEMS` list, footer) — `src/publishers/site_pages.py` is stdlib-only because `generate_simple_dashboard.py` loads it by path in its own workflow step
- **How it works** (`docs/how-it-works.html`): the pipeline as a flow diagram; the arrows carry the latest run's real counts from `meta.pipeline` in the issue JSON (collected, after_dedup, events, prompt_articles, stories, quick_hits, seconds — written by `main_pipeline.py`). With no recorded counts it prints none — never typical/estimated numbers
- **Dashboard** (`docs/dashboard.html`): built from the issue JSONs' `meta` (billed cost, served model, model time, reading grade before/after, editorial actions, flags). Until 2026-11-09 it showed a hard-coded "$0.05" cost and "4 stories"
- **Issue page**: date as the title, 'In this issue' anchors, tags above the headline (the old flex row squeezed compact headlines into a narrow column), previous-issue link; the RSS builder still reads `<section class="story" …>` and `<p class="newsletter-intro">` back out of the HTML — keep both
- **Archive**: recent issues plus an index of every evergreen story page by month (they were reachable only through the sitemap)

#### Configuration
- **Config** (`src/config.py`): Centralized configuration with env variables
- **Sources** (`sources.json`): 87 news sources configuration
- **Models** (`src/models.py`): Data classes (Article, NewsSource, AIAnalysis, etc.)

### Important Patterns

#### Duplicate Prevention
- Pipeline checks for existing newsletter before processing (line 74 in `main_pipeline.py`)
- Can be overridden with `ALLOW_OVERWRITE=true` for debugging
- Prevents duplicate runs on the same date

#### Enhanced Debugging
- Source distribution logging at collection, clustering, and AI selection stages
- Full API request/response logging when analyzing clusters
- Simulation statistics in DRY_RUN mode

#### Error Handling
- Comprehensive resilience framework with circuit breakers
- Retry logic with exponential backoff and jitter
- Graceful degradation for all external dependencies
- Structured logging with correlation IDs
- Health monitoring and alerting

#### Testing Strategy
- 15+ test files covering all major components
- Real data validation with actual RSS feeds
- Performance benchmarking included
- DRY_RUN mode for safe testing
- Integration tests for complete pipeline

#### Environment Configuration
- `.env` file for local development
- GitHub Secrets for production API keys
- `DRY_RUN=true` for testing without API costs
- `AI_MAX_TOKENS=16000` for Sonnet 5 production (new tokenizer uses ~30% more tokens; adaptive thinking spends from the same budget); the issue call uses `ANALYSIS_MAX_TOKENS=24000`, and an empty `finish=length` reply from OpenRouter is retried with a doubled budget (up to `AI_MAX_GROWN_TOKENS=32000` — a 64k retry ran past the 600 s request limit) instead of the same budget on another host
- `AI_MAX_COST_PER_MONTH=30.0` monthly budget cap for AI spend
- `ALLOW_OVERWRITE=true` to regenerate existing newsletters
- `NEWSLETTER_EDITOR_NAME` named human curator for the footer persona ("drafted with AI, curated by X") — set it only if someone really reviews issues before sending; without it the footer says plainly that the issue is written with AI and sent automatically (it used to promise a human review that never happened)
- `NEWSLETTER_TAGLINE` (default "The world's news from every side")
- `NEWSLETTER_TARGET_STORIES=3` hybrid default: big story (full treatment) + 2 compact stories; evergreen SEO story page is published for EVERY story (3 indexable topics/day)
- `READABILITY_MAX_GRADE=9.5` Flesch-Kincaid gate; denser copy triggers a simplify rewrite, kept only if it lowers the grade without making the copy choppy or dropping a figure (the 2026-09 rewrites turned ~13-word sentences into ~9-word telegrams). When an accepted first pass still leaves the copy above the target, a SECOND pass runs with concrete feedback — the sentences over 22 words and the 4+-syllable words (`readability.hardest_parts`) — under the same acceptance rules (10-28..11-02: DeepSeek 1017 drafted at grade 11.2-12.3 and one pass left 10.7-11.6); `meta.readability.rewrite_attempts` records each pass. The prompt asks for 12-18-word sentences, none over 22, and plain words
- `NEWSLETTER_HISTORY_DAYS=2` how many previous issues the analyzer sees (stories, quick hits, big number, blindspot); the blindspot screen always looks back at least 3
- `BUTTONDOWN_WEEKLY_TAG=weekly` tag for Sunday-digest subscribers (excluded from daily sends)
- Configurable AI provider support
- `FETCH_FULL_CONTENT=true` to enable enhanced article content extraction (default: true)
- `MAX_PARALLEL_FETCHES=5` maximum concurrent content fetches
- `CONTENT_FETCH_TIMEOUT=10` timeout in seconds for each fetch
- `CONTENT_CACHE_DAYS=1` days to cache extracted content

#### Archive Configuration
- `AI_ARCHIVE_ENABLED=true` to enable comprehensive data archiving
- `AI_ARCHIVE_PATH=ai_archive` to set archive directory location
- `AI_ARCHIVE_RETENTION_DAYS=30` for automatic cleanup policy
- `AI_ARCHIVE_MAX_SIZE_MB=500` to set maximum archive size limit
- `DASHBOARD_AUTO_GENERATE=true` for automatic dashboard creation
- `DASHBOARD_OUTPUT_PATH=dashboards` to set dashboard output directory

#### Performance & Metrics
- Metrics collection for all pipeline stages
- Cost tracking for AI API usage
- Performance monitoring with dashboards
- Connection pooling for HTTP optimization
- Database resilience for data persistence

## Development Notes

### Editorial rules added 2026-12-23 (review of 52 issues, 11-01..12-22)
- **Event triage** (`_triage_events`): two short calls before the cut say which pairs of close clusters (centre cosine 0.65-0.85, at most 10 pairs) are one event and which of the 40 biggest events can never run (sport, celebrity, obituaries, launches); the pairs are merged in the articles, so coverage and grid see one event. Report counts alone gave a film star's death and a football verdict 8 of 60 places while the day's strikes on Ukraine never reached the model (12-23 shadow run). Keep the questions small: ranking and grouping 100 events in one call reasoned through 32k tokens without an answer. Headlines about attacks, wars and disasters are never dropped (`_DEADLY_NEWS`). A failed call falls back to report counts. `meta.triage`
- **Broken JSON** (`_loads_issue`): a comma missing at a line end and an unescaped quote inside a text are repaired; any other defect still costs the corrective retry, and the log shows the spot
- **Prompt breadth** (`_prefilter_articles`): the 5 biggest events bring up to 4 articles, every other event at most 2; Africa, Latin America and Asia (`geo.region_of`) are filled to 4 events each; 4 slots for single reports. `meta.prompt_events` counts the events (60 articles used to be ~15 of ~280 events). A shadow run prints the chosen headlines as `PROMPT …` lines
- **Full text** (`src/content/selected_fulltext.py`): only the ~60 prompt articles and the lead's grid members are fetched (90 s / 45 s budget, consent walls rejected); the pipeline's own enrichment is still skipped above 100 articles. `meta.full_text`, `meta.grid_full_text`
- **Lead** (`_ensure_covered_lead`): 5+ outlets from 3+ perspective groups, else the next fresh story with impact >= 7 and at most one point lower leads (subject and preheader are rewritten). Extraordinary events lead anyway: impact 10, or impact, urgency and novelty all 9+. No replacement -> `thin_lead` quality flag. Coverage also counts reports the clusterer filed elsewhere (`_same_event_elsewhere`, cosine >= 0.72 to the story's centre plus a shared name)
- **Blindspot**: never a step by a Western government or company (`geo.western_actor`: the actor of at least half of the headlines), never the lead's confrontation (two shared countries, or cosine >= 0.55). Skips are in `meta.grid_actions`
- **Running storylines** (`src/ai/continuity.py`): embeddings (>= 0.42) and shared names pick at most 3 earlier items per item, one short model call decides, names the topic for the DEVELOPING label and says whether there is a new fact. If the call fails: cosine >= 0.60, or a shared name with cosine >= 0.40. The word lists in `storylines.py` are now only a candidate source and the fallback without embeddings (tests, DRY_RUN) — do not grow them for new false matches
- **Big number**: the second chance picks from every event of the day the issue does not carry and is shown stories, quick hits and DEVELOPING; a shared figure blocks only when the texts share a topic; promotion keeps 5 quick hits at first, 4 as a last resort; "805 million euros" shows as €805 million
- **Outlook** ("What to watch"): the next concrete event with its date, never "in the next 72 hours" or silence as the outcome (`fact_check.VAGUE_OUTLOOK`)
- **Final fact check** (`src/ai/fact_check.py`): one call per story and one per 5 short items compare every text (also the e-mail subject and preheader) with its own sources after all edits; a fix is accepted only without new figures and not when the full source does contain what an excerpt lacked; wrong quick hits, DEVELOPING lines or the big number may be dropped (4 quick hits stay); what stays open is a `fact_check:` quality flag. `meta.fact_check`

### Storylines and DEVELOPING (anti-repetition)
- `src/ai/storylines.py` identifies an event across days by its DISTINCTIVE names (story `signal_terms`, capitalised names in quick hits): Tigray, Mekelle, flydubai, RAF Fairford. Generic actors/places (Russia, Trump, NATO, oil, EVERY country name and demonym, US states, 'Democratic'/'Republic' — `GENERIC_TERMS`; 'Congo' once made Kenya's first Ebola case a 'Congo' storyline, 'California' and 'Democratic Republic of Congo' made false ones on 10-07; leaders' FIRST names and the ministers/envoys/spokespeople quoted on a new subject every day — Rubio, Vance, Hegseth, Lavrov, Peskov, Guterres, Rutte, von der Leyen, Kallas — are generic too, after 'Donald Trump' demoted the Netanyahu endorsement to DEVELOPING on 10-19 and 'Secretary of State Marco Rubio' tied his India visit to the Graham Act waiver on 10-21); a multi-word name is trimmed of titles/generic words at its edges before it becomes a storyline key, so the DEVELOPING label reads 'Marco Rubio', never 'State Marco Rubio'; names need 4+ letters, except 3-letter ALL-CAPS acronyms (PHP, RSF, PKK — the 10-22 lead 'AI uncovers a flaw in PHP' had no 4-letter name, so the 10-23 blindspot offered the PHP patching rush as the story the West missed) while everyday agencies and outlets (FBI, IDF, BBC …) are generic; seas, straits, ranges, rivers and world regions (`_GEOGRAPHY`: Black Sea, Hormuz, Sahel, Donbas …) are places like countries, and so are capitals (`_CAPITALS`: 10-29 'Belgrade' tied an embassy knife attack to the Serbian election) common first names never count alone (`_FIRST_NAMES`: 'john' dropped a Ghana quick hit on the 10-31 shadow run) though they stay part of a full name's phrase, common nouns capitalised inside names (Nobel Peace Prize, Kingdom Tower, Flight MH370, Wall Street — 12-2026) are furniture, RAF/ANC count only inside a name's phrase, and outlet-name words (`_OUTLET_WORDS`, incl. The Diplomat: 'A Foreign Policy analysis says …' made 'policy' a storyline) — on 10-25 'Black Sea drone strikes' tied Bulgaria's presidential vote to the previous day's Khoryv sinking, ran in DEVELOPING as 'Black' and crowded out the Serbia election update; names are compared without diacritics and labels keep the spelling first seen (10-27: 'Aleksandar Vučić' did not match 'Aleksandar Vucic' as a phrase, so the label was the bare first name, and 'María Corina Machado' fell back to 'Caracas'); a clause after a dash starts a sentence, so the big number's '1,000+ — People French police arrested …' no longer makes 'people' a name (10-27 it relabelled the Oleshky ceasefire 'People' and dropped the day's big number), and common nouns capitalised mid-sentence (people, workers, thousands …) are furniture; a name known from any entry also tags entries that wrote it in lower case (the 10-05 blindspot's 'flydubai'), and quick hits are checked against recent blindspots too and title/month/furniture words never count; single names of 5+ letters also match short suffixes (Siberia/Siberian)
- The analyzer prompt only LISTS the stories the reader already followed (one sentence: fresh events first) — the DEVELOPING logic itself is enforced in code, because a prompt carrying the full storyline rules and a `developing` output field made DeepSeek reason past 32k tokens without answering (2026-10-06 shadow runs). Only the LEAD may continue a storyline that was a big story in the last 2 issues; a continuing story further down is demoted to DEVELOPING (an issue keeps >= 2 stories). Quick hits in a running storyline move to DEVELOPING (max 3, one per storyline, new facts only); quick hits restating today's stories are dropped. The analyzer asks for exactly the target number of stories and 8 quick hits (a reserve 4th story + 8-10 quick hits pushed reasoning past 32k tokens and the analysis to 18 minutes), so a demotion can leave 2 stories; at most 8 quick hits are published. Blindspot candidates are also screened against today's stories' headlines/clusters and the Western pool with stemmed word overlap (10-06: the Moscow drone strike was story #2 and the blindspot). Every editorial decision is recorded in `meta.editorial_actions`
- Blindspot candidates that share a distinctive name with today's stories or anything in the last 5 issues are skipped (2026-10-05 offered flydubai — the week's most-covered story — as a blindspot); a blindspot must be an EVENT, not a statement; candidates are ranked by distinct non-state outlets; a candidate whose title matches a Western outlet's title anywhere in the pool (event split across clusters) is skipped; the big number must contain a figure and must not continue a running storyline; the analyzer also returns `big_number_backup` from a different event and the first candidate that passes the screens runs (10-25, 10-27 and 10-31 went out with none); the 'figure already in the issue' check ignores one-digit counts, which turn up everywhere (a '3 drones' big number was dropped over an unrelated '3'); when no candidate survives (13 of 41 issues in 11-03..12-13 had none), a quick hit's own figure moves into the slot (only while 5+ quick hits remain), else one short model call picks a figure from articles outside today's stories (the figure must be in its article and pass every screen), else a candidate dropped only for a running storyline or a story's event runs; a '0' never runs. Headlines flagged by `headline_overclaims` get one short rewrite call, kept only if it no longer overclaims (the email subject follows when it restated the claim) — `_repair_issue` in `simple_multi_stage_analyzer.py`
- Grid members are focused on the story's distinctive names (no TASS-on-Donetsk row under a Kyiv-bridges story); quotes that date a past event in the future (source typos) are dropped
- A quick hit's or the big number's link must be about its text: when the linked article shares < 20% of the item's (stemmed) words and another article in the pool shares >= 40%, the item is relinked (`_better_link`; 10-06 shadow runs linked a 'super El Nino' quick hit to a pre-COP fossil-fuel article)
- Big number must describe today's event (a context naming an earlier year is dropped); Nobel science prizes are off-brand; headlines that state as fact what the body calls unconfirmed are flagged in `meta.quality_flags`
- `scripts/issue_quality_report.py` writes a checklist to the run summary and `::warning::` annotations for degraded sections (no grid angles, no blindspot, < 5 quick hits, choppy copy, flags) — it never fails the job

### Working with Sources
- Current configuration: 87 sources (85 RSS + 2 web); on 2026-11-02 ECFR (403 everywhere) became the Stimson Center, Human Rights Watch (403 to the collector) became Amnesty International, and The New Humanitarian joined (global_south), all vetted on the Actions runner; expanded 2026-09-08 with 33 vetted non-Western/European feeds (RT, CGTN China, Global Times, Haaretz, Ynetnews, El País, Folha, Hindustan Times, NDTV, Korea Times/Herald, Taipei Times, Bangkok Post, Nation, Punch, Africanews, Mail & Guardian, IPS, Le Monde, Der Spiegel, Euronews, ANSA, Ukrainska Pravda, Ukrinform, Novaya Gazeta Europe, Lowy …) after removing 8 dead feeds (Arab News, Asia Times, EUobserver, Kyiv Independent, Times of Israel, China Daily, Jerusalem Post, Brookings — its feed has an XML entity feedparser rejects, 0 entries since at least August). Feeds behind Cloudflare bot protection (Indian Express, Times of Israel, Arab News, Al Arabiya, Rest of World, Chatham House, Daily Sabah, Middle East Monitor) return 403 to the collector on datacenter IPs and cannot be used — a feed that passes `validate_sources.py` can still 403 in the pipeline, so confirm new feeds with a `ci.yml` dry run (it has a `workflow_dispatch` for any branch). Feed requests carry browser-like headers — the browser `User-Agent`, `Accept: */*`, `Accept-Language` (2026-10-22): the old XML-only Accept header got 404 from Nation Africa on every run, and an HTML-first Accept list tried in between made Ynetnews serve a page instead of its feed; `validate_sources.py` fetches the same way (feedparser's own fetcher, with its XML-only Accept header, reported MercoPress, Nation Africa and Human Rights Watch dead for two weeks while the pipeline read the first fine). Human Rights Watch (403 to the collector, 200 to the validator's urllib fetch — a TLS/bot rule) and ECFR (403 everywhere) could not be read from the runner and were replaced on 2-11; Global Times' feed has been stale since 10-09 (no working alternative feed found: /rss/opinion 404, homepage advertises none)
- Each source carries `perspective` (one of 15 axes incl. `ukrainian`, see `src/perspectives.py`), `state_affiliated` (state media are cited as framing data with a visible label, never as sole source of fact) and `reliability_tier` (1-3); optional `site` (article domain when it differs from the feed domain) and `display` (clean outlet name)
- Each source carries a per-source `weight` (0.7–1.3) that scales relevance scoring, deduplication preference, and is passed to the AI as an editorial-quality signal
- Validate feeds with `python scripts/validate_sources.py` (add `--strict` in CI to fail on dead feeds); a weekly `source_health.yml` workflow runs it every Monday. To vet feeds before adding them, put them in `sources.candidates.json` and run the validator with `--file sources.candidates.json` (or dispatch `source_health.yml` with the `file` input on any branch — the sandbox cannot reach news sites, the Actions runner can)
- Freshness windows are per category: think_tank 72h, analysis 48h, everything else 24h (`RSSCollector.FRESHNESS_WINDOW_HOURS`)
- Feeds without publication dates (Sixth Tone, Nikkei Asia) are dated by first sighting, not by "now": `src/collectors/first_seen.py` persists url → first-seen in `docs/data/first_seen.json` (committed by the daily workflow with the rest of docs/), so an undated entry is fresh for exactly one issue; blindspot candidates are additionally capped at 36h (`PerspectiveAnalyzer.BLINDSPOT_MAX_AGE_HOURS`)
- The collector sends a full browser User-Agent (`USER_AGENT` in config) — Cloudflare-protected feeds return 403 to bot-style UAs
- Entries whose title is mostly non-Latin script (Cyrillic, CJK, Arabic …) are skipped at collection (`RSSCollector._is_latin_script`) and a feed with more than half its entries skipped logs a WARNING naming it: an English newsletter cannot cite an article its readers cannot read — the Novaya Gazeta Europe feed (`/feed/rss`) turned out to be the Russian-language edition and five quick hits in 10-06..10-21 linked readers to Russian articles; the source now uses the English edition `/feed/rss/en` (vetted 10-21 on the Actions runner) and the filter stays as the safety net. `validate_sources.py` prints each feed's newest title for this reason (language and section are invisible in an entry count), has a 20 s socket timeout (one stuck feed used to be able to hang the whole job with no output) and, for a candidate URL that is a web page, lists the feeds the page advertises so vetting can start from an outlet's homepage
- Add new RSS sources to `tier1_sources` in `sources.json`
- Add web scraping sources to `tier2_sources` with CSS selectors
- Test new sources with `test_simple_collection.py`
- Validate with `src/processors/content_quality_validator.py`

### AI Integration
- AI provider is configurable: `AI_PROVIDER=openrouter` (default, DeepSeek V4.1 Flash, checkpoint 1017) or `anthropic`
- Keys: `OPENROUTER_API_KEY` for OpenRouter, `ANTHROPIC_API_KEY` for Anthropic — the unused one can stay set, it is the rollback path
- All calls go through `src/ai/llm_client.py`, which mimics the Anthropic Messages API response shape so `api_utils` and the analyzers need no provider-specific code
- Switching providers is one env var; no code revert
- Cost controls via `src/ai/cost_controller.py`
- Token limit: 16000 for production with Sonnet 5 (configurable)
- Sampling params (temperature/top_p/top_k) are NOT sent — Sonnet 5 rejects non-default values with HTTP 400
- Responses are parsed via `src/ai/api_utils.extract_response_text()` — adaptive-thinking models may emit thinking blocks before the text block, so never read `response.content[0].text` directly
- Costs come from the provider's actually billed amount when it reports one (OpenRouter does); the `AI_INPUT_COST_PER_MTOK`/`AI_OUTPUT_COST_PER_MTOK` rates are only a fallback — for Anthropic they were 20x off the real OpenRouter charge
- Mock analysis automatic fallback with realistic simulations
- Prompt customization in `claude_analyzer.py` (line 217-261)
- Multi-dimensional scoring for better story selection
- **Comprehensive archiving**: All AI requests/responses automatically archived for transparency

### AI Archive System
- **Archiver Integration**: Automatic archiving throughout pipeline execution
- **Data Tracking**: Complete audit trail of collected articles, clusters, AI analysis
- **Retention Management**: Configurable cleanup policies via `cleanup_archives.py`
- **Statistics**: Cost tracking, processing times, model usage across all runs
- **File Organization**: Date-based structure (`YYYY-MM-DD/run_{uuid}/`) for easy navigation
- **JSON Storage**: Human-readable JSON files for all archived data

### Debug Dashboard System
- **Dashboard Generation**: Rich HTML dashboards with interactive Plotly charts
- **Visualization Types**: Source performance, cost analysis, processing times, success rates
- **Multi-view Support**: Individual runs, multi-day summaries, trend analysis
- **Auto-generation**: Integrated into pipeline and GitHub Actions workflow
- **Responsive Design**: Professional styling with mobile-friendly interface
- **Export Options**: PDF generation support via Kaleido engine

### Newsletter Generation
- HTML templates in `templates/` directory
- Output saved to `output/` directory
- Professional styling with multi-dimensional impact scores
- GitHub Pages deployment to `docs/` directory
- Sitemap generation for SEO
- Content balancing: ~25% breaking news, 75% analysis/trends

### X.com Thread Generation (NEW)
- **Thread Generator** (`src/social/x_thread_generator.py`): Generates Czech X.com threads
- **Single API Call**: Everything handled in one Claude call (analysis → Czech translation → formatting)
- **Smart Selection**: Only stories with impact score ≥ 7.0 become threads
- **Czech-Native**: Direct Czech generation, not translation - more natural
- **HTML Preview**: Export to `docs/threads/` for manual review before posting
- **Character Validation**: Automatic 280-char limit checking per tweet
- **Mock Mode**: Test generation without API calls
- **Disabled in production since 2026-10-30** (`X_THREADS_ENABLED=false` in `daily_newsletter.yml`): the threads were never posted, cost ~$0.095/day on Sonnet 5 (4x the whole issue), and the prompt sees only one story's title/why/overlooked/prediction — none of the grid, blindspot, DEVELOPING or a link to the issue — and invents 'impact on Czechia' filler. A rebuild should be one thread per issue from the lead's perspective grid + blindspot + issue link, on the main model after a Czech quality test
- **Configuration**:
  - `X_THREADS_ENABLED=true` to enable
  - `X_THREADS_MAX_DAILY=4` max threads per day
  - `X_THREADS_MIN_IMPACT_SCORE=7.0` minimum story score

### GitHub Actions
- Daily send: Claude cloud scheduled tasks (Anthropic's cloud, no device involved) dispatch `daily_newsletter.yml` via `gh api`: the primary at ~06:05 UTC wakes one long-lived cloud session, a backup at 06:40 UTC wakes a second session (created with this repo as its source) and dispatches only if today's issue is still missing. Each is bound to its own session because a scheduled task that starts a fresh session gets no GitHub access (tested 2026-12-02: the fresh sessions ended without dispatching); two sessions cover the 2026-11-29 case where the single watchdog session restarted and its wake-up arrived a day late. The cron slots 03:23/04:47/06:11 are a last-resort fallback: GitHub starts them 8-20 h late (2026-11: 11:13-18:58, once 02:03 the next day, which emailed an issue at 02:14 UTC). The precheck makes `schedule`/`repository_dispatch` runs a no-op outside the 05:45-13:00 UTC send window (`SEND_WINDOW_START`/`SEND_WINDOW_END`) and every non-manual run a no-op once today's issue is on `main`; `repository_dispatch` type `publish-newsletter` still works for an external scheduler (DEPLOYMENT.md)
- Manual `workflow_dispatch` runs are guarded by the same precheck (the daily issue is started by the 06:00 UTC cloud dispatch; the cron slots fire hours late); only `force=true` regenerates and RESENDS an existing issue, and only `force`/`dry_run` set ALLOW_OVERWRITE
- A manual `dry_run=true` run never emails, never commits docs/ and never deploys Pages (mock content)
- Email delivery is verified after publishing: a Buttondown rejection (e.g. its prohibited-keyword filter — 2026-09-18 was never sent over "Leroy Merlin") is retried once with the keyword neutralized in the email only; a final failure turns the job red and opens an issue, while the website still deploys
- LLM calls have a wall-clock limit `AI_REQUEST_TIMEOUT_S=600` (one retry, `AI_TIMEOUT_RETRIES=1`) and log provider, requested vs served model, latency and tokens per call
- Manual trigger with dry-run option
- No push trigger on the production workflow — pushes to `src/**` run `ci.yml` (dry-run validation, publishes nothing); code changes go live with the next scheduled run
- Issue creation on repeated failures
- Artifact retention for 30 days including AI archive data and dashboards
- Automatic AI archive cleanup (30-day retention policy)
- Debug dashboard generation and deployment to GitHub Pages
- Concurrency control to prevent conflicts
- Enhanced logging with archive and dashboard status reporting

### Monitoring & Alerts
- Health checks via `src/resilience/health_monitor.py`
- Performance metrics in `src/metrics/`
- Cost tracking with budget alerts
- Email notifications for failures
- **Interactive Debug Dashboards**: Rich HTML dashboards with Plotly visualizations
- **AI Archive Monitoring**: Complete transparency of AI requests/responses and costs
- **Automated Dashboard Generation**: Daily dashboards and multi-day summaries
- Source distribution tracking throughout pipeline
- Real-time processing metrics and success rate monitoring

### Database & Persistence
- SQLite for local data storage
- Database resilience with retry logic
- **AI Archive Storage**: JSON-based comprehensive data archiving
- **Dual Retention Policies**: 30-day retention for both SQLite and AI archive data
- **Automated Cleanup**: Legacy cleanup via `src/cleanup.py` and new archive cleanup via `cleanup_archives.py`
- **Archive Organization**: Date-based directory structure with unique run identifiers
- **Data Transparency**: Complete audit trail of AI interactions and pipeline execution

### Known Issues & Workarounds
- SSL certificate verification disabled for web scraping (line 121 in `web_scraper.py`) - required for some sources with certificate issues
- AI model is `deepseek/deepseek-v4.1-flash-1017` (the 2026-10-17 checkpoint) via OpenRouter since 2026-10-28, after a shadow run on 10-27 produced a complete issue in 102 s of analysis (the previous checkpoint took 260-1070 s that week); it is the default in `daily_newsletter.yml` and `ci.yml`, and a repository variable `AI_MODEL` overrides it. DeepSeek V4.1 Flash has run the newsletter since 2026-09-15, chosen in a blind test over 11 production days (beat claude-sonnet-5 by 8.7 points at 1/15th the cost). Rollback to the previous checkpoint: `AI_MODEL=deepseek/deepseek-v4.1-flash`; to Anthropic: `AI_PROVIDER=anthropic AI_MODEL=claude-sonnet-5`
- Do NOT set a `reasoning` cap for DeepSeek — limiting it measurably lowered quality in the test
- X.com threads (disabled since 2026-10-30) generate CZECH and were never tested on DeepSeek; `X_THREADS_AI_PROVIDER`/`X_THREADS_MODEL` keep them on a separate model if needed. They use `X_THREADS_MAX_TOKENS=16000` (the old 4000 was eaten by Sonnet 5's adaptive thinking — 17 of 49 threads parsed in 09-12..09-29), a tolerant JSON parser with one retry, and their cost is recorded in the cost controller
- ALLOW_OVERWRITE environment variable for debugging duplicate prevention
- Archive cleanup required for long-running installations to manage disk space

## Archiving System Benefits

### Complete Data Transparency
The comprehensive AI archiving system provides full visibility into:
- **What data** was collected from each source
- **Which articles** were clustered together 
- **Exact prompts** sent to the AI for analysis
- **Full AI responses** including reasoning and scoring
- **Cost breakdown** per request and total per run
- **Performance metrics** for each pipeline stage

### Advanced Debugging & Monitoring
- **Interactive dashboards** with rich visualizations using Plotly
- **Historical trend analysis** across multiple days/weeks
- **Source performance tracking** to identify problematic feeds
- **AI cost optimization** through detailed cost analysis
- **Processing time monitoring** to identify bottlenecks
- **Success rate tracking** for reliability monitoring

### Operational Intelligence
- **Automated cleanup** with configurable retention policies
- **Intelligent run classification** (successful vs. failed runs)
- **Deep clean options** to remove only failed runs while preserving successful data
- **Storage optimization** with size monitoring and alerts
- **Batch dashboard generation** for comprehensive analysis
- **GitHub Pages integration** for easy access to monitoring dashboards