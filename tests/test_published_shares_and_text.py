"""Published errors found by reading the site's links: a part's share shown as the company's revenue,
a purchases share read as a sale, and a model's guesswork shown as a product.

Every excerpt is quoted from data/edge_review_decisions.json or docs/review_queue.json; the few
minimal variants say so.
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import auto_discover_edges
import parser
from apply_human_review import apply_human_review
from customer_concentration import extract_disclosures, read_disclosures
from evidence_quality import product_without_hedging
from models import Base, Edge, Node
from review_edges_with_ollama import normalize_review, update_metadata

CONSENSUS = "Ollama consensus review: Consensus 3/3 for approve (avg confidence 0.95; votes approve:3). Lead rationale from qwen2.5:7b-instruct: ok"

PAC_AAL = "In 2023, 2024, and 2025, revenues from American Airlines and its passengers represented 13.8%, 10.1%, and 13.7%, respectively, of the sum of aeronautical and non-aeronautical revenues for the Montego Bay airport."
PAC_JBLU = "In 2023, 2024, and 2025, revenues from JetBlue Airways Corporation and its passengers represented 25.6%, 24.9%, and 25.4%, respectively, of the sum of aeronautical and non-aeronautical revenues for Kingston airport."
FSLR_NEE = "During 2025, Silicon Ranch Corporation and NextEra Energy each accounted for 10% or more of our modules business net sales."
VIVITROL = "Product sales of VIVITROL during the year ended December 31, 2025 to McKesson Corporation, Cardinal Health and Cencora, Inc. (formerly known as Amerisource Bergen, “Cencora”) represented approximately 38%, 15% and 18%, respectively, of total VIVITROL gross sales."
ARISTADA = "Product sales of ARISTADA and ARISTADA INITIO during the year ended December 31, 2025 to McKesson Corporation, Cardinal Health and Cencora represented approximately 48%, 22% and 24%, respectively, of total ARISTADA and ARISTADA INITIO gross sales."
WEBULL = "For example, Webull, which represented approximately 74% and 73% of our Crypto services revenue in the years ended December 31, 2024 and 2023, respectively, did not renew its agreement with us after the term of the agreement ended on June 14, 2025."
TRIVAGO = "Certain brands affiliated as of the date hereof with our majority shareholder, Expedia Group, including brands Expedia, Hotels.com, Wotif and Vrbo, in the aggregate, accounted for 34% of our Referral Revenue for the year ended December 31, 2025."
TRANSCO = "For the year ended December 31, 2025, Transco’s largest customer was Duke Energy Corporation, which accounted for approximately 9 percent of its operating revenue, and NWP’s largest customer was Puget Sound Energy, Inc., which accounted for approximately 31 percent of its operating revenue."
ORANGEKLOUD = "For the year ended December 31, 2024, Microsoft Regional Sales Pte Ltd. and Ingram Micro Asia Marketplace Pte Ltd. accounted for 40 % and 37 % of the Company’s total purchases, and 47 % and 12 % of the accounts payable as of December 31, 2024, respectively."

HOWMET = "Sales by Market and Significant Customer Revenue Sales by market for the years ended December 31, 2025, 2024, and 2023, were: For the Year Ended December 31, 2025 2024 2023 Aerospace - Commercial 53 % 52 % 49 % Aerospace - Defense 17 % 16 % 15 % Commercial Transportation 15 % 17 % 21 % Gas Turbines 11 % 10 % 10 % Other 4 % 5 % 5 % In 2025, RTX Corporation and GE Aerospace each represented approximately 11% of the Company’s third-party sales."
MILLS = "During fiscal 2026 , Walmart Inc. and its affiliates (Walmart) accounted for 22 percent of our consolidated net sales and 31 percent of net sales of our North America Retail segment."
GRIFFON = "In 2025, Home Depot represented 10% of Griffon’s consolidated revenue, 9% of HBP's revenue and 12% of CPP's revenue."
MCCORMICK = "Sales to one of our Flavor Solutions segment customers, PepsiCo, Inc., accounted for consolidated sales of approximately 12% in 2025, and 13% in both 2024 and 2023."
CULP = "Our largest customer in the upholstery segment is La-Z-Boy Incorporated, which accounted for approximately 12% of the company’s consolidated sales in fiscal 2026."
TALOS = "For the year ended December 31, 2025, 35%, 23% and 12% of our oil, natural gas and NGL revenues were attributable to Shell Trading (US) Company, Exxon Mobil Corporation and Chevron Corporation, respectively, which are the customers that individually represented 10% or more of our oil, natural gas and NGL revenues."
WT = "In 2025, BP Products North America and Shell Trading (US) Company accounted for 33% and 17%, respectively, of our revenues from sales of oil, NGLs and natural gas."
ATMUS = "Cummins is Atmus’ largest customer and accounted for approximately 18.8% of Atmus’ net sales in 2025."
SUPERNUS = "Each of our three major customers, Cencora, Inc., Cardinal Health, Inc., and McKesson Corporation, individually accounted for more than 15% of our total product revenue in 2025 and collectively accounted for more than 76% of our total product revenue in 2025."
GENTHERM = "For the year ended December 31, 2025, our top two customers were Lear and Adient, which comprised 16% and 11%, respectively, of our product revenues."
HAIN = "Customers Walmart Inc. and its affiliates together accounted for approximately 13% and 18% of our consolidated net sales for the fiscal years ended June 30, 2026 and 2025, respectively, which was related to both of our reportable segments, North America and International."
UPS = "In 2025, one customer, Amazon.com, Inc. and its affiliates, represented approximately 10.6% of our consolidated revenues, substantially all of which was within our U.S. Domestic Package segment."
CADENCE = "Based on information provided to us by its contract manufacturers and our distributors, purchases by Cadence Design Systems represented approximately 12%, 8% and 8% of our net revenues in fiscal 2026, 2025 and 2024, respectively."

AAL, JBLU = "American Airlines Group Inc. Common Stock", "JetBlue Airways Corporation Common Stock"
NEE, MCK, CAH, COR = "NextEra Energy, Inc.", "McKesson Corporation", "Cardinal Health, Inc.", "Cencora, Inc."
BULL, EXPE, DUK, MSFT = "Webull Corporation Class A Ordinary Shares", "Expedia Group, Inc. Common Stock", "Duke Energy Corporation", "Microsoft Corporation Common Stock"
GE, WMT, HD = "GE Aerospace", "Walmart Inc. Common Stock", "The Home Depot, Inc."
PEP, LZB, SHEL, XOM, CVX = "PepsiCo, Inc. Common Stock", "La-Z-Boy Incorporated", "Shell plc", "Exxon Mobil Corporation", "Chevron Corporation"
CMI, LEA, ADNT, AMZN, CDNS = "Cummins Inc.", "Lear Corporation", "Adient plc Ordinary Shares", "Amazon.com, Inc. Common Stock", "Cadence Design Systems, Inc."

NAMES = [AAL, JBLU, NEE, MCK, CAH, COR, BULL, EXPE, DUK, MSFT, GE, WMT, HD, PEP, LZB, SHEL, XOM, CVX, CMI, LEA, ADNT, AMZN, CDNS]
KNOWN = {name: auto_discover_edges.clean_company_name(name) for name in NAMES}


def readings(sentence, filer):
    """{customer: (share, reason)} as cleanup reads a stored sentence."""
    filer_names = (filer[0], auto_discover_edges.clean_company_name(filer[0]), filer[1])
    return {
        d.customer_name: (d.share_pct, d.reason)
        for d in read_disclosures(sentence, KNOWN, filer_names, require_customer_cue=False)
    }


PAC = ("Grupo Aeroportuario del Pacifico, S.A.B. de C.V. Amer. Dep. Shares", "PAC")
ALKS, FSLR = ("Alkermes plc Ordinary Shares", "ALKS"), ("First Solar, Inc. Common Stock", "FSLR")
ACME = ("Acme Corporation", "ACME")


# --- a share of one part of the business is not a share of the company's revenue ---------------

@pytest.mark.parametrize("filer, sentence, customers", [
    (PAC, PAC_AAL, [AAL]),
    (PAC, PAC_JBLU, [JBLU]),
    (FSLR, FSLR_NEE, [NEE]),
    (ALKS, VIVITROL, [MCK, CAH, COR]),
    (ALKS, ARISTADA, [MCK, CAH, COR]),
    (("Bakkt, Inc.", "BKKT"), WEBULL, [BULL]),
    (("trivago N.V. American Depositary Shares", "TRVG"), TRIVAGO, [EXPE]),
    (("Williams Companies, Inc.", "WMB"), TRANSCO, [DUK]),
], ids=["airport", "airport-no-article", "business", "one-drug", "two-drugs", "service-line", "revenue-line", "subsidiary"])
def test_a_part_of_the_business_gives_no_share_and_keeps_the_customer(filer, sentence, customers):
    found = readings(sentence, filer)
    assert {name: found[name] for name in customers} == {name: (None, "part_base") for name in customers}
    assert extract_disclosures(sentence, KNOWN, filer, require_customer_cue=False) == [], "discovery stores no share"


@pytest.mark.parametrize("filer, sentence, expected", [
    # The note that HWM -> GE's 11% was the end-market table's Gas Turbines row was wrong.
    (("Howmet Aerospace Inc.", "HWM"), HOWMET, {GE: 11.0}),
    (("General Mills, Inc.", "GIS"), MILLS, {WMT: 22.0}),
    (("Griffon Corporation", "GFF"), GRIFFON, {HD: 10.0}),
    (("McCormick & Company, Incorporated", "MKC"), MCCORMICK, {PEP: 12.0}),
    (("Culp, Inc.", "CULP"), CULP, {LZB: 12.0}),
    (("Talos Energy, Inc.", "TALO"), TALOS, {XOM: 23.0, CVX: 12.0}),
    (("W&T Offshore, Inc.", "WTI"), WT, {SHEL: 17.0}),
    (("Atmus Filtration Technologies Inc.", "ATMU"), ATMUS, {CMI: 18.8}),
    (("Supernus Pharmaceuticals, Inc.", "SUPN"), SUPERNUS, {MCK: 15.0, CAH: 15.0, COR: 15.0}),
    # "Product revenues" is what Gentherm calls all of its revenue.
    (("Gentherm Incorporated", "THRM"), GENTHERM, {LEA: 16.0, ADNT: 11.0}),
    (("The Hain Celestial Group, Inc.", "HAIN"), HAIN, {WMT: 13.0}),
    (("United Parcel Service, Inc.", "UPS"), UPS, {AMZN: 10.6}),
    (("GSI Technology, Inc.", "GSIT"), CADENCE, {CDNS: 12.0}),
], ids=["howmet", "mills", "griffon", "mccormick", "culp", "talos", "wt", "atmus", "supernus", "gentherm", "hain", "ups", "gsit"])
def test_a_share_of_the_whole_company_is_kept(filer, sentence, expected):
    assert {name: share for name, (share, _) in readings(sentence, filer).items() if share is not None} == expected


@pytest.mark.parametrize("ending, share", [
    # Minimal variants of the sentences above.
    ("of net sales of the Water segment.", None),
    ("of our net sales in the Water segment.", None),
    ("of segment revenue.", None),
    ("of our automotive net sales.", None),
    ("of our U.S. net sales.", None),
    ("of HBP's revenue.", None),
    ("of our total VIVITROL net sales.", None),
    ("of our total net sales in the Water segment.", 14.0),
    ("of our consolidated net sales, all of them in our Water segment.", 14.0),
    ("of our net sales from continuing businesses.", 14.0),
    ("of Acme's net sales.", 14.0),
    ("of our Net Sales in fiscal 2025.", 14.0),
    ("of our FY2025 net sales.", 14.0),
    ("of our June quarter revenue.", 14.0),
])
def test_what_the_figure_is_a_share_of(ending, share):
    assert readings(f"Sales to Walmart accounted for 14% {ending}", ACME)[WMT][0] == share


@pytest.mark.parametrize("base, share", [("VIVITROL net sales", None), ("our net sales", 13.0)])
def test_a_figure_right_after_the_name_is_checked_too(base, share):
    sentence = f"Walmart, 13% of {base}, and Cummins, 11% of {base}, each represented a significant part of our revenue."
    assert {name: found[0] for name, found in readings(sentence, ACME).items()} == {WMT: share, CMI: share and 11.0}


def test_a_share_of_purchases_is_not_a_customer():
    """Microsoft supplies Orangekloud; "Sales" in "Microsoft Regional Sales" was its only revenue word."""
    assert readings(ORANGEKLOUD, ("Orangekloud Technology Inc.", "ORKT")) == {}


# --- the stored rows: cleanup corrects them and the audit gate agrees --------------------------

@pytest.fixture
def pipeline_db(monkeypatch):
    import audit_data_quality
    import cleanup_reviewed_edges

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)  # like database.SessionLocal
    monkeypatch.setattr(cleanup_reviewed_edges, "SessionLocal", Session)
    monkeypatch.setattr(audit_data_quality, "SessionLocal", Session)
    monkeypatch.setattr(audit_data_quality, "engine", engine)
    return Session


def companies(session, *rows):
    nodes = {ticker: Node(name=name, ticker=ticker, market_cap=1e9, sector="Industrials", industry=industry)
             for ticker, name, industry in rows}
    session.add_all(nodes.values())
    session.commit()
    return nodes


def disclosure_edge(session, filer, customer, sentence, share, product=None, status="approved", note=CONSENSUS,
                    label="Revenue Concentration", form="20-F", edge_id=None):
    edge = Edge(
        id=edge_id, source_id=filer.id, target_id=customer.id, dependency_type=label, review_status=status, review_note=note,
        source_url="https://www.sec.gov/Archives/edgar/data/1/annual.htm",
        source_title=f"SEC EDGAR ({form} filed 2026-02-24; customer-concentration disclosure)", revenue_share=share,
        product=product or f"{share:g}% of {filer.ticker} revenue",
        evidence_excerpt=f"{auto_discover_edges.clean_company_name(filer.name)} ({filer.ticker}) {form} filed 2026-02-24: {sentence}",
    )
    session.add(edge)
    return edge


def test_cleanup_takes_the_number_off_the_link_and_keeps_the_link(pipeline_db, capsys):
    from audit_data_quality import audit_database
    from cleanup_reviewed_edges import cleanup_reviewed_edges

    session = pipeline_db()
    n = companies(
        session, ("PAC", PAC[0], None), ("AAL", AAL, None), ("FSLR", FSLR[0], None), ("NEE", NEE, None),
        ("ALKS", ALKS[0], None), ("MCK", MCK, None),
    )
    airport = disclosure_edge(session, n["PAC"], n["AAL"], PAC_AAL, 13.7)
    relabelled = disclosure_edge(session, n["PAC"], n["AAL"], PAC_AAL, 13.7, label="operational supply chain dependency")
    business = disclosure_edge(session, n["FSLR"], n["NEE"], FSLR_NEE, 10.0, product="modules (solar)", form="10-K")
    waiting = disclosure_edge(session, n["ALKS"], n["MCK"], VIVITROL, 38.0, status="pending", form="10-K",
                              note="Ollama consensus review hold: this supplier's disclosed shares total 108% of its revenue.")
    session.commit()

    with pytest.raises(SystemExit):
        audit_database(fail_on_warnings=True)
    assert "Unsupported customer-share warnings: 3" in capsys.readouterr().out

    cleanup_reviewed_edges()
    capsys.readouterr()
    cleanup_reviewed_edges()
    assert "share_cleared" not in capsys.readouterr().out.split("Reviewed edge cleanup:")[-1]
    audit_database(fail_on_warnings=True)

    check = pipeline_db()
    get = lambda row: check.get(Edge, row.id)  # noqa: E731
    assert [(get(e).revenue_share, get(e).review_status) for e in (airport, relabelled, business)] == [(None, "approved")] * 3
    assert (get(airport).product, get(relabelled).product) == ("Revenue Concentration", "operational supply chain dependency")
    assert get(business).product == "modules (solar)", "a product that does not repeat the share stays"
    assert (get(waiting).revenue_share, get(waiting).product, get(waiting).review_status) == (None, "Revenue Concentration", "pending")


def test_the_orangekloud_decision_turns_the_link_round_and_its_share_goes(pipeline_db, capsys):
    """The real decision file: reversing alone would publish "40% of MSFT revenue"."""
    from audit_data_quality import audit_database
    from cleanup_reviewed_edges import cleanup_reviewed_edges

    session = pipeline_db()
    n = companies(session, ("ORKT", "Orangekloud Technology Inc. Class A Ordinary Shares", None), ("MSFT", MSFT, None))
    for edge_id, label in ((3619, "purchases and accounts payable"), (3752, "Revenue Concentration")):
        disclosure_edge(session, n["ORKT"], n["MSFT"], ORANGEKLOUD, 40.0, product="software application products/services",
                        label=label, edge_id=edge_id)
    session.commit()

    counts = apply_human_review(ROOT / "data" / "human_review", session=session)
    assert counts["reversed"] == 1 and counts["rejected"] == 1
    with pytest.raises(SystemExit):
        audit_database(fail_on_warnings=True)
    assert "Reversed-link revenue-share warnings: 1" in capsys.readouterr().out

    cleanup_reviewed_edges()
    audit_database(fail_on_warnings=True)
    check = pipeline_db()
    kept, dropped = check.get(Edge, 3619), check.get(Edge, 3752)
    assert (kept.source_node.ticker, kept.target_node.ticker, kept.review_status, kept.revenue_share) == ("MSFT", "ORKT", "approved", None)
    assert kept.product == "software application products/services" and dropped.review_status == "rejected"
    again = apply_human_review(ROOT / "data" / "human_review", session=check)
    assert "reversed" not in again and "rejected" not in again


# --- a model's guesswork is not a product ------------------------------------------------------

@pytest.mark.parametrize("stored, expected", [
    ("not specified in the provided context, but likely software or services given Tucows' industry", ""),  # TCX -> ECHO
    ("Not specified in the provided context, but likely medical products or services given the industry.", ""),  # LFCR -> ALC
    ("Not specified in the given context, but likely includes various toys and games sold to Amazon for resale.", ""),  # HAS -> AMZN
    ("not specified in the excerpt but likely components or services for aerospace and defense applications", ""),  # SYPR -> NOC
    ("not specified in the provided context, but likely defense-related products and services given the industry context", ""),
    ("18.8% of ATMU revenue (presumably filtration products)", "18.8% of ATMU revenue"),
    ("Specialty Chemicals (specific product not mentioned)", "Specialty Chemicals"),  # ODC -> WMT
    ("commercialization of product (not specified)", ""),  # PFE -> OPK
    ("underlying third-party infrastructure software produced by Microsoft (specifically not mentioned but inferred from the context)",
     "underlying third-party infrastructure software produced by Microsoft"),  # MSFT -> OTEX
    ("Services or Products from Tesla to LiveOne (generic due to lack of specific product details)", ""),
    ("Services or Products provided by Precision BioSciences to TG Therapeutics", ""),
    ("BioSciences products (specifically mentioning medical devices or pharmaceuticals)", ""),
    ("specific products/services used by Boeing", ""),
    ("Lithium (Not mentioned in the text)", ""),
    ("None Specified", ""),
    ("uncertain", ""),
    ("N/A - Brand Relationship", ""),
    ("no specific product/service mentioned in the excerpt, only personnel/employees", ""),
    ("Partnership is not a product or service in the supply chain.", ""),
    ("Eggs (implied from CALM's business)", "Eggs"),
    ("Flavor Solutions (specific product)", "Flavor Solutions"),
])
def test_guesswork_is_taken_out_of_the_product(stored, expected):
    assert product_without_hedging(stored) == expected


@pytest.mark.parametrize("product", [
    "Amazon Web Services (AWS)", "Services provided by Amazon Web Services", "Products manufactured by Microsoft Corporation, HP Inc., and Dell Inc.",
    "Auto Parts (specifically for General Motors Company)", "Certain TALEN ® technology for genetically edited and potentially more potent TIL cell therapies",
    "various products and services", "Supplier named in AMX's 20-F (Huawei, Ericsson and Nokia)", "GPUs, servers, essential computing hardware",
    "Generic Drugs", "$4.1B business unit acquisition", "unknown", "",
])
def test_a_real_product_is_left_as_it_is(product):
    assert product_without_hedging(product) == ("" if product == "unknown" else product)


def test_cleanup_repairs_stored_guesses_and_the_gate_agrees(pipeline_db, capsys):
    from audit_data_quality import audit_database
    from cleanup_reviewed_edges import cleanup_reviewed_edges

    session = pipeline_db()
    n = companies(
        session, ("TCX", "Tucows Inc. Class A Common Stock", None), ("ECHO", "EchoStar Corporation Common Stock", None),
        ("ODC", "Oil-Dri Corporation of America", "Specialty Chemicals"), ("WMT", WMT, None),
    )
    echostar = disclosure_edge(
        session, n["TCX"], n["ECHO"], form="10-K", share=11.7,
        sentence="During the years ended December 31, 2025 , December 31, 2024 and December 31, 2023 one customer, EchoStar, accounted for 11.7%, 10.7% and 10.7% of revenue.",
        product="not specified in the provided context, but likely software or services given Tucows' industry",
    )
    walmart = disclosure_edge(
        session, n["ODC"], n["WMT"], form="10-K", share=19.0,
        sentence="Sales to Walmart and its affiliates accounted for approximately 19% and 20% of our total net sales for fiscal years 2025 and 2024, respectively.",
        product="Specialty Chemicals (specific product not mentioned)",
    )
    session.commit()

    with pytest.raises(SystemExit):
        audit_database(fail_on_warnings=True)
    assert "Hedged product-text warnings: 2" in capsys.readouterr().out
    cleanup_reviewed_edges()
    audit_database(fail_on_warnings=True)
    check = pipeline_db()
    assert check.get(Edge, echostar.id).product == "11.7% of TCX revenue"
    assert check.get(Edge, walmart.id).product == "19% of ODC revenue", "what is left is only ODC's industry"


def test_a_link_without_a_share_falls_back_to_its_type(pipeline_db):
    from cleanup_reviewed_edges import repair_hedged_products

    session = pipeline_db()
    n = companies(session, ("PFE", "Pfizer Inc.", None), ("OPK", "OPKO Health, Inc. Common Stock", None))
    edge = Edge(source_id=n["PFE"].id, target_id=n["OPK"].id, dependency_type="supply relationship", review_status="approved",
                review_note=CONSENSUS, product="commercialization of product (not specified)")
    session.add(edge)
    session.commit()
    repair_hedged_products(session, counts := {})
    assert (edge.product, counts) == ("supply relationship", {"hedged_products_repaired": 1})


def test_the_review_panel_does_not_write_a_guess_over_the_product():
    guess = "Not specified in the provided context, but likely medical products or services given the industry."
    review = normalize_review({"action": "approve", "confidence": 0.9, "relationship_type": "Revenue Concentration",
                               "product": guess, "reason": "Alcon buys from Lifecore.", "supplier_side": "source", "customer_side": "target"})
    assert review["product"] == ""
    edge = Edge(dependency_type="Revenue Concentration", product="44% of LFCR revenue")
    update_metadata(edge, review)
    assert edge.product == "44% of LFCR revenue"


def test_extraction_does_not_keep_a_guess_as_the_product():
    dependency = parser.Dependency(
        source_company="Microsoft", target_company="Open Text", dependency_type="Infrastructure software",
        product="Not specified in the text", evidence_excerpt="software produced by Oracle, Microsoft and others", confidence_score=0.9,
    )
    assert dependency.product == "Infrastructure software"


@pytest.mark.parametrize("stored, expected", [
    ("(likely) not specified", ""),
    ("Widgets ((presumably) unknown)", "Widgets"),
    ("Sensors (likely) (not specified)", "Sensors"),
])
def test_a_repaired_product_is_not_still_a_guess(stored, expected):
    """Taking out one aside can uncover another; the audit would flag what was left."""
    assert product_without_hedging(stored) == expected
    assert product_without_hedging(expected) == expected


def test_a_label_that_says_none_does_not_block_the_publish(pipeline_db):
    """32 stored links are labelled "none". All are rejected today, but one approval would have
    left the label as the product, which the audit gate then refused on every nightly run."""
    from audit_data_quality import audit_database
    from cleanup_reviewed_edges import cleanup_reviewed_edges

    session = pipeline_db()
    n = companies(session, ("ODC", "Oil-Dri Corporation of America", "Specialty Chemicals"),
                  ("TGT", "Target Corporation", "Discount Stores"))
    edge = Edge(source_id=n["ODC"].id, target_id=n["TGT"].id, dependency_type="none", product="Not specified",
                review_status="approved", review_note=CONSENSUS,
                source_url="https://example.com/article", evidence_excerpt="Oil-Dri supplies cat litter to Target.")
    session.add(edge)
    session.commit()

    cleanup_reviewed_edges()
    audit_database(fail_on_warnings=True)
    stored = pipeline_db().get(Edge, edge.id)
    assert (stored.review_status, stored.product) == ("approved", "none"), "the label is the product: the site hides it"
