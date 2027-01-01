import json
import math
import os
import time
import re
import argparse
from datetime import datetime, timedelta, timezone
import wikipedia
import warnings
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from thefuzz import fuzz

from database import SessionLocal
from models import Node, Edge
from parser import extract_dependencies
from yahooquery import search as yq_search
from sec_sources import get_sec_exhibit_supply_chain_text, get_sec_supply_chain_text, latest_annual_filing
from additional_sources import get_additional_supply_chain_text, yahoo_headlines
from customer_concentration import SUPPLIER_TITLE_MARKER, KnownNames, describe_share, extract_disclosures, filer_documented_direction
from supplier_dependence import (
    NameIndex,
    company_key,
    extract_supplier_dependencies,
    is_non_common_security,
    normalize,
    same_company,
    without_legal_suffix,
)
from evidence_quality import (
    GENERIC_NAME_WORDS,
    has_non_supply_relationship,
    mentions_company,
    has_usable_evidence,
    is_customer_role_label,
    is_role_label,
    is_supplier_role_label,
)
from private_companies import PRIVATE_ENTITY_TYPE, is_private, node_aliases

# --- CONFIGURATION ---
wikipedia.set_user_agent("HephaestusTerminal/1.0 (research@saqibdesktop.local)")
warnings.filterwarnings("ignore", category=UserWarning, module='wikipedia')
USE_SEC_SOURCE = os.environ.get("HEPHAESTUS_USE_SEC_SOURCE", "1") != "0"
USE_SEC_EXHIBITS = os.environ.get("HEPHAESTUS_USE_SEC_EXHIBITS", "1") != "0"
USE_ADDITIONAL_SOURCES = os.environ.get("HEPHAESTUS_USE_ADDITIONAL_SOURCES", "1") != "0"
# Deterministic extraction of "customers >= 10% of revenue" disclosures from annual reports.
USE_CUSTOMER_CONCENTRATION = os.environ.get("HEPHAESTUS_USE_CUSTOMER_CONCENTRATION", "1") != "0"
CONCENTRATION_CONFIDENCE = 0.9
# The same annual filing also names the filer's own critical suppliers ("We rely on TSMC
# for all wafers"); see supplier_dependence.py.
USE_SUPPLIER_STATEMENTS = os.environ.get("HEPHAESTUS_USE_SUPPLIER_STATEMENTS", "1") != "0"
SUPPLIER_STATEMENT_CONFIDENCE = 0.85
CONTEXT_MAX_CHARS = int(os.environ.get("HEPHAESTUS_CONTEXT_MAX_CHARS", "15000"))
YAHOO_NEWS_MAX_FAILURES = int(os.environ.get("HEPHAESTUS_YAHOO_NEWS_MAX_FAILURES", "3"))
# Wall-clock budget for the discovery loop (0 = unlimited). The scheduled job has
# a fixed timeout, and a queue that does not fit in it starves the review, export,
# and publish steps that follow: nothing reaches the site at all.
DISCOVERY_MAX_SECONDS = float(os.environ.get("HEPHAESTUS_DISCOVERY_MAX_SECONDS", "0"))
# Machine-readable run summary, published to the site by write_status.py.
DISCOVERY_SUMMARY_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reports", "discovery_summary.json")


def write_discovery_summary(summary, path=DISCOVERY_SUMMARY_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2, sort_keys=True)


# A company whose sources yielded nothing stays edgeless, and without a cooldown it
# would be researched again every single day while the rest of the queue waits.
RESEARCH_COOLDOWN_DAYS = float(os.environ.get("HEPHAESTUS_RESEARCH_COOLDOWN_DAYS", "30"))
# Customer-concentration disclosures and supplier statements come from the annual filing
# and need no GPU, so they are swept over the whole universe independently of the LLM queue.
CONCENTRATION_SWEEP_LIMIT = int(os.environ.get("HEPHAESTUS_CONCENTRATION_SWEEP_LIMIT", "0"))
CONCENTRATION_SWEEP_MAX_SECONDS = float(os.environ.get("HEPHAESTUS_CONCENTRATION_SWEEP_MAX_SECONDS", "900"))
CONCENTRATION_RECHECK_DAYS = float(os.environ.get("HEPHAESTUS_CONCENTRATION_RECHECK_DAYS", "120"))
# A filing read before this moment was read by older rules (2026-10-08: no supplier statements;
# 2026-10-23: no private companies, which the readers could not name), so it is due again once,
# largest companies first, whatever its recheck interval says. A later registry change makes
# filings due again by itself (see registry_updated_at); this marker covers the filings read
# before the readers knew the registry at all, whenever the registry itself was seeded.
SWEEP_RULES_UPDATED = datetime.fromisoformat(
    os.environ.get("HEPHAESTUS_SWEEP_RULES_UPDATED", "2026-10-23T00:00:00+00:00")
)
# Discovery starts at $250M: it had researched the whole $1B+ universe within its
# cooldown by Sep 13, and below ~$100M the tail is mostly shells with thin filings. The
# filing sweep has no floor. It is cheap (one document, no model), a small company is
# where one customer is most often a large share of revenue, and a small company's own
# filing is often the only public record of who supplies it.
DISCOVERY_MIN_MARKET_CAP = float(os.environ.get("HEPHAESTUS_MIN_MARKET_CAP", "250000000"))
SWEEP_MIN_MARKET_CAP = float(os.environ.get("HEPHAESTUS_SWEEP_MIN_MARKET_CAP", "0"))
IGNORED_SECTORS = ["Financial Services", "Real Estate", "Financial", "Asset Management", "Insurance", "Banks", "Shell Companies"]
# A company without a stock listing (OpenAI, Anthropic, Stripe) is a node too, so the filing readers
# can link it where a public filer names it. It has no CIK and no annual report of its own, so it is
# never a filer or a subject of LLM research; it is only a counterparty.
def not_private():
    return or_(Node.entity_type.is_(None), Node.entity_type != PRIVATE_ENTITY_TYPE)


# A warrant, a preferred line or a right has no annual report of its own: the sweep read
# its parent's again and linked the parent's suppliers to it (see is_non_common_security).
NON_COMMON_NAME_PATTERNS = ("% warrant%", "%preferred%", "% rights", "% rights %", "%notes due%", "%subordinated%", "%cumulative%")


def is_common_security():
    return or_(Node.name.is_(None), and_(*[~Node.name.ilike(pattern) for pattern in NON_COMMON_NAME_PATTERNS]))


def not_in_ignored_sector():
    """SQL's NOT IN is NULL for a NULL sector, which silently excluded such companies."""
    return or_(Node.sector.is_(None), ~Node.sector.in_(IGNORED_SECTORS))


def utc_now():
    return datetime.now(timezone.utc)


def is_due(checked_at, every_days, now=None):
    """True when a timestamp is missing or older than the interval (0 = always due)."""
    if not every_days or every_days <= 0 or checked_at is None:
        return True
    now = now or utc_now()
    if checked_at.tzinfo is None:
        checked_at = checked_at.replace(tzinfo=timezone.utc)
    return checked_at < now - timedelta(days=every_days)


