# Hephaestus

Hephaestus is a local-first supply chain intelligence dashboard. It builds a SQLite graph of public companies, enriches those companies with market and profile data, discovers supplier/customer relationships, and exports a static JSON payload for the browser dashboard in `docs/`.

The project is designed around a simple split:

- Local Python jobs own ingestion, enrichment, LLM-assisted discovery, and export.
- SQLite stores the company and supply-chain graph.
- A static frontend reads `docs/dashboard_lite.json` (the dashboard without business summaries and per-company investor metrics, about a quarter of the size) and fetches `docs/company-data/<letter>.json` when a company brief opens; `docs/dashboard_data.json` remains the complete record for downloads, static pages and validators. It renders the market overview, screener, watchlist, comparison view, sector pages, company briefs, and Supply Chain X-Ray.

## Repository Layout

```text
backend/
  additional_sources.py   Company IR, procurement, regulatory, and configured source collectors
  auto_discover_edges.py  LLM-assisted supply-chain discovery
  database.py             SQLAlchemy engine/session setup
  db_health.py            SQLite readiness check for local and scheduled runs
  db_snapshot.py          snapshot the SQLite graph outside the checkout and restore it when the file is lost
  export.py               SQLite to docs/dashboard_data.json export
  generate_predictions.py Top-50 graph-aware research signal exporter
  main.py                 URL scrape -> LLM parse -> database workflow
  models.py               Node and Edge ORM models
  parser.py               Ollama structured extraction prompt/schema
  private_companies.py    Private-company registry: validation, helpers, `validate` command
  repair_dashboard_from_decisions.py
                          Restores approved links into the published dashboard export
  scraper.py              Web article text extraction
  sec_sources.py          SEC filing and material-contract exhibit collectors
  seed_db.py              Alpaca equity universe seeding
  seed_edges.py           Manual starter relationships
  seed_private_companies.py
                          Registry companies and their curated edges into the database
  update_metrics.py       YahooQuery financial/profile enrichment
docs/
  DATA_SOURCES.md         Source inventory and source-quality guidance
  TESTING.md              Local checks, CI jobs, and scheduled pipeline notes
  index.html              Static dashboard shell
  methodology.html        Public explanation of sources, review rules, labels, and limits
  company/                Pre-rendered, indexable page per linked company plus an index
  app.js                  Dashboard behavior
  styles.css              Dashboard styling
  dashboard_data.json     Exported dashboard data (complete)
  dashboard_lite.json     Homepage payload: same structure minus summaries and investor metrics
  company-data/           Per-letter detail shards fetched when a brief opens
  status.json             Last run: data date, companies (all published, `private_companies` of them private), links, new links, companies researched, filings swept; `discovery` says whether those counts are from this run (`ran`), from a run with no discovery step (`not_run`, kept from `discovery_at`) or missing because discovery did not finish (`stale`)
  link_history.json       Daily published link-count history
  changes.json            Day-over-day graph changes, newest first (from link history)
  feed.xml                RSS feed of the same changes
  predictions.json        Published, research-only top-50 signal export
  prediction_history.json Outcome history used for conservative recalibration
one_off_scripts/
  alpaca_fetch.py         Manual Alpaca/Yahoo diagnostic script
run_pipeline.sh           Seed, enrich, export, and optionally push dashboard data
```

## Requirements

- Python 3.10+
- Ollama running locally for LLM extraction, for example `ollama serve`
- Alpaca API credentials for seeding active US equities
- Network access for Alpaca, YahooQuery, Wikipedia, SEC EDGAR, and article scraping

Install Python dependencies:

```bash
pip install -r requirements.txt
```

For testing and CI details, see `docs/TESTING.md`. For source coverage and source-quality guidance, see `docs/DATA_SOURCES.md`.

## Credentials

Do not hardcode Alpaca keys in source files. The scripts read credentials from environment variables first:

```bash
export ALPACA_API_KEY="your-api-key"
export ALPACA_SECRET_KEY="your-secret-key"
```

For local use, you can also create `~/.ssh/alpaca_paper_keys`:

```text
Key:YOUR_ALPACA_API_KEY
Secret_Key:YOUR_ALPACA_SECRET_KEY
```

If hardcoded keys were ever committed or pushed, rotate them in Alpaca before continuing.

## Initialize The Database

Create the SQLite schema:

```bash
python3 backend/database.py
```

Check whether the local database file is usable:

```bash
python3 backend/db_health.py
```

Require a seeded company universe before a scheduled run:

```bash
python3 backend/db_health.py --require-nodes
```

Keep a copy of the graph outside the checkout and put it back when the file is lost (the scheduled run does
both: it snapshots after its work and restores before it would re-seed; the newest three copies are kept in
`~/.hephaestus/snapshots`, or `HEPHAESTUS_SNAPSHOT_DIR`, `HEPHAESTUS_SNAPSHOT_KEEP`):

```bash
python3 backend/db_snapshot.py snapshot
python3 backend/db_snapshot.py list
python3 backend/db_snapshot.py restore
python3 backend/db_snapshot.py drill
```

`drill` rehearses a restore without touching the live database: it puts the newest usable snapshot into a
scratch folder with the same code the failsafe uses, checks the result, prints what came back (companies,
links, links pending review, filing read-dates) next to the live figures, and deletes the scratch copy. It
exits 0 only when the rehearsal worked. The "Database restore drill" workflow runs it by hand on the
pipeline's runner, where the snapshots are.

Seed public companies from Alpaca:

```bash
python3 backend/seed_db.py
```

The seeder keeps marginable, tradable listings on NASDAQ, NYSE, ARCA, BATS and TXSE, and only ever adds
rows. The scheduled run calls it every night, so new listings are picked up; if Alpaca cannot be reached
then, the run warns and goes on with the companies it has. A company that stopped trading before the
database was last rebuilt is not in it, and an approved link to it is reported by `apply` and not published.

For a quick test run:

```bash
python3 backend/seed_db.py --limit 25
```

To rebuild the local database from scratch and refresh dashboard data:

```bash
./scripts/rebuild_db.sh
```

The rebuild runs the same publishing steps in the same order as the scheduled workflow and `run_pipeline.sh` (apply the tracked decisions, apply the review-page decisions, clean up, persist the decisions, audit, export, repair from the persisted decisions). Before it deletes the old database it merges that database's decisions into `data/edge_review_decisions.json` with `edge_review_decisions.py export --only-newer`, which adds or updates but never drops a decision the file holds a newer verdict on. A normal `export` also keeps every decision about a pair the database has no edge for (for example a company missing from a fresh runner), and `apply` warns about each decision it could not apply.

For a limited debug rebuild:

```bash
./scripts/rebuild_db.sh 25
```

## Update Market Data

Populate pricing, market cap, valuation, profile, and analyst fields:

```bash
python3 backend/update_metrics.py
```

For a quick test run:

```bash
python3 backend/update_metrics.py --limit 25
```

## Build Supply Chain Edges

Seed the curated starter hardware relationships:

```bash
python3 backend/seed_edges.py
```

Run LLM-assisted discovery for companies that do not yet have relationships:

