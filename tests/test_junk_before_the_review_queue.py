"""Junk that used to wait for a person: links to funds and banks, and investor news.

A person read 363 held links in December 2026 and rejected 266 of them. Two kinds needed
no reading: a link whose other end is a fund, bank or REIT (rejected whatever the excerpt
says, but held first when the excerpt named only one company), and an excerpt that is
stock-market or corporate news. The excerpts that must be rejected are real ones, from
that review or from links the models rejected; a few are cut short.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import review_edges_with_ollama as reviewer  # noqa: E402
from evidence_quality import evidence_support, investor_news  # noqa: E402
from models import Base, Edge, Node  # noqa: E402

CONSENSUS = "Ollama consensus review: Consensus 3/3 for approve (avg confidence 0.95; votes approve:3). Lead rationale from qwen2.5:7b-instruct: ok"
UNNAMED_HOLD = "Ollama consensus review left pending: Evidence excerpt does not name both companies; held for human review."
BACKWARD_HOLD = 'Ollama consensus review left pending: The excerpt describes the opposite direction ("supplied to"); held for a human to reverse.'
SPLIT_HOLD = (
    "Ollama consensus review left pending: Held for review because model consensus was insufficient "
    "(votes, direction or confidence fell short). Consensus 1/3 for approve (avg confidence 0.95; votes approve:1, reject:1, pending:1)."
)


def company(ticker, name, sector="Technology", industry="Semiconductors"):
    return SimpleNamespace(ticker=ticker, name=name, sector=sector, industry=industry, supplies_to=[])


# --- investor news is not a statement about supply ---------------------------------------

INVESTOR_NEWS = [
    # A rating, a pick, a price target.
    ("WFC", "Wells Fargo & Co.", "CDNS", "Cadence Design Systems, Inc.",
     "Wells Fargo named Cadence and Synopsys among its eight top chip stocks for 2027."),
    ("XE", "X-Energy, Inc.", "LEU", "Centrus Energy Corp.",
     "Rothschild & Co Redburn awarded ‘Sell’ ratings to Oklo and NuScale Power, while giving X-Energy stock a ‘Buy’ rating "
     "and a ‘Neutral’ rating to Centrus Energy."),
    ("GS", "Goldman Sachs Group Inc.", "KEEL", "Keel Infrastructure Corp.",
     "Goldman sees 21% upside for KEEL but wants signed leases and construction progress first."),
    ("XPO", "XPO, Inc.", "ZECP", "Zacks Earnings Consistent Portfolio ETF",
     "XPO (XPO) just caught fresh attention after Zacks upgraded the freight carrier to a Rank #1 rating, reflecting a shift "
     "in earnings expectations that puts the recent share run firmly under the microscope for investors."),
    ("MFG", "Mizuho Financial Group, Inc.", "VNOM", "Viper Energy, Inc.",
     "Mizuho named Chevron, Diamondback Energy, Crescent Energy and Viper Energy as its top oil and gas picks for 2027..."),
    # A share-price move.
    ("MXL", "MaxLinear, Inc.", "NVDA", "NVIDIA Corporation",
     "MaxLinear shares rose 22.0% as chip stocks rallied after Nvidia reinstated Jensen Huang as CEO."),
    ("LITE", "Lumentum Holdings Inc.", "COHR", "Coherent Corp.",
     "Key Takeaways Lumentum rose 20% in the past week after China said President Trump is willing to export more chips, "
     "and Marvell and Coherent climbed too."),
    ("LRCX", "Lam Research Corporation", "AMAT", "Applied Materials, Inc.",
     "Key Takeaways Lam Research jumped 6% after Goldman Sachs forecast 40% chip equipment spending growth in 2026 and 2027. "
     "KLA and MKS rose too, and Applied Materials and ASML describe demand backing Goldman."),
    ("ALAB", "Astera Labs, Inc.", "CRDO", "Credo Technology Group Holding Ltd",
     "Astera Labs stock is up 32% in the past week with no news of its own, as AI chip stocks rallied on Broadcom’s outlook."),
    ("RJF", "Raymond James Financial, Inc.", "STRZ", "Starz Entertainment Corp",
     "Shares of Starz Entertainment Corp (NASDAQ:STRZ) advanced over 7% in Friday morning trading after Raymond James upgraded "
     "the premium network operator to Strong Buy from Outperform, citing an attractive valuation following third-quarter results."),
    ("ZECP", "Zacks Earnings Consistent Portfolio ETF", "QUIK", "QuickLogic Corporation",
     "Recently, Zacks.com users have been paying close attention to QuickLogic (QUIK)."),
    ("SF", "Stifel Financial Corp.", "OVID", "Ovid Therapeutics Inc.",
     "Ovid Therapeutics Inc. to Participate in Upcoming Investor Conferences; Guggenheim 3rd Annual Healthcare Innovation "
     "Conference – Tuesday, November 10 at 8:30 am ET Stifel 2026 Healthcare Conference – Wednesday, November 11 at 3:20 pm ET"),
    # Two stocks compared.
    ("MGEE", "MGE Energy, Inc", "D", "Dominion Energy, Inc", "Better Dividend Stock: Dominion vs. MGE Energy"),
    ("DDOG", "Datadog, Inc.", "MNDY", "monday.com Ltd.", "Datadog vs. Monday.com: Which Technology Stock Is a Better Buy for 2027?"),
    ("EMN", "Eastman Chemical Company", "KMB", "Kimberly-Clark Corporation",
     "Kimberly-Clark or Eastman Chemical: The One Dividend Stock I’d Hold for the Next 20 Years."),
    ("DNTH", "Dianthus Therapeutics, Inc.", "ARGX", "argenx SE",
     "New study results suggested to some analysts that Dianthus’ autoimmune therapy could be superior to a closely watched Argenx medicine."),
    ("CI", "The Cigna Group", "UNH", "UnitedHealth Group Incorporated",
     "At today’s prices, $1,000 a month in dividends takes 4,512 shares of CVS Health, 1,294 shares of UnitedHealth Group "
     "or 1,924 shares of Cigna Group."),
    ("PEPG", "PepGen Inc.", "NVS", "Novartis AG",
     "While from a small study, the findings suggest PepGen’s therapy compares favorably to other RNA-based medicines in "
     "testing at Novartis and Dyne Therapeutics."),
    # A board seat, a hire, a funding round, an investment, a takeover approach.
    ("AA", "Alcoa Corporation", "PPG", "PPG Industries, Inc.",
     "PITTSBURGH, December 10, 2026--PPG (NYSE: PPG) today announced that Molly S. Beerman, executive vice president and chief "
     "financial officer of Alcoa Corporation, has been elected to join its board of directors, effective Jan. 1, 2027."),
    ("CEG", "Constellation Energy Corporation", "GLW", "Corning Incorporated",
     "Corning appointed Daniel L. Eggers, senior executive vice president of Finance and Data Economy at Constellation Energy, "
     "to its Board of Directors effective 1 December 2026."),
    ("FIS", "Fidelity National Information Services, Inc.", "CPNG", "Coupang, Inc.",
     "Other major investors in Coupang include BlackRock and Fidelity."),
    ("ARES", "Ares Management Corporation", "CTEV", "Claritev Corporation",
     "Ares managed funds bought 200,000 Claritev shares at US$20.50 on December 2."),
    ("WMT", "Walmart Inc.", "KR", "The Kroger Co.",
     "Investing.com -- Kroger Company (NYSE:KR) is tapping a veteran Walmart executive to lead its merchandising and pricing "
     "strategy as the grocer works to defend market share against intensifying competition."),
    ("TME", "Tencent Music Entertainment Group", "SOUN", "SoundHound AI, Inc",
     "In May 2018, SoundHound raised $100 million from a funding round led by Tencent."),
    ("BIDU", "Baidu, Inc.", "ZH", "Zhihu Inc.",
     "In August 2018, Zhihu completed its E-round of funding, raising US$270 million for a total company valuation at US$2.5 "
     "billion. On August 12, 2019, Zhihu completed a subsequent F-round of funding led by Chinese short video platform Kuaishou "
     "and technology company Baidu."),
    ("QCOM", "QUALCOMM Incorporated", "ZM", "Zoom Communications, Inc.",
     "In January 2017, the company raised US$100 million in Series D funding from Sequoia Capital at a US$1 billion valuation, "
     "making it a unicorn. Qualcomm Ventures was also an investor."),
    ("NVDA", "NVIDIA Corporation", "LITE", "Lumentum Holdings Inc.",
     "On March 2, 2026, Nvidia made two $2 billion strategic investments in photonics technologies companies: one in Lumentum "
     "and one in Coherent Corp.."),
    ("KO", "Coca-Cola Company", "CCEP", "Coca-Cola Europacific Partners PLC",
     "Coca-Cola raising its voting rights above 18% at Coca-Cola Europacific Partners sits within a broader pattern our research tracks."),
    ("UL", "Unilever plc", "KHC", "The Kraft Heinz Company",
     "In February 2017, Kraft Heinz made a $143 billion takeover approach for the British-Dutch consumer-goods company Unilever."),
]


@pytest.mark.parametrize("source, source_name, target, target_name, excerpt", INVESTOR_NEWS)
def test_investor_news_is_rejected_whether_or_not_it_names_both_companies(source, source_name, target, target_name, excerpt):
    assert investor_news(excerpt), excerpt
    verdict, reason = evidence_support(excerpt, company(source, source_name), company(target, target_name))
    assert verdict == "unsupported" and "not a statement about supply" in reason


# The same wording beside a statement about what one company sells the other, or about a
# deal between them: a model or a person still has to read it.
STILL_READ = [
    # Left for a person in the same review: Uber may well deliver for Olive Garden.
    "The Olive Garden parent cleared revenue estimates, narrowed its earnings forecast up. Darden expands Uber partnership. DRI stock rallies.",
    "Wolfspeed shares jumped 12% after it signed a ten-year agreement to supply silicon carbide wafers to Renesas.",
    "Goldman Sachs raised its price target on Nvidia, citing GPU orders from its largest customer, Microsoft.",
    "Corning's board of directors approved a new plant to manufacture cover glass for Apple.",
    "After a $2 billion strategic investment in Lumentum, Nvidia will purchase lasers from the company for several years.",
    "Astera Labs stock is up 32% after Amazon said it uses the company's retimers in its AI servers.",
    # Results move too; only a share price is market commentary.
    "Revenue rose 12% on stronger demand from Apple, its largest account.",
    "Shipments rose 40% as TSMC ramped its Arizona fab for Nvidia.",
    "Data center revenue jumped 73%, driven by Microsoft and Meta.",
    # Real hand-approved excerpts that merely sit close to the wording.
    "In February 2022, Thermo Fisher Scientific announced a 15-year strategic collaboration agreement with Moderna, Inc. The collaboration "
    "was designed to scale up the manufacturing of Moderna’s COVID-19 vaccine and other investigational mRNA products.",
    "It also reported its top customers as Apple, Fitbit, Garmin, Samsung, Google, Microsoft, Dell.",
]


@pytest.mark.parametrize("excerpt", STILL_READ)
def test_supply_wording_or_a_reported_deal_keeps_the_excerpt_in_front_of_a_reader(excerpt):
    assert investor_news(excerpt) is None, excerpt


def test_a_company_called_partners_is_not_a_deal_and_a_sell_rating_is_not_a_sale():
    assert investor_news("Coca-Cola raising its voting rights above 18% at Coca-Cola Europacific Partners.")
    assert investor_news("Redburn awarded ‘Sell’ ratings to Oklo and NuScale Power.")
    # ... and the same words used as a deal and as a sale do keep it.
    assert investor_news("Coca-Cola raised its voting rights at its bottling partner under a new agreement.") is None
    assert investor_news("Analysts kept their Sell rating although Oklo sells fuel to NuScale Power.") is None


# --- the review step: a fund or bank is rejected before anything is held ------------------

def proposed(source, target, excerpt, **extra):
    fields = dict(
        id=1, source_id=1, target_id=2, source_url="AI Multi-Source Research", source_title="AI Multi-Source Research",
        dependency_type="Components", product="", confidence_score=0.9, revenue_share=None, evidence_excerpt=excerpt,
        source_node=source, target_node=target,
    )
    fields.update(extra)
    return SimpleNamespace(**fields)


JEFFERIES = company("JEF", "Jefferies Financial Group Inc.", "Financial Services", "Capital Markets")
DIAGEO = company("DEO", "Diageo plc", "Consumer Defensive", "Beverages - Wineries & Distilleries")
NATO_ETF = company("NATO", "Themes ETF Trust Themes Transatlantic Defense ETF", sector=None, industry=None)
PALANTIR = company("PLTR", "Palantir Technologies Inc. Class A Common Stock", "Technology", "Software - Infrastructure")
WESTWOOD = company("WHG", "WESTWOOD HOLDINGS GROUP, INC", "Financial Services", "Asset Management")
QUINSTREET = company("QNST", "QuinStreet, Inc. Common Stock", "Communication Services", "Advertising Agencies")
TABOOLA = company("TBLA", "Taboola.com Ltd. Ordinary Shares", "Communication Services", "Internet Content & Information")
LINEAGE = company("LINE", "Lineage, Inc. Common Stock", "Real Estate", "REIT - Industrial")

JEFFERIES_SAYS = "Diageo is the best-placed spirits company to gain ground in the fast-growing US ready-to-drink cocktail market, according to Jefferies,"
NATO_BOUGHT = "NATO acquired the Palantir Maven Smart System NATO on March 25, 2025. The system reached full technical operational capability on June 22, 2026."
WESTWOOD_COLLEGE = (
    "Quinstreet's education clients have included Art Institutes, DeVry University, Kaplan University, University of Phoenix, "
    "Westwood, and other for-profit colleges."
)
LINE_THE_APP = "In 2025, Taboola partnered with the messaging platform Line to provide content recommendations and advertising within its services."

# Each of these was held for a person: the excerpt does not break an evidence rule, it only
# names one company in full or reads backwards. The other end was never the company meant.
HELD_FOR_NOTHING = [
    (JEFFERIES, DIAGEO, JEFFERIES_SAYS, "JEF Jefferies Financial Group Inc."),        # a bank's analyst, quoted
    (NATO_ETF, PALANTIR, NATO_BOUGHT, "NATO Themes ETF Trust"),                        # the alliance, read as an ETF
    (WESTWOOD, QUINSTREET, WESTWOOD_COLLEGE, "WHG WESTWOOD HOLDINGS GROUP, INC"),      # a college, read as an asset manager; backwards
    (TABOOLA, LINEAGE, LINE_THE_APP, "LINE Lineage, Inc. Common Stock"),               # a messaging app, read as a REIT
]


@pytest.mark.parametrize("source, target, excerpt, named", HELD_FOR_NOTHING, ids=["bank", "etf", "asset-manager-backwards", "reit"])
def test_a_link_to_a_fund_bank_or_reit_is_rejected_not_held(source, target, excerpt, named):
    # The evidence rules have no objection, so only the order of the steps decides this.
    assert evidence_support(excerpt, source, target)[0] != "unsupported"
    review = reviewer.deterministic_review(proposed(source, target, excerpt))
    assert review["action"] == "reject" and review["confidence"] == 0.96
    assert review["reason"].startswith("Non-operating financial vehicle or fund is not a useful operating supply-chain node: " + named)


def test_the_same_holds_still_apply_between_operating_companies():
    sitime, microsoft = company("SITM", "SiTime Corporation Common Stock"), company("MSFT", "Microsoft Corporation")
    unnamed = reviewer.deterministic_review(proposed(
        sitime, microsoft, "It also reported its top customers as Apple, Fitbit, Garmin, Samsung, Google, Microsoft, Dell."))
    assert unnamed["action"] == "pending" and "does not name both companies" in unnamed["reason"]

    apple, corning = company("AAPL", "Apple Inc."), company("GLW", "Corning Incorporated")
    backwards = reviewer.deterministic_review(proposed(apple, corning, "Corning is one of the main suppliers to Apple."))
    assert backwards["action"] == "pending" and "opposite direction" in backwards["reason"]


def test_an_approved_opposite_link_is_still_decided_by_a_person_first():
    approved = SimpleNamespace(id=7, target_id=1, review_status="approved")
    bank = company("JEF", "Jefferies Financial Group Inc.", "Financial Services", "Capital Markets")
    diageo = company("DEO", "Diageo plc", "Consumer Defensive", "Beverages - Wineries & Distilleries")
    diageo.supplies_to = [approved]
    review = reviewer.deterministic_review(proposed(bank, diageo, JEFFERIES_SAYS))
    assert review["action"] == "pending" and "already approved as edge #7" in review["reason"]


def test_the_vehicle_rejection_carries_the_note_a_later_rule_fix_reopens():
    from cleanup_reviewed_edges import VEHICLE_REJECTION

    review = reviewer.deterministic_review(proposed(JEFFERIES, DIAGEO, JEFFERIES_SAYS))
    assert VEHICLE_REJECTION.match(f"Ollama consensus review: {review['reason']}")


# --- the nightly cleanup: the backlog held before the rules existed -----------------------

@pytest.fixture
def pipeline_db(monkeypatch):
    import audit_data_quality
    import cleanup_reviewed_edges

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(cleanup_reviewed_edges, "SessionLocal", Session)
    monkeypatch.setattr(audit_data_quality, "SessionLocal", Session)
    monkeypatch.setattr(audit_data_quality, "engine", engine)
    return Session


NODES = (
    ("JEF", "Jefferies Financial Group Inc.", "Financial Services", "Capital Markets"),
    ("DEO", "Diageo plc", "Consumer Defensive", "Beverages - Wineries & Distilleries"),
    ("NATO", "Themes ETF Trust Themes Transatlantic Defense ETF", None, None),
    ("PLTR", "Palantir Technologies Inc. Class A Common Stock", "Technology", "Software - Infrastructure"),
    ("WHG", "WESTWOOD HOLDINGS GROUP, INC", "Financial Services", "Asset Management"),
    ("QNST", "QuinStreet, Inc. Common Stock", "Communication Services", "Advertising Agencies"),
    ("WFC", "Wells Fargo & Co.", "Financial Services", "Banks - Diversified"),
    ("CDNS", "Cadence Design Systems, Inc.", "Technology", "Software - Application"),
    ("TSM", "Taiwan Semiconductor Manufacturing Company Ltd.", "Technology", "Semiconductors"),
    ("NVDA", "NVIDIA Corporation", "Technology", "Semiconductors"),
    ("NXP", "NUVEEN SELECT TAX-FREE INC", "Financial Services", "Asset Management"),
    ("LRCX", "Lam Research Corporation", "Technology", "Semiconductor Equipment & Materials"),
    ("AMAT", "Applied Materials, Inc.", "Technology", "Semiconductor Equipment & Materials"),
    ("LITE", "Lumentum Holdings Inc.", "Technology", "Communication Equipment"),
    ("COHR", "Coherent Corp.", "Technology", "Scientific & Technical Instruments"),
    ("DRI", "Darden Restaurants, Inc.", "Consumer Cyclical", "Restaurants"),
    ("UBER", "Uber Technologies, Inc.", "Technology", "Software - Application"),
    ("ASTS", "AST SpaceMobile, Inc. Class A Common Stock", "Financial Services", "Shell Companies"),
    ("NOK", "Nokia Corporation", "Technology", "Communication Equipment"),
)
NXP_AT_TSMC = (
    "Some integrated device manufacturers that have their own fabrication facilities, such as Intel, NXP, STMicroelectronics, "
    "and Texas Instruments, outsource some of their production to TSMC."
)
LAM_NEWS = (
    "Key Takeaways Lam Research jumped 6% after Goldman Sachs forecast 40% chip equipment spending growth in 2026 and 2027. "
    "KLA and MKS rose too, and Applied Materials and ASML describe demand backing Goldman."
)
LUMENTUM_NEWS = (
    "Key Takeaways Lumentum rose 20% in the past week after China said President Trump is willing to export more chips, "
    "and Marvell and Coherent climbed too."
)
DARDEN_NEWS = "The Olive Garden parent cleared revenue estimates, narrowed its earnings forecast up. Darden expands Uber partnership. DRI stock rallies."


def seeded(Session):
    session = Session()
    nodes = {
        ticker: Node(name=name, ticker=ticker, sector=sector, industry=industry, market_cap=1e10, current_price=10.0)
        for ticker, name, sector, industry in NODES
    }
    session.add_all(nodes.values())
    session.commit()

    def edge(source, target, excerpt, status="pending", note=UNNAMED_HOLD, label="Components"):
        row = Edge(source_id=nodes[source].id, target_id=nodes[target].id, dependency_type=label, evidence_excerpt=excerpt,
                   review_status=status, review_note=note, source_url="AI Multi-Source Research", source_title="AI Multi-Source Research")
        session.add(row)
        return row

    return session, nodes, edge


def test_cleanup_clears_held_links_to_funds_and_banks_and_held_investor_news(pipeline_db, capsys):
    from audit_data_quality import audit_database
    from cleanup_reviewed_edges import HELD_VEHICLE_NOTE, cleanup_reviewed_edges

    session, nodes, edge = seeded(pipeline_db)
    bank = edge("JEF", "DEO", JEFFERIES_SAYS)
    etf = edge("NATO", "PLTR", NATO_BOUGHT)
    manager = edge("WHG", "QNST", WESTWOOD_COLLEGE, note=BACKWARD_HOLD)
    bank_pick = edge("WFC", "CDNS", "Wells Fargo named Cadence and Synopsys among its eight top chip stocks for 2027.")
    news = edge("LITE", "COHR", LUMENTUM_NEWS, note=SPLIT_HOLD)
    deal = edge("DRI", "UBER", DARDEN_NEWS, note=SPLIT_HOLD, label="Food Delivery Platform")
    doubtful = edge("TSM", "NVDA", "Most fabless semiconductor companies such as AMD... are customers of TSMC,")
    # A person's verdict on a link to a fund stands (wrong as this one was), and a link the
    # models have not seen yet is theirs to reject.
    by_hand = edge("TSM", "NXP", NXP_AT_TSMC, status="approved", note="Human review (2026-12-07): approved. NXP outsources production to TSMC.")
    unreviewed = edge("NVDA", "JEF", "Jefferies runs its risk models on Nvidia GPUs.", note=None)
    published_news = edge("LRCX", "AMAT", LAM_NEWS, status="approved", note=CONSENSUS)
    published_by_hand = edge("AMAT", "TSM", LAM_NEWS, status="approved", note="Human review (2026-12-07): approved. Checked the article.")
    session.commit()

    cleanup_reviewed_edges()
    printed = capsys.readouterr().out
    audit_database(fail_on_warnings=True)

    check = pipeline_db()
    row = lambda item: check.get(Edge, item.id)  # noqa: E731
    cleared = (
        (bank, "JEF Jefferies Financial Group Inc."), (etf, "NATO Themes ETF Trust Themes Transatlantic Defense ETF"),
        (manager, "WHG WESTWOOD HOLDINGS GROUP, INC"), (bank_pick, "WFC Wells Fargo & Co."),
    )
    for item, name in cleared:
        assert row(item).review_status == "rejected", name
        assert row(item).review_note == f"{HELD_VEHICLE_NOTE}: {name}."
        assert row(item).reviewed_at is not None
    assert row(news).review_status == "rejected" and "stock-market commentary" in row(news).review_note
    assert row(published_news).review_status == "rejected" and "stock-market commentary" in row(published_news).review_note
    for item in (deal, doubtful, unreviewed):
        assert row(item).review_status == "pending"
    assert row(deal).review_note == SPLIT_HOLD and row(unreviewed).review_note is None
    for item in (by_hand, published_by_hand):
        assert row(item).review_status == "approved"
    assert "'rejected_held_vehicle': 4" in printed and "'rejected_held_junk': 1" in printed
    assert "'rejected_unsupported_excerpt': 1" in printed

    # A second night changes nothing.
    before = {item.id: (item.review_status, item.review_note) for item in check.query(Edge).all()}
    cleanup_reviewed_edges()
    again = pipeline_db()
    assert {item.id: (item.review_status, item.review_note) for item in again.query(Edge).all()} == before


def test_a_held_link_wrongly_cleared_as_a_fund_goes_back_to_the_panel_when_the_company_is_fixed(pipeline_db):
    from cleanup_reviewed_edges import HELD_VEHICLE_NOTE, cleanup_reviewed_edges

    session, nodes, edge = seeded(pipeline_db)
    # AST SpaceMobile listed through a blank-check company and carried that sector for a while.
    held = edge("NOK", "ASTS", "The company also builds direct-to-cell antennas for the satellite operator.")
    session.commit()
    cleanup_reviewed_edges()

    check = pipeline_db()
    assert check.get(Edge, held.id).review_status == "rejected"
    assert check.get(Edge, held.id).review_note.startswith(HELD_VEHICLE_NOTE)

    asts = check.query(Node).filter_by(ticker="ASTS").one()
    asts.sector, asts.industry = "Communication Services", "Communication Equipment"
    check.commit()
    cleanup_reviewed_edges()

    after = pipeline_db().get(Edge, held.id)
    assert after.review_status == "pending" and after.reviewed_at is None
    assert after.review_note.startswith("Automated cleanup: reopened after a rule fix")
    assert not after.review_note.startswith(reviewer.HELD_NOTE_PREFIX), "the panel skips held notes; this one it must review"