def as_utc(moment):
    """SQLite hands back naive datetimes; they are UTC."""
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def registry_updated_at(session):
    """When the private-company registry last changed: the newest `last_updated` of a private node.

    Seeding writes a private node only when its registry values change, so this moves only when a
    company is added or edited. A filing read before it could not have named that company.
    """
    return as_utc(session.query(func.max(Node.last_updated)).filter(Node.entity_type == PRIVATE_ENTITY_TYPE).scalar())


def concentration_recheck_cutoff(now=None, registry_updated=None):
    """Filings read before this are due again: the recheck interval, a rules update, or a registry change."""
    now = now or utc_now()
    cutoff = now - timedelta(days=CONCENTRATION_RECHECK_DAYS)
    if SWEEP_RULES_UPDATED <= now:
        cutoff = max(cutoff, SWEEP_RULES_UPDATED)
    if registry_updated is not None:
        cutoff = max(cutoff, min(as_utc(registry_updated), now))
    return cutoff


def filing_due(checked_at, now=None, registry_updated=None):
    if checked_at is None:
        return True
    return as_utc(checked_at) < concentration_recheck_cutoff(now, registry_updated)


def budget_exhausted(started, max_seconds, now=None):
    """True once the discovery loop has used its wall-clock budget."""
    if not max_seconds or max_seconds <= 0:
        return False
    now = time.monotonic() if now is None else now
    return (now - started) >= max_seconds
# Wikipedia is the lowest-quality source; without its own budget it could consume the
# whole context window and push the SEC filing text out entirely.
WIKI_MAX_CHARS = int(os.environ.get("HEPHAESTUS_WIKI_MAX_CHARS", "4000"))
# A ticker supplied by the model is only trusted when it names the same company.
NAME_MATCH_MIN_SCORE = 60
# An excerpt must quote the collected source text (allowing minor rewording).
EXCERPT_MATCH_MIN_SCORE = 85

def clean_company_name(name):
    """Aggressively strips Wall Street jargon, ADRs, and geographic tags."""
    name = re.sub(r'\(.*?\)', '', name)
    name = re.sub(
        r'(American Depositary|Sponsored ADR|Unsponsored ADR|ADR|Representing|Each representing).*',
        '',
        name,
        flags=re.IGNORECASE,
    )

    stopwords = [
        r'\bInc\.?(?=\s|,|$)', r'\bCorp\.?(?=\s|,|$)', r'\bCorporation\b', r'\bCompany\b',
        r'\bLLC\b', r'\bPlc\b', r'\bPBC\b', r'\bLtd\.?(?=\s|,|$)', r'\bCommon Stock\b',
        r'\bClass A\b', r'\bClass B\b', r'\bOrdinary Shares\b', r'\bTrust\b',
        r'\bHoldings\b', r'\bHolding\b', r'\bGroup\b', r'\bS A\b', r'\bAG\b'
    ]
    clean_name = name
    for word in stopwords:
        clean_name = re.sub(word, '', clean_name, flags=re.IGNORECASE)

    clean_name = clean_name.replace(',', '')
    clean_name = re.sub(r'\s+', ' ', clean_name)
    clean_name = re.sub(r'^the\s+', '', clean_name, flags=re.IGNORECASE)
    # A stopword can leave a dangling connective ("Deere & Company" -> "Deere &").
    clean_name = re.sub(r'[\s&\-]+$', '', clean_name)
    return clean_name.strip()

def is_reversed_role_dependency(dependency_type):
    """Detect bare role labels ("Customer", "Major Buyer") that usually mean the LLM emitted customer -> supplier.

    Descriptive labels that merely contain a role word, such as "Customer Support
    Outsourcing" or "End-User Hardware", name a real service and keep their direction.
    """
    return is_role_label(dependency_type)

def is_non_supply_dependency(dependency_type=None, product=None, evidence=None):
    """Non-supply words are matched against the relationship label only.

    Products and verbatim filing excerpts only trigger on explicit phrases, because
    words like "acquired", "competition" or "partnership" are ordinary in 10-K prose
    that describes genuine supply relationships.
    """
    return has_non_supply_relationship(dependency_type, product, evidence)


def normalized_text(value):
    return " ".join(str(value or "").lower().split())


def excerpt_supported_by_source(excerpt, source_text):
    """The published guarantee is that AI evidence quotes the collected source text."""
    needle = normalized_text(excerpt)
    haystack = normalized_text(source_text)
    if not needle or not haystack:
        return False
    if needle in haystack:
        return True
    return fuzz.partial_ratio(needle, haystack) >= EXCERPT_MATCH_MIN_SCORE


SOURCE_HEADER_URL_PATTERN = re.compile(r"^SOURCE:.*?(https?://[^\s()]+)", re.MULTILINE)


def collector_source_urls(source_text):
    """URLs that appear in our own SOURCE header lines, not in scraped page bodies."""
    return set(SOURCE_HEADER_URL_PATTERN.findall(str(source_text or "")))


def verified_source_url(url, source_text):
    """Only keep a provenance URL that one of our collectors actually emitted.

    Scraped pages can contain text shaped like a SOURCE header; a URL the model did
    not copy from our own headers would otherwise be published as trusted provenance.
    """
    url = str(url or "").strip().rstrip(".,;)")
    if url.startswith(("http://", "https://")) and url in collector_source_urls(source_text):
        return url
    return None


DEFAULT_SOURCE_TITLE = "AI Multi-Source Research"


def collector_source_title(url, source_text):
    """Human-readable citation for a verified URL, taken from our own SOURCE header.

    "SOURCE: SEC EDGAR (10-K filed 2025-10-31, https://…)" becomes
    "SEC EDGAR (10-K filed 2025-10-31)".
    """
    if not url:
        return DEFAULT_SOURCE_TITLE
    for line in str(source_text or "").splitlines():
        if not line.startswith("SOURCE:") or url not in line:
            continue
        title = line[len("SOURCE:"):].strip()
        title = re.sub(r"[;,]?\s*" + re.escape(url), "", title)
        title = re.sub(r"\(\s*\)", "", title)
        title = " ".join(title.split()).strip(" ;,")
        return title or DEFAULT_SOURCE_TITLE
    return DEFAULT_SOURCE_TITLE


def has_invalid_dependency_label(value):
    return str(value or "").strip().lower() in {"news", "unknown"}


def is_speculative_dependency(*labels):
    label_text = " ".join(str(label or "") for label in labels).strip().lower()
    speculative_markers = [
        "likely",
        "might",
        "may be",
        "not explicitly stated",
        "no evidence",
        "suggesting",
        "would be",
        "would use",
        "not found in source text",
    ]
    return any(marker in label_text for marker in speculative_markers)

def normalize_dependency(dep):
    """Keep edge direction as supplier/provider -> customer/receiver.

    A customer-side role label ("Customer") almost always means the model emitted
    customer -> supplier, so the endpoints are swapped. A supplier-side role label
    ("Supplier", "Service Provider") is wrong in either direction about as often,
    so the direction is left for the reviewer; only the useless label is replaced.
    """
    dep = dict(dep)
    dependency_type = dep.get("dependency_type")
    if is_customer_role_label(dependency_type):
        dep["source_company"], dep["target_company"] = dep.get("target_company"), dep.get("source_company")
        dep["source_ticker"], dep["target_ticker"] = dep.get("target_ticker"), dep.get("source_ticker")
        dep["dependency_type"] = "Supply Relationship"
    elif is_supplier_role_label(dependency_type):
        dep["dependency_type"] = "Supply Relationship"
    return dep