```bash
python3 backend/auto_discover_edges.py --limit 5
```

Discovery combines Wikipedia operations/product sections, recent Yahoo Finance headlines (its per-ticker RSS feed: yahooquery's news call has answered `["error"]` for every ticker since at least 2026-11-06; three failed requests in a row switch the feed off for the rest of a run, a ticker with no news does not), recent SEC EDGAR annual filings, SEC material-contract exhibits, company IR/web pages, configured source URLs, government procurement summaries, and sector-aware regulatory datasets. The extraction model is `HEPHAESTUS_EXTRACTION_MODEL` (default `llama3.1:8b`); the scheduled workflow pulls it alongside the review models, and discovery prints an extraction summary and a loud warning when every extraction fails, so a missing model can no longer look like a quiet day. Every Ollama request is bounded: extraction by `HEPHAESTUS_EXTRACTION_MAX_TOKENS` (2048) and `HEPHAESTUS_EXTRACTION_TIMEOUT_SECONDS` (300), consensus review by `HEPHAESTUS_REVIEW_MAX_TOKENS` (512) and `HEPHAESTUS_REVIEW_TIMEOUT_SECONDS` (180), scenario prose by `HEPHAESTUS_SCENARIO_MAX_TOKENS` (800) and `HEPHAESTUS_SCENARIO_TIMEOUT_SECONDS` (180). Grammar-constrained output can otherwise loop while staying valid JSON, and on a 32k-context server one company stalled a run for an hour. When an answer is cut off at that cap or loses a comma, the complete dependencies written before the damage are kept (they still pass the same validation, review panel, and audit as any other); an answer with nothing readable is asked for once more (`HEPHAESTUS_EXTRACTION_ATTEMPTS`, default 2), and only then counts as an extraction failure that leaves the company in the queue. A failing or missing model is never asked twice. The filing sweep reads every filer's latest annual report, largest first, with no market-cap floor by default (`HEPHAESTUS_SWEEP_MIN_MARKET_CAP`, default 0): it needs no GPU, small suppliers are where a single customer is most often a large share of revenue, and a small company's own filing is often the only public record of who supplies it. Each filing is re-read after `HEPHAESTUS_CONCENTRATION_RECHECK_DAYS` (120), and once more after the extraction rules change (`HEPHAESTUS_SWEEP_RULES_UPDATED`, an ISO timestamp) or the private-company registry changes (a filing read before a company was added could not have named it; the newest `last_updated` among private nodes is the signal, and the per-run limit spreads the re-read over days, largest filers first); a private company has no annual report, so it is never a filer; the scheduled job reads up to 1,000 filings or 45 minutes per run, and that time counts against discovery's own budget so the job's timeout is unchanged. LLM discovery keeps a $250M floor by default (`HEPHAESTUS_MIN_MARKET_CAP`), researching companies with no tracked relationships first and then companies whose 30-day research cooldown has expired; a private company is never a subject of it (no filings, no market data) but can be the counterparty a model names, resolved only by its exact name or registry alias, never by fuzzy matching. Discovery itself stops after `HEPHAESTUS_DISCOVERY_MAX_SECONDS` (unset locally, 6000 in the scheduled job) and defers the rest of the queue, so review, export, and publish always run inside the job timeout.

The current source mix includes:

- SEC EDGAR annual/quarterly filings and material-contract exhibits.
- Company IR, newsroom, and website pages discovered from market profile data.
- Custom configured URLs for investor presentations, earnings transcripts, shipment-data exports, paid datasets, partner pages, and other curated evidence.
- USAspending award summaries.
- SAM.gov opportunities when `HEPHAESTUS_SAM_API_KEY` is set.
- openFDA device 510(k), device recall, and drug enforcement records for healthcare, medical device, pharma, and biotech companies.
- FCC equipment authorization data for technology, electronics, telecom, wireless, and hardware companies.
- NHTSA manufacturer records for vehicle-related companies.

Annual reports are also mined deterministically for **customer-concentration disclosures** — the customers an issuer must name because they account for 10% or more of its revenue ("Apple accounted for approximately 24% of our net sales"). Each match becomes a pending `Revenue Concentration` edge from the filer to the named customer, cites the filing, and stores the disclosed share in `revenue_share`, which the dashboard shows as "24% of revenue" on the relationship card and the research signals use to scale how much of a customer's signal transfers to its supplier. A percentage belongs to a name only when the sentence's structure says so: a table row gives a name its own figures (the first is this year's, and a blank "*" there means below 10% this year, not last year's figure), "A, B and C accounted for 18%, 11% and 10%, respectively" maps by position and counts every name in the list, tracked company or not, and gives nothing when the counts differ, and a joint or aggregate figure ("together", "in the aggregate", "the five largest customers"), a range ("between 14% to 28%"), a ceiling ("less than 10%"), a negation ("no single customer, including Walmart ...") or a name that is really something else ("the Southern Region") is no customer's share. Disable it with `HEPHAESTUS_USE_CUSTOMER_CONCENTRATION=0`.

The same annual report is read for **supplier statements**: the suppliers the filer says it depends on ("We rely on Taiwan Semiconductor Manufacturing Company Limited (TSMC) for the production of all wafers", "We primarily rely on Amazon Web Services ... to host our cloud computing", "We purchase memory from SK Hynix Inc., Micron Technology, Inc., and Samsung"). `backend/supplier_dependence.py` needs no model. A sentence must speak for the filer ("we", "our"), carry a dependence cue, and name a listed company in full where the cue puts the supplier. Each becomes a pending edge from the supplier to the filer (`Foundry Services`, `Contract Manufacturing`, `Cloud Infrastructure Provider` or `Supply Relationship`) citing the filing, with the direction fixed by the filing exactly as for customer disclosures, and the model panel reviews it before it is published. Disable the reader with `HEPHAESTUS_USE_SUPPLIER_STATEMENTS=0`.

What the reader refuses is what its first nightly runs got wrong. Reading every link it produced by hand (558 published, 62 waiting, and the panel's rejections it still produced: 655 in all) found 120 wrong links (116 for the reader to judge; the other four tie a company to its own warrants or preferred shares), so the reader now skips: negations, former suppliers and plans ("plan to rely on AMD"); customers, retailers, storefronts and licensees that sell the filer's product; a partner that develops or sells the filer's drug ("we depend on AbbVie for the commercialization of ..."); sales channels ("we offer our service on public clouds provided by AWS", "social media platforms such as Pinterest"); auditors, lenders, investors, parents and pay consultants; court cases and tax rulings ("relying on the reasoning in Amgen", "the IRS ruling relied on representations from us and MasterBrand"); a rival's product; one-off asset purchases; and a company doing its own work. A name must also read as a name: a one-word name that another listed company shares ("Toro") names neither; a word the same filing uses in lower case, or in capitals as an acronym it defines as something else ("age-related macular degeneration (AMD)"), is not the company; "DoW" is not Dow, "MiniMed Flex" is not Flex, "Tier 1 automotive" is not "1 Automotive", "ATI-052" and "Lucid-MS" are drugs, and a short all-caps name counts only for a company big enough to own it (AT&T and IQVIA, not "CSP" or "IDT"). Run over the same 655 links, the reader keeps 505 of 505 real suppliers and drops 114 of the 116 wrong ones (96.7% of what it keeps is correct; the two it still passes, one customer and one valuation firm named like a utility, are in `tests/test_supplier_dependence.py`). Those 655 links are the rules' own test set, so the figure is a ceiling: read cold, before the second round of rules, the reader still passed 27 of the 46 wrong links in the pending set, and 5 of the 35 panel rejections it kept were wrong in ways the rules had not seen. A last check read every filer's filing cold (574 filings): the reader produced 563 links, 19 of them new to any earlier run, and of those 14 were real, 2 doubtful and 3 wrong, each a new name collision ("Nov." read as NOV Inc., "C. V. F-36" as V.F. Corporation, "API technology" as APi Group) that is now a rule and a test.

Four cleanup steps keep what is already published honest, and the audit gate checks each so a regression cannot reach the site: **(1)** every stored supplier statement is read again with the current rules and rejected if its sentence no longer passes (a person's approval stands; a link a later rule fix supports again is reopened for a person, never put straight back on the site); **(2)** a warrant, preferred or rights line is not a company (the sweep read its parent's annual report again and linked the parent's suppliers to it), neither is a hedged ADR ("BP p.l.c. ADRhedged", a second listing: a filing naming BP had been read as naming both, and the site published PAA to BP and PAA to BPH), and a company is not its own supplier through another listing; **(3)** one link published through two listings of a company (Alphabet's GOOG and GOOGL, Zillow's Z and ZG) keeps the one a person settled, else the oldest; **(4)** every stored customer disclosure is read again with the current reader: a share that belongs to another customer is corrected in place, a joint, aggregate, range or blank-cell figure is cleared while the link stays (Garmin does distribute for Iridium, the filing still fixes the direction, and the card shows no number rather than a wrong one), a name that is really a place or a segment goes back to a person, and a person's own approval, share included, stands. A stored excerpt that starts mid-sentence is never judged, because what was cut off may have named more customers. A new filing statement also replaces the weaker links waiting for the same pair (a Wikipedia line saying "Nvidia is a customer of TSMC" no longer blocks the 10-K that says "we utilize foundries such as TSMC"); curated seeds waiting for a person are left alone.

**Private companies in the filing readers.** The two readers also link the registry's private companies (see Private Companies below): "We rely on Stripe to process payments" makes Stripe a supplier of the filer, and "OpenAI accounted for 20% of our revenue" makes OpenAI a customer with its share. A private company is only ever a counterparty. It has no CIK and no annual report, so the sweep never reads it as a filer and never writes to its row (its `last_updated` is the registry's change signal); LLM discovery never researches it as a subject (no filings, no market data) and resolves a counterparty a model names only by its exact name or registry alias, never by a fuzzy match. A filing read before the registry last changed could not have named a company added since, so the registry's newest `last_updated` makes every filing due again, a day's limit at a time, largest filers first; `HEPHAESTUS_SWEEP_RULES_UPDATED` also moved to 2026-10-23 for the filings read before the readers knew the registry at all. `auto_discover_edges.known_company_names` and `build_supplier_index` are the one place the readers' name list is built, for discovery, the nightly re-read of stored sentences and the audit, so a statement that names a private company survives the re-read exactly as one that names a listed company does. A private company has no market cap, so the guards that weigh one (the short all-caps acronym test: "AT&T" but not "CSP") cannot judge it; it is held to the registry's spelling instead. The name must be written the way the registry writes it (`xAI`, not `Xai`; "stripe", "plaid", "mistral" and "the anthropic principle" are never read), in capitals only when long enough to be no acronym, as one phrase ("Together, AI" is two), not as a word the same filing also uses in lower case ("ramp up", "to scale"), not as a longer name or a product ("Azure Databricks", "Plaid Link", "Plaid Education"), not as the filer's own web address ("Lucyd.co"), and not when a listed company or another private one carries the same name (the listed company keeps it). Aliases are other spellings of the same company, with or without the legal form. Every other sentence rule applies unchanged: with the 674 hand-labelled supplier statements and the 182 customer disclosures re-run with the named company swapped for a private one, the private run reads what the listed run read (of the 276 supplier statements it keeps, 263 are right, 12 doubtful and 1 wrong, and it drops 73 of the 74 wrong ones; 162 of 164 customer shares are identical, and the other two continue as a longer name: "OpenAI Logistics").

Read against real filings, the way the supplier statements were: a scratch registry of 117 private companies (31 AI, fintech and consumer names, 27 large private firms, and 59 that annual reports actually name as suppliers or licensors) was run over the latest annual reports of the listed filers, 3,853 in all, essentially the whole sweep. Every link was read by hand. The rules were tuned on 431 filings (23 links: 19 right, 3 wrong, 1 doubtful); the other 3,424 were read cold in four rounds, each round's wrong links turned into general rules before the next: 65 links, 52 right, 11 wrong, 2 doubtful (80%), the last round on 998 untouched filings with the final rules 7 of 7. The 11 wrong links were an auditor's fees (twice), an app store that sells the filer's games, AI labs named as competitors (twice), a refinery the filer delivers gold to, the filer's own web address and brand, a trustee's data, an insurer's cover, a cited price source and a different company with the same short name ("Fidelity"); each is now a rule and a test except the last, which no sentence rule can see (the registry must not list a bare common brand). With the registry as merged (41 companies) the same 3,853 filings give 16 links, all right (Stripe 8, OpenAI 4, Anthropic 2, Databricks 1, Cargill 1), so the sweep adds roughly that many today. Most sentences that name a private company (competitor lists, investments, auditors' reports, partnerships) are correctly left alone; the readers miss most true statements ("our launch provider, SpaceX", "we entered into a supply agreement with Catalent", a customer named without a share), which `tests/data/private_statement_labels.json` records beside the links and the near misses. The rules were tuned on their evaluation sets, so the figures are a ceiling for the tuned rounds and the cold rounds are the honest estimate.

SEC annual filings and exhibits are primary-source evidence and are enabled by default; they can be disabled for faster local experiments:

```bash
HEPHAESTUS_USE_SEC_SOURCE=0 python3 backend/auto_discover_edges.py --limit 5
HEPHAESTUS_USE_SEC_EXHIBITS=0 python3 backend/auto_discover_edges.py --limit 5
```

SEC requests use `HEPHAESTUS_SEC_USER_AGENT` when set, falling back to the project default user agent.

Broader source collection is also enabled by default. Use these toggles when you want a narrower or faster run:

```bash
HEPHAESTUS_USE_ADDITIONAL_SOURCES=0 python3 backend/auto_discover_edges.py --limit 5
HEPHAESTUS_USE_IR_SOURCES=0 python3 backend/auto_discover_edges.py --limit 5
HEPHAESTUS_USE_PROCUREMENT_SOURCE=0 python3 backend/auto_discover_edges.py --limit 5
HEPHAESTUS_USE_REGULATORY_SOURCE=0 python3 backend/auto_discover_edges.py --limit 5
```

SAM.gov opportunities require a public API key from SAM.gov:

```bash
export HEPHAESTUS_SAM_API_KEY="your-sam-api-key"
python3 backend/auto_discover_edges.py --limit 5 --sectors Industrials Technology
```

To add company-specific source URLs such as investor presentations, annual-report PDFs converted to web pages, shipment-data pages, earnings-call transcripts, partner pages, or paid dataset exports, copy `data/source_urls.example.json` to `data/source_urls.json` and add ticker-keyed entries:

```json
{
  "sources": {
    "AMD": [
      {
        "url": "https://ir.amd.com/",
        "title": "AMD Investor Relations",
        "source_type": "Company IR"
      }
    ]
  }
}
```

Set `HEPHAESTUS_SOURCE_CONFIG=/path/to/source_urls.json` to use another file. Press/news article body fetching is off by default because it is noisier and publisher terms vary; enable it with `HEPHAESTUS_FETCH_NEWS_ARTICLES=1`. Increase or reduce the source context budget with `HEPHAESTUS_CONTEXT_MAX_CHARS`.

Optional sector targeting:

```bash
python3 backend/auto_discover_edges.py --limit 10 --sectors Technology Industrials
```

Research already-connected companies:

```bash
python3 backend/auto_discover_edges.py --limit 10 --deep-dive
```

AI-discovered relationships are saved as pending by default. Review them before publishing:

```bash
python3 backend/review_edges.py list --status pending --limit 20
python3 backend/review_edges.py approve 123 --note "Verified source"
python3 backend/review_edges.py reject 123 --note "Wrong direction or not a supply-chain link"
python3 backend/review_edges.py edit 123 --type "Manufacturing" --product "Advanced node wafer fabrication"
```

You can also filter the review queue by company:

```bash
python3 backend/review_edges.py list --status pending --source AMD
python3 backend/review_edges.py list --status pending --target TSM
```

To batch-curate pending edges with a local Ollama model:

```bash
python3 backend/review_edges_with_ollama.py --model qwen2.5:14b-instruct --limit 25
python3 backend/review_edges_with_ollama.py --model qwen2.5:14b-instruct --limit 250 --apply
```

The Ollama reviewer can approve, reject, or reverse high-confidence edges. Ambiguous edges stay pending. Review reports are written to `reports/ollama_edge_review.csv` by default.

Long review runs can be resumed safely:

```bash
python3 backend/review_edges_with_ollama.py --model qwen2.5:14b-instruct --limit 1000 --apply --max-seconds 3300
python3 backend/apply_ollama_review_report.py reports/ollama_edge_review.csv --min-approve 0.85 --min-reverse 0.85
```

As in the nightly reviewer, a report's `reverse` verdicts are applied only when the run opts in with `--apply-reversals`; each row is committed on its own, so one verdict that conflicts with another edge between the same two companies is reported and skipped instead of losing the whole report.

Persist reviewed decisions outside the local SQLite database:

```bash
python3 backend/edge_review_decisions.py export
python3 backend/edge_review_decisions.py apply
```

The exported decisions live in `data/edge_review_decisions.json` so future database rebuilds can reapply the reviewed approvals/rejections.

## Export Dashboard Data

Before publishing dashboard data, run the quality audit:

```bash
python3 backend/audit_data_quality.py
```

The audit checks for duplicate tickers, reversed role-label edges, non-supply relationships, and self-edges. To make it fail a pipeline when warnings are present:

```bash
python3 backend/audit_data_quality.py --fail-on-warnings
```

Write the static dashboard payload:

```bash
python3 backend/export.py
```

After export, repair the payload from persisted reviewed decisions and validate it:

```bash
python3 backend/repair_dashboard_from_decisions.py
python3 backend/validate_dashboard_data.py
```

This repair step is important. The broad stock screener still prefers companies with current market data, but approved/manual supply-chain relationships should not disappear just because Yahoo/market metrics are temporarily missing for one endpoint. The export already publishes every company that has an approved link, with or without market data. The repair step uses `data/edge_review_decisions.json` as the durable source of reviewed links and attaches them to the companies the export published; a decision whose company the export left out (a financial, real-estate or shell company, or one this database does not hold) is skipped and reported rather than re-added as a blank "Reviewed relationship endpoint" page, and `validate_dashboard_data.py` fails if such a placeholder ever appears. It writes stable `relationship_key` values so the dashboard link count is not tied to volatile SQLite edge IDs. A pending edge is published only when its source is a curated label such as "Manual System Jumpstart"; a URL that merely contains "Manual" is AI-derived evidence, as in the evidence checks.

By default, export is conservative: it includes reviewed/manual edges and hides unreviewed AI-discovered edges. To publish AI research edges anyway:

```bash
HEPHAESTUS_EXPORT_AI_RESEARCH=1 python3 backend/export.py
```

Use that mode only after reviewing the generated relationships; LLM extraction can create plausible but wrong links.

The exported dashboard includes review metadata for CI and maintainer workflows. Each published relationship also carries a compact `review_summary` (curated seed, consensus panel vote count, single-model review, or human review, plus a short rationale) and a `source_title` citation derived from the collector that supplied the evidence, so the dashboard can show how a link was verified and where it came from (a link merged from several sources keeps each URL paired with its own title in `sources`, since a title can itself contain " / "); `docs/methodology.html` documents the sources, review rules, and limitations for readers. The pending review queue itself is not part of the public experience.

The dashboard payload also includes investor-facing derived metrics:

- `investor_metrics.unique_links`, `approved_links`, `pending_links`, and `sector_exposure` summarize the published graph.
- Each company has `investor_metrics` with upstream/downstream counts, approval counts, top counterparties, average confidence, explainable scores, and last verified date.
- `docs/link_history.json` keeps one rolling snapshot per UTC date of published relationship keys so the dashboard can show what changed between daily runs without adding duplicate same-day snapshots. The overview renders that comparison as a "What changed in the graph" panel, and `python3 backend/generate_change_feed.py` derives `docs/changes.json` and an RSS feed (`docs/feed.xml`) from the same snapshots; both pipelines run it after validation. Days are compared by supplier-to-customer pair: a pair that stays published but whose leading dependency type changed (which changes its `relationship_key`) counts as updated, not as one removed link plus one new one, and feed entries for it carry `previous_type`. Control characters that XML 1.0 forbids are stripped from the feed.
- `update_metrics.py` refreshes companies that have supply-chain links before the rest of the universe, so a throttled market-data crawl degrades the long tail rather than the companies people open. "Today's Change" is the move from the previous close (`regularMarketPreviousClose`) to the current price, and is left empty (shown as N/A) when either is missing. A crawl in which most companies got no data, or whole batches failed, says so in its summary and as a GitHub Actions warning; the run goes on with yesterday's stored prices, and stops only when no company has a stored price to publish.
- The static UI uses those fields for search filters, watchlist cards, comparison views, source/evidence modals, sector pages, and company Decision Briefs.

The scores are intentionally simple and explainable. They describe the tracked links, not the company's business risk:

- `concentration_score` is the share of a company's links on its larger side: the larger of its supplier and customer counts, divided by the total. 1.0 means every tracked link is on one side. It does not measure dependence on any one supplier or customer (most linked companies read 1.0, because the graph usually holds one side of a company's supply chain).
- `risk_score` is 0.45 x the larger-side share, plus 0.35 x the share of links not approved, plus 0.20 x (100 - average confidence), as a 0-100 number. `supplier_risk` and `customer_risk` split the larger-side term by side (upstream or downstream share x larger-side share).
- The site no longer shows these four fields (it labelled the first two "Larger-side share" and "Data gap"): they are built from how one-sided a company's links are, so they say little about its business or its dependence on any one counterparty. They stay in the JSON for existing consumers, and the site shows the supplier and customer counts instead.
- `review_score`, `confidence_score`, and `freshness_score` expose the components instead of hiding them behind a black-box AI score.

The website's Supply Links number counts unique stable relationship keys. Relationship rows appear from both sides of a connection, so the raw number of upstream/downstream rows is usually about twice the unique link count.

## Reviewing Held Links

Links the pipeline cannot settle on its own (a reversed direction, a relationship published both ways, an unclear excerpt) wait in the review queue. Review them at https://kdigitalsystems.github.io/Hephaestus/review.html (not linked from the site, and not indexed):

1. Each link shows its evidence, why it is waiting, and a suggested action read from the evidence ("The excerpt says GLW supplies AAPL"). Approve, reverse or reject it with a click, or with `a` / `r` / `x` (`j` / `k` to move, `s` to take the suggestion, `u` to undo). **Accept suggestions** decides every suggested link in the current filter at once.
2. Decisions stay in the browser until **Open pull request** sends them: GitHub opens its new-file editor with a file under `data/human_review/` filled in; choose "Create a new branch ... and start a pull request" and merge it. A session too large for one link downloads the file and opens GitHub's upload page instead.
3. The next pipeline run applies the file with `backend/apply_human_review.py` as a human verdict (which no automated rule overrides) and records it in `data/edge_review_decisions.json`. Re-applying a file changes nothing.

`backend/review_queue.py` writes the page's data, `docs/review_queue.json`, during export: every pending link with its category, suggestion, the two companies' market caps, and any link running the other way between the same two companies. Links to the largest companies come first (the larger endpoint's market cap), because their pages get the most visits; the page can also sort oldest or newest first. Held links whose excerpt the evidence rules classify as junk are rejected during cleanup, so the queue holds only what needs a person.

## Private Companies

Companies without a stock listing (AI labs, payment processors, data vendors) are tracked as nodes of the graph, so a relationship between a public company and a private one - a cloud provider supplying a lab, a processor serving a retailer - appears like any other. They are marked **private** on the site.

**What is shown:** the name, sector and industry, a one-sentence description, headquarters, founding year and website from a reviewed registry, and the relationships involving the company, each with its verbatim evidence excerpt and verification label. **What is not:** price, market capitalization, valuation, funding rounds, revenue or headcount. None can be verified from free sources and all go stale, so none is stored or shown. A private company is never sent to the market-data crawl (`update_metrics.py` skips it, so it does not count as "returned no data"), has no price chart, and is not part of the research signals, which rank companies by market capitalization.

**How a company is added (by pull request).** Add an entry to `data/private_companies.json`:

```json
{"id": "OPENAI", "name": "OpenAI",
 "aliases": ["OpenAI, Inc.", "OpenAI Global, LLC"],
 "sector": "Technology", "industry": "Artificial Intelligence",
 "description": "AI research and products company; maker of ChatGPT and the GPT model family.",
 "website": "https://openai.com", "hq": "San Francisco, California, USA", "founded": 2015,
 "sources": ["https://..."], "checked": "2026-10-22", "listed_as": null}
```

- `id` is 6-14 capital letters or digits starting with a letter. It is stored as the node's ticker; every US-listed ticker is at most five characters, so it can never be a real one.
- `aliases` are the exact strings filings use for the company, legal names included; the display name is always matched too. An alias must be distinctive: use `Scale AI`, not `Scale`.
- `sector` must be one the export publishes (not Financial Services, Real Estate or Shell Companies; a payments company is Technology / Payments Infrastructure).
- `description` is one neutral factual sentence of at most 280 characters, with no valuation, funding, revenue or headcount figures and no superlatives. `sources` are the pages that back the name, headquarters, founding year and website, and `checked` is the date they were verified; neither is published.
- A company that is already public (same ticker, name or alias after legal forms and share classes are ignored) must not be in the registry.

Supply relationships that are known from a primary source can be seeded in `data/private_seed_edges.json`: `source` is the supplier and `target` the customer (either may be a registry `id`), with the real `source_url`, its title and the verbatim excerpt, which must name both companies by name or alias. Investments, ownership and plain partnerships are not supply relationships. Seeded edges enter as *pending* and are judged by the review panel like any other; edges that already exist are left alone. Run `python3 backend/private_companies.py validate` before opening the pull request; CI runs the same checks.

`backend/seed_private_companies.py` writes both files into the database. It runs after the public universe is seeded and before `update_metrics.py`, discovery and the replay of review decisions (a decision about a private company needs its node), in `run_pipeline.sh`, `scripts/rebuild_db.sh` and the scheduled workflow. It is idempotent: a run with nothing new writes nothing, so `last_updated` keeps meaning "the registry changed". An entry that turns out to be a public company already in the database is refused with a warning rather than duplicated, a seed edge that cannot be used is skipped and reported, and empty files are a no-op. A private node whose entry was deleted from the registry is reported and left alone; `python3 backend/seed_private_companies.py --prune-orphans` deletes it with its edges.

**When a private company goes public.** Set its `listed_as` to the new ticker. Once that ticker is in the database, the next run moves the private node's edges to the public company (where both have the same link the better-reviewed one is kept), carries its review decisions over to the new ticker in `data/edge_review_decisions.json`, and deletes the private node. The entry can then be removed in a later pull request.

## Getting Found

Every page carries a canonical URL, a description, and link-preview tags (Open Graph and Twitter card) with a shared 1200×630 image, `docs/og-image.png` (source `scripts/og_image.html`; re-render with `node scripts/render_og_image.js`). The generated company pages are the indexable content: one per company with tracked links, listed in `docs/sitemap.xml`.

Search engines do not find a GitHub Pages project site on their own, and a `robots.txt` under `/Hephaestus/` is never read (crawlers read only the domain root's), so the sitemap has to be submitted by hand once:

1. **Google Search Console** (https://search.google.com/search-console): add a *URL-prefix* property for `https://kdigitalsystems.github.io/Hephaestus/`. Verify it with the HTML-file method: download the `google….html` file it offers, commit it to `docs/`, and press Verify once the site has published it. Then open **Sitemaps** and submit `sitemap.xml`, and use **URL inspection** → *Request indexing* on the home page and a few large company pages (for example `company/NVDA.html`).
2. **Bing Webmaster Tools** (https://www.bing.com/webmasters): import the site from Search Console (or add it and verify with the `BingSiteAuth.xml` file in `docs/`), then submit the same sitemap. Bing's index also feeds DuckDuckGo and several AI search tools.
3. Link to the site from somewhere crawled: the repository's *About → Website* field, the README, and any post or profile that mentions the project.

A custom domain (a `docs/CNAME` file plus a DNS record) makes `robots.txt` and its `Sitemap:` line work and gives the site its own search presence; set `HEPHAESTUS_SITE_URL` to the new address so canonical URLs, the sitemap, and the feed follow it, and update the absolute URLs in `docs/index.html` and `docs/methodology.html`.

**Counting visits.** `docs/analytics.js` is loaded by every public page and does nothing until you set `GOATCOUNTER_CODE` in it to a [GoatCounter](https://www.goatcounter.com) site code (free for non-commercial use, no cookies, no personal data). Once set, each page view is counted, including the dashboard's own routes (`#company?ticker=NVDA`), so the GoatCounter dashboard shows which companies people open. Visitors who send Do Not Track or Global Privacy Control are never counted, and neither are local copies. The review page does not load it.

## Graph-Aware Research Signals

Hephaestus also publishes a bounded research-signal view for the 50 largest exported companies by market capitalization. It is research tooling, not investment advice, a price target, or a recommendation to trade.

Each signal combines a small set of explainable direct inputs with one-hop supply-chain propagation:

- Direct inputs: recent published price change, analyst target gap, and the exported analyst recommendation.
- Customer-to-supplier propagation: a positive customer signal can contribute a dampened positive demand signal to a tracked supplier.
- Supplier-to-customer propagation: supplier-side signals use a smaller weight because their effect on the customer is more ambiguous.
- Relationship confidence, approval state, the disclosed revenue share when the supplier reported one, and later measured relationship-type performance constrain every transfer.

Every published prediction contains its direct and network scores, structured inputs, all contributing relationship paths with source evidence (each counterparty is counted once, and the network score is the sum of the published path contributions), confidence, bull/bear scenarios, model version, and generation time. Scores remain deterministic and auditable. A local Ollama model may write concise scenario prose once the scores are fixed; it cannot choose a direction or change a score, confidence or starting price, and its prose is screened for recommendation and price-target language. That screen is the only check on the prose: it is not verified against the evidence, so it can mention things the evidence does not support. Read the scores, inputs and cited relationship paths as the signal and the scenario text as commentary.

Run a local deterministic export:

```bash
python3 backend/generate_predictions.py --limit 50
python3 backend/validate_predictions.py
```

Use local Ollama only for scenario narration:

```bash
python3 backend/generate_predictions.py --limit 50 --use-ollama --require-ollama --ollama-model qwen2.5:7b-instruct
```

The export also publishes a `track_record` block — resolved count, hit rate, the hit rate an "always up" guess would have achieved over the same signals, per-direction rates, and how many matured signals are still awaiting price data — and the Predictions view shows it above the signals, stating plainly when the signals have not beaten that naive baseline. Only directional (up/down) signals are scored; a neutral signal is an abstention, recorded as `no_call`. Because the same companies are predicted every day and consecutive 30-day windows overlap, each company counts at most once per window (the share classes of one company, such as Alphabet's GOOG and GOOGL, count as one company), and the record stays experimental until it has at least 30 such independent signals spanning three non-overlapping 30-day periods. The relationship-type weights are learned from the same independent signals, not from every daily repeat; `calibration.resolved_predictions` and `track_record.resolved` are therefore the same count, and `resolved_with_overlap` keeps the raw one. The `track_record` block also counts the entries `excluded` from scoring and those graded from a `rebased_to_adjusted_series` start price (see below).

What the record shows so far is limited, and the Predictions view should be read that way. In the first 35 generation days (27 July to 8 October 2026, 1,750 stored signals) the model made 1,466 `up` calls, 284 `neutral` abstentions and no `down` calls: its lowest score (-0.065) never reached the -0.08 threshold for a `down`. A model that only ever says `up` scores exactly what "always up" scores, so its hit rate equals `always_up_hit_rate` by construction (0.539 over 165 independent signals when this was written) and says nothing about skill. The network part of a score is the sum of the path contributions clamped to +/-0.30, and 10 of the top 50 sat at that clamp on 8 October 2026, where it means "many positively scored neighbours" and nothing finer. `established` only says the sample is large enough (30 independent signals over three non-overlapping periods). A claim of skill would also need `down` calls that were right and a hit rate that stays above `always_up_hit_rate` across periods; until then the numbers are a measurement of the method, not evidence that it works.

`docs/prediction_history.json` retains prediction snapshots, one entry per line. Unresolved predictions are always kept, in full, until their horizon can be evaluated. Once an entry is scored it is compacted to what scoring, calibration and retrieval read (its scenario prose and the evidence text of its connection paths are dropped; the relationship types stay) and it is kept for `SCORED_RETENTION_DAYS` (365 days), not for a fixed number of entries: a track record over several independent 30-day periods needs months of scored history, and the old 2,000-entry cap kept less than one period of it, so the record could never leave `experimental`. Replayed against the real history with stub prices, the file is about 15 MB after six months and levels off near 20 MB after a year (6.8 MB when this changed); lowering `SCORED_RETENTION_DAYS` is the lever, though it must stay above about 90 days (three periods and the last one's maturity) for the record to be able to become established.

On later runs, signals whose 30-day horizon has matured are evaluated against the first available Yahoo daily close on or after the target date, then recorded as correct or incorrect and used to conservatively recalibrate relationship-type transfer weights. Yahoo's daily close is adjusted for later stock splits, but the starting price is a quote taken at generation time, so the two can be on different bases (Amphenol's 2-for-1 split graded two up calls as -46%). The starting price is therefore checked against the close of the session before generation from the same series: if they agree within 20% the published quote is used as it was, otherwise the series close is used and the entry records `start_price_basis: adjusted_series_close` and `graded_start_price` (the published `starting_price` is never rewritten). Entries scored before this check existed are re-graded once on the next run, from both ends of the same series, and marked `start_price_basis`; an entry whose prices cannot be fetched stays as it was and is tried again. A split smaller than 5-for-4 is not detected. If the history lookup is unavailable for a new signal, it is not scored: it stays unresolved, `evaluation_attempts` records the failures, and it is retried on the next run. There is no fallback to the current price; the exporter always supplies the lookup, and only a library caller that passes none would ever grade against the current exported price. Early results are shrunk toward neutral weights so a few lucky predictions do not distort the model. The Ollama pass also retrieves a small, local set of resolved historical outcomes with matching tickers, sectors, or relationship types for scenario context. This retrieval layer is deliberately bounded and auditable; it can evolve to an embedding store later without changing the published prediction contract.

The Watchlist is local to the browser via `localStorage`; it does not require accounts or a backend. The Compare view is routeable with hash parameters, for example `#compare?a=AMD&b=NVDA`.

The Exposure view (`#exposure?ticker=TSM`, or the Exposure button on any company brief) answers "who is affected if this company is disrupted": it walks the published graph two hops in each direction, listing direct dependents, second-order dependents (companies whose suppliers depend on the target), and the target's own suppliers, with the path shown for every hit. Rows are flagged when the evidence uses single-source language ("sole source", "substantially all") and show disclosed revenue shares; the sector breakdown of exposed companies links to each sector page. Everything is computed in the browser from `dashboard_data.json`.

The dashboard reads:

```text
docs/dashboard_data.json
```

Open `docs/index.html` through a static file server or GitHub Pages. Some browsers restrict `fetch()` for local `file://` pages, so a tiny local server is usually smoother:

```bash
python3 -m http.server 8000 -d docs
```

Then visit `http://localhost:8000`.

Useful local smoke checks:

```bash
python3 -m pytest tests/test_additional_sources.py tests/test_sec_sources.py -q
python3 -m compileall -q backend tests
node --check docs/app.js
node tests/check_app_link_count.js
node tests/check_app_behaviors.js
python3 backend/validate_dashboard_data.py
git diff --check
```

Full local test suite:

```bash
python3 -m pytest -q
```

GitHub CI runs Python tests on Python 3.10 and 3.12, frontend/dashboard checks on Node 24, shell syntax checks, committed whitespace checks, and dashboard validation. Standard CI disables live source fetching and relies on mocked unit tests for external API collectors. The scheduled GPU pipeline runs the SQLite-backed relationship audit after live discovery and review.

`main` only accepts changes through pull requests. The two scheduled publishing workflows are the exception: they authenticate as the **Hephaestus Pipeline Bot** GitHub App (secrets `HEPHAESTUS_APP_ID` and `HEPHAESTUS_APP_PRIVATE_KEY`, minted per run with `actions/create-github-app-token`), and that app is the only actor on the ruleset's bypass list.

Research-signal generation is isolated in `.github/workflows/predictions.yml`. It uses the self-hosted GPU runner and Ollama, writes only `docs/predictions.json` and `docs/prediction_history.json`, and does not alter the daily discovery/update workflow. The prediction and daily graph workflows share a concurrency group before their publishing steps, preventing simultaneous pushes to `main`. Standard CI includes a separate prediction-export check that runs without Ollama. Scheduled prediction generation fails when Ollama cannot produce any valid, screened scenario rather than quietly publishing a model-fallback run. It also refuses to run (non-zero exit, so the step fails and nothing is committed that day) when the dashboard has not been republished since the previous run, is more than 72 hours old, or carries the previous run's prices for at least 80% of the companies; the previous signals then stay published under their own date instead of being re-issued as new, and `--allow-stale-dashboard` overrides the check for a manual run. In the stored history, the seven early generation days that repeated the previous day's prices (before this check existed) are marked `excluded` with `exclusion_reason: duplicate_start_price` and count toward neither the track record nor the calibration.

The app uses hash routes such as `#company?ticker=AMD` internally, which search engines do not index, so `python3 backend/generate_static_pages.py` pre-renders one static page per company with published relationships under `docs/company/<TICKER>.html` (suppliers, customers, verification labels, evidence, citations, and links back to the interactive brief and exposure map), plus `docs/company/index.html` and `docs/sitemap.xml` listing them all. Both pipelines run it after the feeds; pages for companies that lose their last relationship are removed. `docs/robots.txt` points crawlers at the sitemap.

## Full Pipeline

Run the standard daily pipeline:

```bash
./run_pipeline.sh
```

Run a limited debug pipeline:

```bash
./run_pipeline.sh 25
```

The pipeline checks local database readiness, initializes the SQLite schema if needed, seeds the private-company registry, reapplies persisted edge decisions, reviews a bounded batch of pending AI edges with an Ollama consensus panel, exports the dashboard, repairs approved links from persisted decisions, validates the published JSON, fails fast if any step fails, and commits dashboard, link-history, and review-decision changes. It refuses to run on any branch other than `main`, and it stops with an error when `ollama` is installed but the daemon is not responding, so an unreviewed batch can never be published as if it had been reviewed.

Review behavior can be tuned with environment variables:

```bash
HEPHAESTUS_REVIEW_MODELS=qwen2.5:7b-instruct,llama3.1:8b,mistral:7b-instruct \
HEPHAESTUS_REVIEW_LIMIT=200 \
HEPHAESTUS_REVIEW_MAX_SECONDS=3300 \
HEPHAESTUS_REVIEW_MIN_CONFIDENCE=0.85 \
HEPHAESTUS_REVIEW_CONSENSUS_MIN_VOTES=2 \
HEPHAESTUS_REVIEW_CONSENSUS_MIN_RATIO=0.66 \
./run_pipeline.sh
```

By default the reviewer runs three 7B/8B-class models one at a time so they fit on a 12GB GPU. A pending edge is auto-applied only when the configured consensus threshold agrees on the same action and direction. Split votes, low confidence, or direction disagreement stay `pending` instead of being published as approved links; a direction disagreement means any one model voting the opposite direction (two approvals and a reverse), while a dissenting reject does not block a 2-of-3 decision. A model that times out or returns unparsable JSON casts no vote; an edge that no model could answer is retried on up to three runs and then held, and a run stops after three such edges in a row. Fund, ETF, trust, bond-issue and blank-check names are recognised as whole words (`AST SpaceMobile` is not a SPAC), so the vehicle rule no longer rejects them; links an earlier version rejected that way are reopened to `pending` for the panel by the cleanup step.

To skip local AI review during a manual pipeline run:

```bash
HEPHAESTUS_RUN_OLLAMA_REVIEW=0 ./run_pipeline.sh
```

The scheduled GitHub workflow checks that Ollama is available on the self-hosted runner and pulls the configured review models if they are missing:

```bash
ollama pull qwen2.5:7b-instruct
ollama pull llama3.1:8b
ollama pull mistral:7b-instruct
```

The scheduled workflow and local scripts both run the same publishing safety sequence:

```bash
python3 backend/export.py
python3 backend/repair_dashboard_from_decisions.py
python3 backend/validate_dashboard_data.py
```

## Data Model

`Node` represents a company or tracked entity. Important fields include:

- `name`
- `ticker`
- `entity_type`: `Company`, or `Private Company` for a registry company (its `ticker` is the registry id and its profile is in `metadata_json`; it never has market data)
- `sector`
- `industry`
- market and valuation metrics
- profile fields such as CEO, employees, and business summary

`Edge` represents a supply-chain relationship:

- `source_id`: supplier/provider
- `target_id`: customer/receiver
- `dependency_type`
- `product`
- `confidence_score`
- `source_url`
- `source_title`
- `evidence_excerpt`
- `review_status`: `pending`, `approved`, or `rejected`
- `revenue_share`: percentage of the supplier's revenue attributed to the customer when the supplier disclosed it (10% customers); otherwise null
- `review_note`

AI-discovered relationships require a substantive excerpt from the collected source text. The discovery, review, cleanup, repair, and published-data validation stages all reject missing or placeholder evidence; explicitly curated manual seeds remain supported. Discovery also checks that the excerpt actually appears in the text the collectors gathered (minor rewording is tolerated), trusts a model-supplied ticker only when it names the extracted company, and keeps `evidence_source_url` only when it is one of the URLs Hephaestus itself fetched.

An excerpt that does not name both companies is judged by `evidence_quality.evidence_support`: it supports the link only when the unnamed company is plainly the excerpt's subject ("It also reported its top customers as ... Microsoft", "In 2020, 21.7% of revenues were from Shell") and the wording places it on the correct side. Excerpts that never refer to one company, describe a past relationship ("used to", events before 2010), or describe availability, integrations, ecosystems or rivals are rejected; backwards or ambiguous ones are held for a person. Measured against a hand-labelled set of 131 such links, it kept no junk and rejected no valid link. A company's name for this check is its listed name without the listing text ("Shell plc American Depositary Shares (Each represents two Ordinary shares)" is "shell", "Docebo Inc. Common Shares" is "docebo"); the share description used to stay in the name, so a filing that just said "Shell" never counted as naming it (306 of ~4,000 names) and every such link was held for a person.

When an excerpt does name both companies, it is still rejected if they appear only as items in lists of names with nothing relating them ("Big Tech ... Alphabet (Google), Amazon, Apple, Meta (Facebook), Microsoft, and Nvidia"), if the only link is an integration, collaboration or platform listing ("BlackLine integrates with ... ERP systems, including SAP SE, Oracle"), or if the excerpt is scraped page furniture such as a stock-quote widget. A list sentence that relates the list to a company outside it ("IDMs such as Intel, NXP ... outsource some of their production to TSMC") is kept. On 203 hand-labelled links it caught 21 of 22 co-mentions and rejected none of the 76 valid ones.

`evidence_quality.evidence_direction` reads which way the excerpt says the supply runs ("Corning is one of the main suppliers to Apple", "Ambarella chips were used in ... encoders from Harmonic", "United Rentals is an authorized dealer for Motorola"). Each phrase pattern is tried both ways round, passive voice and nouns such as "purchase agreement" are not read as the buyer, and when both readings match the more explicit phrase decides or no answer is given. A model-approved link whose excerpt says the reverse is held for a person rather than reversed automatically, because the same reading also flags some junk. On the 203 hand-labelled links it found 24 of the 36 backwards ones and flagged none of the 76 correctly directed ones.

Excerpts that describe something other than a current supply relationship are rejected whether or not they name both companies: sales, mergers, spin-offs and joint ventures ("Amphastar bought Baqsimi from Eli Lilly in a deal"), fines, hires, security investigations, data sharing, brand licensing and speculation (`evidence_quality.NON_SUPPLY_EVENTS`, read from the excerpt only, never from a model's rationale), and relationships dated only by events before 2010 or with an end date in the past ("In 1984, Logitech won a contract", "Until 2021, ..."). Only a year that dates an event counts, so "Apple's 2009 27-inch iMac" is not stale, and "since 2007" is ongoing. A short alias that is exactly another listed company's name ("HP" for Helmerich & Payne, whose ticker is HP) does not count as a mention, and discovery resolves such an acronym to the company named by it. On the hand-labelled sets this caught 46 of 56 remaining junk links and rejected no valid link.

Investor news is rejected the same way (`evidence_quality.investor_news`): an analyst rating or pick ("Wells Fargo named Cadence and Synopsys among its top chip stocks"), a share-price move ("Lam Research jumped 6% after ..."), two stocks compared ("Better Dividend Stock: Dominion vs. MGE Energy"), a board seat, an executive hire, a funding round or an investment. It applies only when the excerpt has nothing else in it: wording that relates the companies as buyer and seller, or reports a deal between them ("Darden expands Uber partnership. DRI stock rallies."), keeps it in front of the models or a person, and a result is not a share price ("Revenue rose 12%"). Each phrase decided at least one real rejected link. Of the 363 held links read by hand in December 2026 it rejects 37, none of them among the 97 kept, and one of 1,025 published links (Lam Research -> Applied Materials, two rivals in one headline).

A link to a fund, trust, bank or other financial company, REIT or blank-check company is rejected before either hold above is considered, not after. That rule rejects the link whatever the excerpt says, and the site does not publish financial or real-estate companies at all, so the hold only cost a person a click; 39 of the 363 held links were of this kind ("NXP" read as a Nuveen bond fund, "NATO" as an ETF, an article quoting a bank's analyst). The nightly cleanup rejects the ones already waiting, with a note the vehicle-rule reopening recognises, so a company wrongly classed as a fund goes back to the models once its record is fixed. A person's verdict is never changed by either rule.

Non-supply keywords such as "acquisition", "partnership", or "collaboration" only disqualify a relationship when they appear in the relationship label itself; product names and verbatim filing excerpts are screened only for explicit non-supply phrases, so a "Collaboration software" product or "we acquired components from" excerpt is not rejected automatically.
- `reviewed_at`

Edges are unique by source, target, and dependency type.

Published relationship payloads also include `relationship_key`, a stable supplier/customer/type key used by the browser to count unique links across database rebuilds. Do not rely on SQLite `edge_id` values for long-term trend tracking because IDs can change after a rebuild.

## Troubleshooting

`ConnectionRefusedError` from Ollama:
Start Ollama with `ollama serve` and make sure the configured model is available.

Dashboard shows no companies:
Run `python3 backend/db_health.py --require-nodes` first. If it reports a missing, empty, unreadable, or unseeded database, run `python3 backend/database.py`, `python3 backend/seed_db.py`, then `python3 backend/update_metrics.py`. The broad screener prefers nodes with market cap and current price. Approved relationship endpoints without fresh market data are restored by `repair_dashboard_from_decisions.py` under `Linked Companies`.

Dashboard shows no Supply Chain X-Ray relationships:
Run `seed_edges.py` for starter edges or `auto_discover_edges.py` for LLM-assisted discovery, review/apply the discovered edges, then run `export.py`, `repair_dashboard_from_decisions.py`, and `validate_dashboard_data.py`.

Supply Links decreased after a daily run:
Check `data/edge_review_decisions.json` and the workflow logs. Approved links should accumulate, but rejected/pending edges are intentionally hidden. If the count drops unexpectedly, run `python3 backend/repair_dashboard_from_decisions.py` and `python3 backend/validate_dashboard_data.py`; the pipeline now runs both automatically after every export.

Database is locked:
The local SQLite database now waits briefly for a competing reader or writer to finish. Avoid running two ingestion, audit, or rebuild commands against the same database at once. When the repository is opened through a `\\wsl.localhost` path, run database commands from WSL rather than using a Windows Python interpreter against the network share; SQLite locking is not reliable across that boundary.

Alpaca authentication fails:
Check `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, or `~/.ssh/alpaca_paper_keys`.

Git refuses to run on the WSL path:
Add the repository as a safe directory from the environment where you run Git, or run Git directly inside WSL.

## Security Notes

- Keep API keys out of source files and generated artifacts.
- Treat LLM and scraped data as untrusted input.
- The dashboard renders dynamic JSON as text to avoid script injection from company names, sectors, or dependency labels.
- `backend/supply_chain.db` is local runtime data and is ignored for future commits.

## License

MIT. See `LICENSE`.
