"""A short name in a text is not the company that happens to trade under it.

Every case is from the stored data: "NXP" became a Nuveen bond fund, "Line" (the messaging
app) the REIT Lineage, "Ramp" (the card company) was published as LiveRamp.
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import auto_discover_edges  # noqa: E402
from auto_discover_edges import discovery_hold_reason, resolve_counterparty  # noqa: E402
from models import Base, Node  # noqa: E402

LISTED = {
    "NXP": "NUVEEN SELECT TAX-FREE INC",
    "NXPI": "NXP Semiconductors N.V. Common Stock",
    "TSM": "Taiwan Semiconductor Manufacturing Company Ltd.",
    "NATO": "Themes ETF Trust Themes Transatlantic Defense ETF",
    "LINE": "Lineage, Inc. Common Stock",
    "RAMP": "LiveRamp Holdings, Inc. Common Stock",
    "TEAM": "Atlassian Corporation Class A Common Stock",
    "SELF": "Global Self Storage, Inc. Common Stock",
    "SUN": "SUNOCO L.P.",
    "MLAB": "Mesa Laboratories, Inc. Common Stock",
    "BYD": "Boyd Gaming Corporation",
    "CATL": "Catalyst Acquisition Corp. Class A Ordinary Share",
    "CIA": "Citizens, Inc.",
    "GIC": "Global Industrial Company",
    "NASA": "Tema Space Innovators ETF",
    "SAIL": "SailPoint, Inc. Common Stock",
    "IBM": "International Business Machines Corporation",
    "AMD": "Advanced Micro Devices, Inc. Common Stock",
    "ACMR": "ACM Research, Inc. Class A Common Stock",
    "OXY": "Occidental Petroleum Corporation",
    "ARM": "Arm Holdings plc American Depositary Shares",
    "SONY": "Sony Group Corporation American Depositary Shares",
    "JD": "JD.com, Inc. American Depositary Shares",
    "F": "Ford Motor Company",
    "HP": "Helmerich & Payne, Inc.",
    "HPQ": "HP Inc. Common Stock",
}


@pytest.fixture
def session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    db.add_all([Node(ticker=ticker, name=name, market_cap=1e10) for ticker, name in LISTED.items()])
    db.add(Node(ticker="SCALEAI", name="Scale AI", entity_type="Private Company"))
    db.commit()
    # Yahoo's search would offer the ticker's holder for these words, so make it do that.
    monkeypatch.setattr(
        auto_discover_edges, "yq_search",
        lambda query: {"quotes": [{"symbol": str(query).split()[0].strip(",").upper(), "quoteType": "EQUITY"}]},
    )
    return db


def resolved(session, ticker, name):
    node = resolve_counterparty(session, ticker, name)
    return node.ticker if node else None


@pytest.mark.parametrize("name", [
    # written as a word, not as a ticker
    "Line", "Ramp", "Team, Inc.", "Self", "Sun", "MLab",
    # capitals that mean an agency, an alliance or a company not listed here
    "NATO", "NASA", "CIA", "BYD", "CATL", "GIC", "SAIL", "LINE",
])
def test_a_name_that_only_spells_a_ticker_binds_nothing(session, name):
    ticker = name.split(",")[0].upper()
    assert resolved(session, ticker, name) is None  # the model repeats the word as the ticker
    assert resolved(session, None, name) is None


def test_nxp_is_nxp_semiconductors_not_the_bond_fund(session):
    assert resolved(session, "NXP", "NXP") == "NXPI"
    assert resolved(session, None, "NXP") == "NXPI"
    assert resolved(session, None, "NXP Inc.") == "NXPI"
    assert resolved(session, "NXPI", "NXP") == "NXPI"
    assert resolved(session, "NXP", "NXP Semiconductors") == "NXPI"


@pytest.mark.parametrize("ticker, name, expected", [
    # capitals are how a ticker is written
    ("IBM", "IBM", "IBM"), ("AMD", "AMD", "AMD"), ("ACMR", "ACMR", "ACMR"), ("OXY", "OXY", "OXY"), ("F", "Ford", "F"),
    ("TSM", "TSMC", "TSM"), ("TSM", "TSM", "TSM"),
    # the company's own name starts with the word
    ("ARM", "Arm", "ARM"), ("SONY", "Sony", "SONY"), ("JD", "JD.com", "JD"),
    # the ticker with the full name, including the way the prompt names the researched company
    ("LINE", "Lineage", "LINE"), ("RAMP", "LiveRamp", "RAMP"), ("BYD", "Boyd Gaming", "BYD"),
    ("GIC", "Global Industrial", "GIC"), (None, "Lineage, Inc. (LINE)", "LINE"),
    # the Helmerich & Payne precedent still holds
    (None, "HP", "HPQ"),
])
def test_resolving_by_ticker_still_works(session, ticker, name, expected):
    assert resolved(session, ticker, name) == expected


def test_a_private_companys_registry_id_is_not_judged_as_a_ticker(session):
    assert resolved(session, "SCALEAI", "ScaleAI") == "SCALEAI"


def test_the_nxp_link_the_fund_swallowed_now_gets_through(session):
    from review_edges_with_ollama import is_non_operating_vehicle
    from evidence_quality import evidence_support, mentions_company

    excerpt = (
        "Some integrated device manufacturers that have their own fabrication facilities, such as Intel, NXP, "
        "STMicroelectronics, and Texas Instruments, outsource some of their production to TSMC."
    )
    tsm = session.query(Node).filter(Node.ticker == "TSM").one()
    nxp = resolve_counterparty(session, "NXP", "NXP")
    assert nxp.ticker == "NXPI" and not is_non_operating_vehicle(nxp)
    assert discovery_hold_reason(session, tsm, nxp, excerpt) is None
    assert mentions_company(excerpt, tsm) and mentions_company(excerpt, nxp)
    assert evidence_support(excerpt, tsm, nxp)[0] == "named"