def known_company_names(session):
    """Display name -> cleaned name for every company a filing may name, for the filing readers.

    Listed companies and private ones alike (a private node has a ticker too: its registry id), the
    private ones carrying their registry aliases. This is the one place the readers' name list is
    built, for discovery, the nightly re-read of stored sentences and the audit, so they cannot
    disagree about what a sentence names.
    """
    names, aliases, private = {}, {}, set()
    for name, in session.query(Node.name).filter(Node.ticker.is_not(None)).all():
        cleaned = clean_company_name(str(name or ""))
        if cleaned:
            names[name] = cleaned
    for node in session.query(Node).filter(Node.ticker.is_not(None), Node.entity_type == PRIVATE_ENTITY_TYPE).all():
        if node.name not in names:
            continue
        private.add(node.name)
        extra = node_aliases(node)
        if extra:
            aliases[node.name] = tuple(dict.fromkeys([*extra, *(clean_company_name(alias) for alias in extra)]))
    return KnownNames(names, aliases=aliases, private=private)


def known_company_caps(session):
    """Display name -> market cap: a short all-caps name ("AT&T", "IQVIA") counts only for a
    company big enough to own the acronym ("CSP" and "IDT" are also a process and a private firm).
    A private company has no market cap (0 here) and is not judged by one: see NameIndex."""
    return {name: cap or 0 for name, cap in session.query(Node.name, Node.market_cap).filter(Node.ticker.is_not(None)).all()}


def build_supplier_index(session, known_names=None):
    """The supplier reader's name index. Discovery, the nightly re-read of stored statements and the
    audit all call this, so a statement that survives one survives all three."""
    return NameIndex(known_names if known_names is not None else known_company_names(session), known_company_caps(session))


def discover_customer_concentration(session, company, known_names, supplier_index=None):
    """Create pending edges from what the filer's own annual report says.

    Two kinds of statement, both fixing the direction: 10% customer disclosures (the
    filer is the supplier and the named customer the receiver, with the disclosed share
    of revenue stored on the edge), and, when `supplier_index` is given, the suppliers
    the filer says it depends on (the filer is the customer).
    """
    if not USE_CUSTOMER_CONCENTRATION:
        return 0
    if is_private(company):
        return 0  # no CIK, no annual report; and writing the row would move the registry's timestamp
    if is_non_common_security(company.name):
        company.concentration_checked_at = utc_now()  # no annual report of its own
        return 0
    try:
        filing, text = latest_annual_filing(company.ticker)
    except Exception as exc:
        print(f"  [-] Customer concentration source unavailable for {company.ticker}: {exc}")
        return 0
    if filing and not text:
        # The filing exists but its document could not be read (a 403 burst, a timeout).
        # Leaving the stamp unset keeps the company in the queue instead of silencing
        # it for the whole recheck interval.
        print(f"  [-] Customer concentration document unreadable for {company.ticker}; will retry.")
        return 0
    # Stamped once the lookup completed, including "no annual filing on file", so such a
    # company stops occupying a sweep slot on every run.
    company.concentration_checked_at = utc_now()
    if not filing:
        return 0

    created = 0
    filer_aliases = (company.name, clean_company_name(company.name or ""), company.ticker)
    label = f"{filing['form']} filed {filing.get('filing_date') or 'unknown date'}"
    for disclosure in extract_disclosures(text, known_names, filer_aliases):
        customer = resolve_counterparty(session, None, disclosure.customer_name)
        if not customer or customer.id == company.id or (not is_private(customer) and is_non_common_security(customer.name)):
            continue
        dep = {
            "dependency_type": "Revenue Concentration",
            "product": describe_share(disclosure.share_pct, company.ticker),
            "confidence_score": CONCENTRATION_CONFIDENCE,
            "evidence_excerpt": f"{clean_company_name(company.name or '')} ({company.ticker}) {label}: {disclosure.sentence}",
            "evidence_source_url": filing["url"],
            "evidence_source_title": f"SEC EDGAR ({label}; customer-concentration disclosure)",
            "revenue_share": disclosure.share_pct,
        }
        edge, was_created = upsert_pending_edge(session, company, customer, dep)
        if disclosure.share_pct is not None and (edge.revenue_share is None or edge.revenue_share < disclosure.share_pct):
            edge.revenue_share = disclosure.share_pct
        if was_created:
            created += 1
            print(f"  [+] CUSTOMER CONCENTRATION: {company.ticker} -> {customer.ticker} ({dep['product']})")
    if supplier_index is not None and USE_SUPPLIER_STATEMENTS:
        created += discover_supplier_statements(session, company, filing, text, supplier_index)
    return created


def node_named(session, display_name):
    """The company a NameIndex match stands for (its exact display name, listed or private)."""
    node = session.query(Node).filter(Node.name == display_name, Node.ticker.is_not(None)).first()
    return node or resolve_counterparty(session, None, display_name)


def company_node_ids(session, node):
    """Ids of every listing of this company: GOOG and GOOGL, a stock and its warrants.

    A private company is never grouped with a listed one that happens to share its cleaned name.
    """
    groups = session.info.get("company_groups")
    if groups is None:
        groups = {}
        for node_id, name, entity_type in session.query(Node.id, Node.name, Node.entity_type).filter(Node.ticker.is_not(None)).all():
            groups.setdefault((company_key(name), entity_type == PRIVATE_ENTITY_TYPE), set()).add(node_id)
        session.info["company_groups"] = groups
    return groups.get((company_key(node.name), is_private(node))) or {node.id}


def is_human_verdict(edge):
    return str(edge.review_note or "").startswith("Human review")


def is_live(edge):
    """On the site: only an approved link is. A curated seed still waiting for a person (NVIDIA's
    TSMC and Micron seeds were held for want of an excerpt) is not, and must not block the
    filing's own statement."""
    return edge.review_status == "approved"


SUPERSEDED_NOTE = "Automated cleanup: superseded by the filer's own statement"


def supplier_link_state(session, supplier, customer):
    """What a new supplier statement should do about this pair: (state, weaker edges).

    "known": the pair is already published (under any label, from either listing of
    either company) or a person decided it, so the statement adds nothing. Otherwise
    "new", with the waiting links of the pair whose evidence the filing's own sentence
    replaces: a Wikipedia line saying "Nvidia is a customer of TSMC" no longer blocks
    the 10-K that says "we utilize foundries such as TSMC".
    """
    supplier_ids, customer_ids = company_node_ids(session, supplier), company_node_ids(session, customer)
    same = session.query(Edge).filter(Edge.source_id.in_(supplier_ids), Edge.target_id.in_(customer_ids)).all()
    if any(is_live(edge) or is_human_verdict(edge) for edge in same):
        return "known", []
    opposite = session.query(Edge).filter(Edge.source_id.in_(customer_ids), Edge.target_id.in_(supplier_ids)).all()
    if any(edge.review_status == "approved" and is_human_verdict(edge) for edge in opposite):
        return "known", []
    # Curated seeds and filing-backed links are not replaced.
    weaker = [
        edge for edge in same
        if edge.review_status in ("pending", "rejected")
        and not filer_documented_direction(edge)
        and "Manual" not in f"{edge.source_url or ''} {edge.source_title or ''}"
    ]
    return "new", weaker


def discover_supplier_statements(session, company, filing, text, supplier_index):
    """Pending supplier -> filer edges from the suppliers the filer says it depends on."""
    created = 0
    filer_aliases = (company.name, clean_company_name(company.name or ""), company.ticker)
    label = f"{filing['form']} filed {filing.get('filing_date') or 'unknown date'}"
    for statement in extract_supplier_dependencies(text, supplier_index, filer_aliases):
        supplier = node_named(session, statement.supplier_name)
        if (
            not supplier
            or supplier.id == company.id
            or same_company(supplier.name, company.name)
            or (not is_private(supplier) and is_non_common_security(supplier.name))
        ):
            continue
        state, weaker = supplier_link_state(session, supplier, company)
        if state == "known":
            continue
        if not mentions_company(statement.sentence, supplier):
            # The review step must see the supplier named too, or it holds the link for a
            # person: "Embraer" is not a strong alias of "Embraer S.A. American
            # Depositary Shares (Each representing Four Common Shares)".
            continue
        dep = {
            "dependency_type": statement.dependency_type,
            "product": f"Supplier named in {company.ticker}'s {filing['form']}",
            "confidence_score": SUPPLIER_STATEMENT_CONFIDENCE,
            "evidence_excerpt": f"{clean_company_name(company.name or '')} ({company.ticker}) {label}: {statement.sentence}",
            "evidence_source_url": filing["url"],
            "evidence_source_title": f"SEC EDGAR ({label}; {SUPPLIER_TITLE_MARKER})",
        }
        if judged_on_evidence(session, supplier, company, dep) is not None:
            continue  # this sentence was judged already: nothing to queue or to supersede
        same_label = next(
            (edge for edge in weaker
             if edge.dependency_type == dep["dependency_type"] and edge.source_id == supplier.id and edge.target_id == company.id
             and not is_human_verdict(edge)),
            None,
        )
        if same_label is not None:
            # One edge per pair and label: the filing's sentence replaces the weaker evidence
            # and the panel reviews the link again.
            edge, was_created = same_label, False
            edge.evidence_excerpt, edge.source_url, edge.source_title = dep["evidence_excerpt"], dep["evidence_source_url"], dep["evidence_source_title"]
            edge.product, edge.confidence_score = dep["product"], SUPPLIER_STATEMENT_CONFIDENCE
            edge.review_status, edge.review_note, edge.reviewed_at = "pending", None, None
            print(f"  [~] SUPPLIER STATEMENT replaces weaker evidence: {supplier.ticker} -> {company.ticker} ({statement.dependency_type})")
        else:
            edge, was_created = upsert_pending_edge(session, supplier, company, dep)
        session.flush()  # the next statement must see this edge, and the superseded ones need its id
        for old in weaker:
            if old is not edge and old.review_status == "pending" and not is_human_verdict(old):
                old.review_status = "rejected"
                old.review_note = f"{SUPERSEDED_NOTE} (edge #{edge.id}, {label})."
                old.reviewed_at = utc_now()
        if was_created:
            created += 1
            print(f"  [+] SUPPLIER STATEMENT: {supplier.ticker} -> {company.ticker} ({statement.dependency_type})")
    return created


def sweep_customer_concentration(
    session, known_names, limit=CONCENTRATION_SWEEP_LIMIT, max_seconds=CONCENTRATION_SWEEP_MAX_SECONDS, supplier_index=None
):
    """Read the annual filings of the largest companies not read recently (or since a rules update).

    A private company has no annual report, so it is never read; but a filing read before the
    private-company registry last changed could not have named the new company, so the registry's
    newest change makes every filing due again, a day's limit at a time, largest first.
    """
    if limit <= 0 or not known_names:
        return {"checked": 0, "created": 0}
    query = session.query(Node).filter(Node.ticker.is_not(None), not_private(), not_in_ignored_sector(), is_common_security())
    if SWEEP_MIN_MARKET_CAP > 0:
        query = query.filter(Node.market_cap > SWEEP_MIN_MARKET_CAP)
    cutoff = concentration_recheck_cutoff(registry_updated=registry_updated_at(session))
    companies = (
        query.filter(or_(Node.concentration_checked_at.is_(None), Node.concentration_checked_at < cutoff))
        .order_by(Node.market_cap.desc())
        .limit(limit)
        .all()
    )
    started = time.monotonic()
    checked = created = 0
    for company in companies:
        if budget_exhausted(started, max_seconds):
            break
        created += discover_customer_concentration(session, company, known_names, supplier_index)
        checked += 1
        session.commit()
    print(f"Filing sweep: {checked} filing(s) checked, {created} edge(s) created, {time.monotonic() - started:.0f}s elapsed.")
    return {"checked": checked, "created": created}


def loosely_mentions_company(text, node):
    """Does the excerpt name the company by any reasonable handle?

    The review step's strong-alias test (full cleaned name, its first two words, a
    ticker of three or more letters) is right for approving, but too strict for
    deciding what never reaches review: "GE supplies engines", "Ford buys batteries"
    and "Micron ships DRAM" name the company perfectly well. Here a ticker of two or
    more letters, or a distinctive first word, also counts; the review step still
    applies the strict test before anything is published.
    """
    if mentions_company(text, node):
        return True
    lowered = " ".join(str(text or "").lower().split())
    handles = []
    ticker = str(getattr(node, "ticker", "") or "").strip().lower()
    if len(ticker) >= 2:
        handles.append(ticker)
    cleaned = clean_company_name(str(getattr(node, "name", "") or "")).lower()
    words = re.findall(r"[a-z0-9&']+", cleaned)
    if words and len(words[0]) >= 4 and words[0] not in GENERIC_NAME_WORDS:
        handles.append(words[0])
    return any(re.search(r"(?<![a-z0-9])" + re.escape(handle) + r"(?![a-z0-9])", lowered) for handle in handles)


def discovery_hold_reason(session, source_node, target_node, excerpt):
    """Why this edge should not be created at all.

    Only clear junk is dropped here: an excerpt naming neither company by any handle,
    or a relationship whose opposite direction a human already approved. Anything
    ambiguous is created and left to the review step, which holds it for a human.
    """
    if not (loosely_mentions_company(excerpt, source_node) and loosely_mentions_company(excerpt, target_node)):
        return "excerpt does not name both companies"
    mirror = (
        session.query(Edge)
        .filter(Edge.source_id == target_node.id, Edge.target_id == source_node.id, Edge.review_status == "approved")
        .first()
    )
    if mirror:
        return f"opposite direction already approved as edge #{mirror.id}"
    return None


# Words, whole numbers ("1.5" stays apart from "5") and the units beside them.
EVIDENCE_TOKEN = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d]+|[%$]")


def evidence_words(excerpt):
    """An excerpt as its words and numbers; case, punctuation and spacing are not evidence."""
    return " ".join(EVIDENCE_TOKEN.findall(str(excerpt or "").casefold()))


def judged_on_evidence(session, source_node, target_node, dep):
    """The approved or rejected row of this pair whose verdict already covers the proposal, or None.

    An edge is unique per label, but the label is the model's wording (and the review panel
    rewrites it), so a sentence already judged came back as a new row and was reviewed again,
    even after a person had rejected it. A proposal adds nothing when its excerpt is a run of
    words inside a judged one. A different or longer excerpt, the other direction, and a
    revenue share the judged row does not carry are new; a waiting row is no verdict.
    """
    words = evidence_words(dep.get('evidence_excerpt'))
    if not words:
        return None
    share = dep.get('revenue_share')
    judged = session.query(Edge).filter(
        Edge.source_id == source_node.id,
        Edge.target_id == target_node.id,
        Edge.review_status.in_(("approved", "rejected")),
    ).order_by(Edge.id).all()
    return next(
        (edge for edge in judged
         if (share is None or share == edge.revenue_share)
         and f" {words} " in f" {evidence_words(edge.evidence_excerpt)} "),
        None,
    )


def upsert_pending_edge(session, source_node, target_node, dep):
    """(edge, created). Not created: the pair has this label, or a verdict on this evidence already."""
    dep_type = dep.get('dependency_type') or 'Supply Link'
    try:
        conf = float(dep.get('confidence_score', 0.8))
    except (TypeError, ValueError):
        conf = 0.0
    if conf > 1:
        conf = conf / 100.0 if conf > 10 else conf / 10.0
    conf = max(0.0, min(1.0, conf))
    evidence_source_url = str(dep.get('evidence_source_url') or '').strip()
    has_citation = evidence_source_url.startswith(('http://', 'https://'))
    if not has_citation:
        evidence_source_url = DEFAULT_SOURCE_TITLE
    source_title = str(dep.get('evidence_source_title') or '').strip() if has_citation else ''
    source_title = source_title or DEFAULT_SOURCE_TITLE

    existing = session.query(Edge).filter(
        Edge.source_id == source_node.id,
        Edge.target_id == target_node.id,
        Edge.dependency_type == dep_type
    ).first()

    if existing:
        if dep.get('product') and not existing.product:
            existing.product = dep.get('product')
        if dep.get('evidence_excerpt') and not existing.evidence_excerpt:
            existing.evidence_excerpt = dep.get('evidence_excerpt')
        existing.confidence_score = max(existing.confidence_score or 0, conf)
        if not existing.source_url or (existing.source_url == DEFAULT_SOURCE_TITLE and has_citation):
            # A real citation always upgrades an uncited edge.
            existing.source_url = evidence_source_url
            existing.source_title = source_title
        elif not existing.source_title:
            existing.source_title = DEFAULT_SOURCE_TITLE
        return existing, False

    judged = judged_on_evidence(session, source_node, target_node, dep)
    if judged is not None:
        return judged, False  # unchanged: its verdict stands

    new_edge = Edge(
        source_id=source_node.id,
        target_id=target_node.id,
        dependency_type=dep_type,
        product=dep.get('product'),
        confidence_score=conf,
        source_url=evidence_source_url,
        source_title=source_title,
        evidence_excerpt=dep.get('evidence_excerpt'),
        revenue_share=dep.get('revenue_share'),
        review_status="pending"
    )
    try:
        with session.begin_nested():
            session.add(new_edge)
            session.flush()
        return new_edge, True
    except IntegrityError:
        existing = session.query(Edge).filter(
            Edge.source_id == source_node.id,
            Edge.target_id == target_node.id,
            Edge.dependency_type == dep_type
        ).first()
        if existing:
            return existing, False
        raise

# Common trade names that share no words with the listed company name.
KNOWN_NAME_ALIASES = {
    "tsmc": {"TSM"},
    "google": {"GOOG", "GOOGL"},
    "facebook": {"META"},
    "foxconn": {"HNHPF", "HNHAF"},
    "3m": {"MMM"},
}

# Capitals a text uses for one company or body that are another company's ticker, mapped to
# the ticker of the one meant (None: not listed here). The ticker NXP is a Nuveen bond
# fund; BYD, CATL, GIC and SAIL are companies not listed here under that name; CIA, NASA
# and NATO are not companies; LINE is the messaging app, not Lineage.
NAMES_THAT_ARE_ANOTHERS_TICKER = {
    "NXP": "NXPI",
    "BYD": None, "CATL": None, "CIA": None, "GIC": None, "LINE": None, "NASA": None, "NATO": None, "SAIL": None,
}


def only_spells_the_ticker(node, company_name):
    """True when nothing but the ticker ties this name to the company, and that is not enough.

    "IBM", "AMD" and "ACMR" are capitals, as tickers are, and "Arm" is how Arm Holdings'
    own name starts. "Line", "Ramp" and "Self" are names that happen to spell the tickers
    of Lineage, LiveRamp and Global Self Storage.
    """
    if is_private(node):  # a private company's "ticker" is its registry id
        return False
    word = clean_company_name(str(company_name))
    if word.upper() != str(node.ticker or "").upper():
        return False
    first = re.sub(r"^the\s+", "", str(node.name or "").strip(), flags=re.IGNORECASE)
    if re.split(r"[^A-Za-z0-9&]", first)[0].lower() == word.lower():
        return False  # the company's own name starts with it ("Arm Holdings", "JD.com")
    return not word.isupper() or word in NAMES_THAT_ARE_ANOTHERS_TICKER


def name_consistent(node, company_name):
    """Reject a ticker match whose company name clearly names a different business.

    Accepts a fuzzy name match, a known trade-name alias, or an all-caps acronym that
    matches the company's initials (TSMC, IBM, AMD). Anything else - including
    "Apple Inc." paired with Microsoft's ticker, or a word that only spells a ticker
    (see only_spells_the_ticker) - is rejected.
    """
    if not node or not company_name:
        return True
    raw = str(company_name).strip()
    expected = clean_company_name(raw).lower().strip()
    actual = clean_company_name(str(node.name or "")).lower().strip()
    if not expected or not actual:
        return True
    if only_spells_the_ticker(node, raw):
        return False
    if fuzz.token_set_ratio(expected, actual) >= NAME_MATCH_MIN_SCORE:
        return True
    ticker = str(node.ticker or "").upper()
    if ticker in KNOWN_NAME_ALIASES.get(expected, set()):
        return True
    if raw.isupper() and 2 <= len(raw) <= 6:
        if raw == ticker:
            return True
        initials = "".join(word[0] for word in re.findall(r"[A-Za-z]+", str(node.name or ""))).lower()
        return raw.lower() in initials
    return False


TRAILING_TICKER = re.compile(r"^(.*\S)\s*\(([A-Z][A-Z0-9.\-]{0,9})\)\s*$")


def split_trailing_ticker(company_name):
    """ "TD SYNNEX Corporation (SNX)" -> ("TD SYNNEX Corporation", "SNX").

    The extraction prompt names the researched company as "{name} ({ticker})" and the
    model echoes it verbatim; no stored name contains "(SNX)", so the company being
    researched failed to resolve and about half of all extractions were thrown away.
    """
    match = TRAILING_TICKER.match(str(company_name or "").strip())
    if not match:
        return company_name, None
    return match.group(1), match.group(2)


def exact_private_node(session, company_name):
    """The private company this name spells exactly (its name or a registry alias), or None.

    Exact means every word equal, ignoring case, punctuation and a legal form ("OpenAI, Inc." is
    OpenAI); nothing fuzzy, so a public company never turns into a private one or the reverse. A
    name a listed company also carries belongs to the listed company and resolves nowhere here.
    """
    key = without_legal_suffix(tuple(normalize(company_name).split()))
    if not key:
        return None
    matches = []
    for node in session.query(Node).filter(Node.entity_type == PRIVATE_ENTITY_TYPE).all():
        spellings = [node.name, clean_company_name(node.name or ""), *node_aliases(node)]
        if any(key == without_legal_suffix(tuple(normalize(spelling).split())) for spelling in spellings):
            matches.append(node)
    if len(matches) != 1:
        return None
    listed = session.query(Node).filter(not_private(), Node.name.ilike(f"{key[0]}%")).all()
    if any(without_legal_suffix(tuple(normalize(clean_company_name(node.name or "")).split())) == key for node in listed):
        return None
    return matches[0]


def resolve_counterparty(session, ticker, company_name):
    """Resolve a model-supplied (ticker, name) pair without trusting a hallucinated ticker."""
    company_name, suffix_ticker = split_trailing_ticker(company_name)
    private = exact_private_node(session, company_name) if company_name else None
    if private is not None:
        return private  # an exact name outranks any ticker the model attached to it
    ticker = ticker or suffix_ticker
    if ticker:
        node = EntityResolver.resolve_ticker(session, ticker)
        if node and name_consistent(node, company_name):
            return node
        if node:
            print(f"  [!] Ticker {ticker} names {node.name}, not '{company_name}'; resolving by name instead.")
    if company_name:
        node = EntityResolver.resolve(session, company_name)
        if node and name_consistent(node, company_name):
            return node
    return None


class EntityResolver:
    """Dynamic Resolution Engine with Yahoo Finance API Fallback."""
    @staticmethod
    def resolve_ticker(session, ticker):
        ticker = str(ticker or "").strip().upper()
        if len(ticker) < 1:
            return None
        return session.query(Node).filter(Node.ticker == ticker).first()

    @staticmethod
    def resolve(session, name_or_ticker):
        if not name_or_ticker or len(str(name_or_ticker)) < 2:
            return None

        search_val = str(name_or_ticker).strip()
        search_upper = search_val.upper()

        if search_val.isupper() and 2 <= len(search_val) <= 6:
            # "HP" is HP Inc. (ticker HPQ), not Helmerich & Payne (ticker HP): a company
            # whose name is the acronym wins over one whose ticker merely spells it.
            named = [
                node for node in session.query(Node).filter(Node.name.ilike(f"{search_val} %")).all()
                if clean_company_name(node.name or "").upper() == search_upper
            ]
            if len(named) == 1:
                return named[0]

        meant = NAMES_THAT_ARE_ANOTHERS_TICKER.get(clean_company_name(search_val))
        if meant:
            node = session.query(Node).filter(Node.ticker == meant).first()
            if node:
                return node

        node = session.query(Node).filter(Node.ticker == search_upper).first()
        if node:
            return node

        search_lower = search_val.lower()
        potentials = session.query(Node).filter(
            or_(
                Node.name.ilike(f"%{search_lower}%"),
                Node.ticker.ilike(f"%{search_lower}%")
            )
        ).filter(Node.market_cap > 100_000_000).all()

        if potentials:
            best_match = None
            highest_score = 0
            for p in potentials:
                score = fuzz.token_set_ratio(search_lower, p.name.lower())
                if score > highest_score:
                    highest_score = score
                    best_match = p
                elif abs(score - highest_score) < 5 and best_match:
                    if (p.market_cap or 0) > (best_match.market_cap or 0):
                        best_match = p
            if highest_score > 85:
                return best_match

        try:
            yq_results = yq_search(search_val)
            quotes = [quote for quote in (yq_results.get('quotes') or []) if isinstance(quote, dict)]
            equities = [quote for quote in quotes if str(quote.get('quoteType') or '').upper() in ('', 'EQUITY')]
            candidates = equities or quotes
            if candidates:
                discovered_ticker = candidates[0].get('symbol')
                if discovered_ticker:
                    # A search hit is a listed company; a private node is only ever found by an exact name.
                    node = session.query(Node).filter(Node.ticker == discovered_ticker.upper(), not_private()).first()
                    if node:
                        return node
        except Exception as e:
            print(f"  [!] YahooQuery resolution failed for '{search_val}': {e}")

        return None

class IntelGatherer:
    @staticmethod
    def wiki_section(content, section, max_chars=1500):
        """Return the body of a Wikipedia section by heading, not by first word occurrence."""
        # Real headings are often compound ("== Operations and structure ==").
        heading = re.search(rf"^=+\s*{re.escape(section)}\b[^=\n]*=+\s*$", content, re.M | re.I)
        if not heading:
            return ""
        start = heading.end()
        next_heading = re.search(r"^==[^=].*?==\s*$", content[start:], re.M)
        end = start + next_heading.start() if next_heading else len(content)
        return content[start:min(end, start + max_chars)].strip()

    @staticmethod
    def get_wiki_data(company_name, ticker):
        try:
            search_term = clean_company_name(company_name)
            search_queries = [
                f"{search_term} {ticker} company",
                f"{search_term} company",
                search_term
            ]

            wiki_results = []
            for query in search_queries:
                wiki_results = wikipedia.search(query)
                if wiki_results:
                    break

            if not wiki_results:
                return ""

            try:
                page = wikipedia.page(wiki_results[0], auto_suggest=False)
            except wikipedia.DisambiguationError as e:
                page = wikipedia.page(e.options[0], auto_suggest=False)
            except wikipedia.PageError:
                return ""

            content = page.content
            target_sections = ["Operations", "Products", "Supply chain", "Partnerships", "Customers", "Infrastructure", "Manufacturing"]
            relevant_text = "\n".join(
                text
                for text in (IntelGatherer.wiki_section(content, section) for section in target_sections)
                if text
            )

            if not relevant_text:
                relevant_text = page.summary + "\n" + content[:3500]
            relevant_text = relevant_text[:WIKI_MAX_CHARS]

            return f"SOURCE: WIKIPEDIA (Page: {page.title}; {page.url})\nDATA:\n{relevant_text}\n"
        except Exception:
            return ""

    # yahooquery's news endpoint now answers ['error'] for every ticker; iterating that
    # raised "'str' object has no attribute 'get'" once per company, every run, and the
    # source had been silently dead. After the first unusable answer the run stops asking.
    # A ticker with no news is an empty feed, not a failure. Only errors count, and only in a row:
    # a source that is down costs a few timeouts per run, not one per company.
    yahoo_news_disabled = False
    yahoo_news_failures = 0

    @staticmethod
    def get_yahoo_news(ticker):
        if IntelGatherer.yahoo_news_disabled:
            return ""
        try:
            articles = yahoo_headlines(ticker, count=5)
        except Exception as e:
            IntelGatherer.yahoo_news_failures += 1
            if IntelGatherer.yahoo_news_failures >= YAHOO_NEWS_MAX_FAILURES:
                IntelGatherer.yahoo_news_disabled = True
                print(f"  [-] Yahoo news unavailable for {ticker}: {e}; {YAHOO_NEWS_MAX_FAILURES} failures in a row, skipping it for the rest of this run.")
            else:
                print(f"  [-] Yahoo news unavailable for {ticker}: {e}")
            return ""
        IntelGatherer.yahoo_news_failures = 0
        blob = ""
        for article in articles:
            summary = article["summary"] or article["title"]
            published = f" ({article['published']})" if article["published"] else ""
            blob += f"SOURCE: RECENT NEWS ({article['title']}; {article['link']})\nDATA:\n{summary}{published}\n"
        return blob

    @staticmethod
    def get_sec_data(company_name, ticker):
        if not USE_SEC_SOURCE:
            return ""
        try:
            return get_sec_supply_chain_text(ticker, company_name=company_name)
        except Exception as e:
            print(f"  [-] SEC data unavailable for {ticker}: {e}")
            return ""

    @staticmethod
    def get_sec_exhibits(company_name, ticker):
        if not USE_SEC_EXHIBITS:
            return ""
        try:
            return get_sec_exhibit_supply_chain_text(ticker, company_name=company_name)
        except Exception as e:
            print(f"  [-] SEC exhibits unavailable for {ticker}: {e}")
            return ""

    @staticmethod
    def get_additional_sources(company):
        if not USE_ADDITIONAL_SOURCES:
            return ""
        try:
            return get_additional_supply_chain_text(
                company.name,
                company.ticker,
                sector=company.sector,
                industry=company.industry,
            )
        except Exception as e:
            print(f"  [-] Additional sources unavailable for {company.ticker}: {e}")
            return ""

# Never-researched companies first, then the longest-overdue, then the largest. Pure
# market-cap order let the whole universe expire in the same few days every cooldown.
RESEARCH_PRIORITY = (Node.last_researched_at.is_not(None), Node.last_researched_at.asc(), Node.market_cap.desc())
# 0 means "the eligible universe divided by the cooldown": each company is researched
# about once per cooldown period, spread evenly instead of in bursts.
RESEARCH_DAILY_QUOTA = int(os.environ.get("HEPHAESTUS_RESEARCH_DAILY_QUOTA", "0"))
MIN_RESEARCH_DAILY_QUOTA = 25


def research_quota(session):
    """How many companies one daily run should research.

    With a 30-day cooldown and a 500-company limit, the ~2,650 eligible companies were
    all researched within a few days and then all sat in cooldown together: runs
    researched 0-13 companies for weeks, then burst again. Pacing at eligible/cooldown
    per run keeps the GPU busy every day and staggers the cooldowns permanently.
    """
    if RESEARCH_DAILY_QUOTA > 0:
        return RESEARCH_DAILY_QUOTA
    if RESEARCH_COOLDOWN_DAYS <= 0:
        return None
    eligible = session.query(Node).filter(Node.market_cap > DISCOVERY_MIN_MARKET_CAP, not_private(), not_in_ignored_sector()).count()
    return max(MIN_RESEARCH_DAILY_QUOTA, math.ceil(eligible / RESEARCH_COOLDOWN_DAYS))


def select_research_queue(session, limit, target_sectors=None, deep_dive=False, now=None):
    """Companies for this run's LLM research, largest first.

    Edgeless companies come first. Once they are exhausted the queue tops up with
    already-linked companies whose research cooldown has expired. Both honour the
    discovery market-cap floor, the sector filter, and the cooldown.
    """
    now = now or utc_now()
    # A private company has no market data and no filings to research: it is a counterparty only
    # (its NULL market cap already keeps it out of every query below; the filter says why).
    query = session.query(Node).outerjoin(
        Edge, or_(Node.id == Edge.source_id, Node.id == Edge.target_id)
    ).filter(Node.market_cap > DISCOVERY_MIN_MARKET_CAP, not_private())

    if not deep_dive:
        query = query.filter(Edge.id.is_(None))

    cooldown_cutoff = now - timedelta(days=RESEARCH_COOLDOWN_DAYS or 0)
    if not deep_dive and RESEARCH_COOLDOWN_DAYS > 0:
        query = query.filter(or_(Node.last_researched_at.is_(None), Node.last_researched_at < cooldown_cutoff))

    if target_sectors:
        query = query.filter(Node.sector.in_(target_sectors))
    else:
        query = query.filter(not_in_ignored_sector())

    # The edge outer join yields one row per incident edge; without DISTINCT the
    # limit is consumed by a few well-connected companies in --deep-dive mode.
    lonely_nodes = query.distinct().order_by(*RESEARCH_PRIORITY).limit(limit).all()

    if not deep_dive and len(lonely_nodes) < limit and RESEARCH_COOLDOWN_DAYS > 0:
        # The queue is "companies with no edge", but the concentration sweep gives
        # edges to filers and to big named customers, which would exclude them from
        # LLM research forever. Once the edgeless companies are exhausted, top up
        # with the largest companies whose cooldown has expired.
        chosen = {node.id for node in lonely_nodes}
        top_up = (
            session.query(Node)
            .filter(Node.market_cap > DISCOVERY_MIN_MARKET_CAP, not_private(), not_in_ignored_sector())
            .filter(or_(Node.last_researched_at.is_(None), Node.last_researched_at < cooldown_cutoff))
            .filter(Node.id.notin_(chosen) if chosen else True)
        )
        if target_sectors:
            top_up = top_up.filter(Node.sector.in_(target_sectors))
        extra = top_up.order_by(*RESEARCH_PRIORITY).limit(limit - len(lonely_nodes)).all()
        if extra:
            print(f"--- Queue topped up with {len(extra)} already-linked company/companies past the research cooldown ---")
        lonely_nodes.extend(extra)
    return lonely_nodes


def auto_discover_supply_chain(limit=5, target_sectors=None, deep_dive=False):
    print(f"--- Starting Refined Titan Queue (Limit: {limit}) ---")
    if target_sectors:
        print(f"--- Targeting Sectors: {', '.join(target_sectors)} ---")
    if deep_dive:
        print("--- DEEP DIVE MODE: Researching heavily-connected nodes ---")

    session = SessionLocal()

    try:
        quota = None if deep_dive or target_sectors else research_quota(session)
        if quota is not None and quota < limit:
            print(f"--- Paced to {quota} companies (eligible universe / {RESEARCH_COOLDOWN_DAYS:g}-day cooldown) ---")
            limit = quota
        lonely_nodes = select_research_queue(session, limit, target_sectors, deep_dive)

        known_names = known_company_names(session) if USE_CUSTOMER_CONCENTRATION and USE_SEC_SOURCE else {}
        supplier_index = build_supplier_index(session, known_names) if known_names and USE_SUPPLIER_STATEMENTS else None
        registry_updated = registry_updated_at(session)
        # The discovery budget covers the whole step, sweep included, so a long sweep
        # shortens the LLM queue (the rest is deferred) instead of the job's timeout.
        started = time.monotonic()
        # The filing sweep is independent of the LLM queue and must run even on a day
        # the queue is empty.
        sweep = sweep_customer_concentration(session, known_names, supplier_index=supplier_index)

        if not lonely_nodes:
            print("No actionable companies found in queue!")
            # Still today's summary: without it write_status.py would publish the
            # previous run's counts as if this run had researched them.
            write_discovery_summary({
                "generated_at": utc_now().isoformat(timespec="seconds"),
                "companies_analyzed": 0,
                "extraction_failures": 0,
                "deferred": 0,
                "elapsed_seconds": 0,
                "budget_seconds": DISCOVERY_MAX_SECONDS,
                "concentration_sweep": sweep,
            })
            return
        extraction_attempts = 0
        extraction_failures = 0
        no_source_companies = 0
        last_extraction_error = ""
        deferred = 0

        for index, company in enumerate(lonely_nodes):
            if budget_exhausted(started, DISCOVERY_MAX_SECONDS):
                deferred = len(lonely_nodes) - index
                print(
                    f"\n[!] Discovery time budget of {DISCOVERY_MAX_SECONDS:.0f}s reached after {index} companies; "
                    f"{deferred} deferred to the next run so review and publish still happen today."
                )
                break
            print(f"\n[->] Researching: {company.name} ({company.ticker}) | Sector: {company.sector}")

            if known_names and filing_due(company.concentration_checked_at, registry_updated=registry_updated):
                concentration_edges = discover_customer_concentration(session, company, known_names, supplier_index)
                if concentration_edges:
                    session.commit()

            intel_blob = ""
            intel_blob += IntelGatherer.get_wiki_data(company.name, company.ticker)
            intel_blob += IntelGatherer.get_sec_data(company.name, company.ticker)
            intel_blob += IntelGatherer.get_sec_exhibits(company.name, company.ticker)
            intel_blob += IntelGatherer.get_additional_sources(company)
            intel_blob += IntelGatherer.get_yahoo_news(company.ticker)

            # THE CONTEXT CAP
            intel_blob = intel_blob[:CONTEXT_MAX_CHARS]

            if len(intel_blob) < 400:
                print(f"  [-] Insufficient data found for {company.ticker}.")
                if intel_blob.strip():
                    # The sources answered and this company simply has little to read;
                    # an empty blob means the collectors failed, so it stays in the queue.
                    company.last_researched_at = utc_now()
                    session.commit()
                else:
                    no_source_companies += 1
                continue

            clean_target_name = clean_company_name(company.name)
            print(f"  [*] GPU is analyzing {len(intel_blob)} characters for {company.ticker}...")

            extraction = extract_dependencies(intel_blob, target_name=clean_target_name, target_ticker=company.ticker)
            extraction_attempts += 1
            if extraction.get("error"):
                extraction_failures += 1
                last_extraction_error = str(extraction["error"])
            else:
                # A failed model call is not research; the company stays in the queue.
                company.last_researched_at = utc_now()
                session.commit()
            dependencies = extraction.get("dependencies", [])

            if dependencies:
                print(f"  [AI FOUND]: {len(dependencies)} potential relationships.")
            else:
                print("  [-] No modern B2B relationships identified.")
                continue

            for dep in dependencies:
                dep = normalize_dependency(dep)
                if is_non_supply_dependency(
                    dep.get('dependency_type'),
                    dep.get('product'),
                    dep.get('evidence_excerpt'),
                ) or has_invalid_dependency_label(dep.get('dependency_type')):
                    print(f"  [!] Ignored non-supply relationship: {dep.get('dependency_type')}")
                    continue
                if is_speculative_dependency(dep.get('evidence_excerpt')):
                    print(f"  [!] Ignored speculative relationship: {dep.get('dependency_type')}")
                    continue
                if not has_usable_evidence(dep.get('evidence_excerpt')):
                    print(f"  [!] Ignored relationship without source-backed evidence: {dep.get('dependency_type')}")
                    continue
                if not excerpt_supported_by_source(dep.get('evidence_excerpt'), intel_blob):
                    print(f"  [!] Ignored relationship whose excerpt is not in the collected source text: {dep.get('dependency_type')}")
                    continue
                dep['evidence_source_url'] = verified_source_url(dep.get('evidence_source_url'), intel_blob)
                dep['evidence_source_title'] = collector_source_title(dep['evidence_source_url'], intel_blob)

                s_node = resolve_counterparty(session, dep.get('source_ticker'), dep.get('source_company'))
                t_node = resolve_counterparty(session, dep.get('target_ticker'), dep.get('target_company'))

                if s_node and t_node:
                    if s_node.id == t_node.id:
                        continue

                    if s_node.id != company.id and t_node.id != company.id:
                        print(f"  [!] Ignored tangential competitor link: {s_node.ticker} -> {t_node.ticker}")
                        continue

                    hold = discovery_hold_reason(session, s_node, t_node, dep.get('evidence_excerpt'))
                    if hold:
                        print(f"  [!] Ignored relationship {s_node.ticker} -> {t_node.ticker}: {hold}")
                        continue

                    edge, created = upsert_pending_edge(session, s_node, t_node, dep)
                    if created:
                        print(f"  [+] DYNAMICALLY LINKED: {s_node.ticker} -> {t_node.ticker} ({dep.get('product')})")
                    elif edge.dependency_type != (dep.get('dependency_type') or 'Supply Link'):
                        print(f"  [=] Evidence already judged: {s_node.ticker} -> {t_node.ticker} (edge #{edge.id}, {edge.review_status})")
                    else:
                        print(f"  [=] Link already exists: {s_node.ticker} -> {t_node.ticker} ({edge.dependency_type})")
                else:
                    s_name = dep.get('source_company')
                    t_name = dep.get('target_company')
                    print(f"  [!] Filtered non-equity or private entity: '{s_name}' or '{t_name}'")

            session.commit()
            time.sleep(1.5)

        print("\n--- Titan Queue Complete. Refresh your dashboard to see new X-Ray data. ---")
        print(
            f"Extraction summary: {extraction_attempts} companies analyzed, {extraction_failures} extraction failure(s), "
            f"{no_source_companies} with no source text, {deferred} deferred, {time.monotonic() - started:.0f}s elapsed."
        )
        if no_source_companies and not extraction_attempts:
            # Every collector returned nothing: an outage, not a quiet day.
            print(
                f"  [!] No source text for any of the {no_source_companies} companies researched. "
                "Check SEC, Wikipedia and Yahoo access; none were marked as researched."
            )
        write_discovery_summary({
            "generated_at": utc_now().isoformat(timespec="seconds"),
            "companies_analyzed": extraction_attempts,
            "extraction_failures": extraction_failures,
            "no_source_companies": no_source_companies,
            "deferred": deferred,
            "elapsed_seconds": round(time.monotonic() - started),
            "budget_seconds": DISCOVERY_MAX_SECONDS,
            "concentration_sweep": sweep,
        })
        if extraction_attempts and extraction_failures == extraction_attempts:
            # A dead extractor must not look like a quiet day.
            print(
                "  [!] EVERY extraction failed, so discovery produced nothing. "
                f"Last error: {last_extraction_error}. Check HEPHAESTUS_EXTRACTION_MODEL and that Ollama has that model."
            )

    except Exception as e:
        print(f"CRITICAL ERROR: {e}")
        session.rollback()
        raise
    finally:
        session.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hephaestus Supply Chain Discovery Engine")
    parser.add_argument("--limit", type=int, default=5, help="Number of companies to research")
    parser.add_argument("--sectors", nargs='*', default=None, help="Optional: Specific sectors to target")
    parser.add_argument("--deep-dive", action="store_true", help="Research companies even if they already have connections")
    args = parser.parse_args()

    auto_discover_supply_chain(limit=args.limit, target_sectors=args.sectors, deep_dive=args.deep_dive)
