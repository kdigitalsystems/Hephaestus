"""A company's listing line is not its name, and a second listing of it is not another company.

Two defects, one cause. The listing text ("American Depositary Shares (Each represents two Ordinary
shares)", "Common Shares", "ADRhedged") was left in the cleaned name, so a filing that said "Shell" or
"Docebo" never counted as naming the company (306 of ~4,000 names), and the hedged ADRs of BP, Toyota and
Shell were read as separate companies, so one disclosure became two links (PAA -> BP and PAA -> BPH).
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from evidence_quality import cleaned_company_name, mentions_company, registered_company_names, strong_aliases
from models import Base, Edge, Node
from supplier_dependence import company_key, is_non_common_security, same_company

CONSENSUS = "Ollama consensus review: Consensus 3/3 for approve (avg confidence 0.95; votes approve:3). Lead rationale from qwen2.5:7b-instruct: the excerpt states it."
URL = "https://www.sec.gov/Archives/edgar/data/1/10k.htm"
SHELL = "Shell plc American Depositary Shares (Each represents two Ordinary shares)"
BP_ADS = "BP p.l.c. American Depositary Shares (each representing six Ordinary Shares)"


def node(name, ticker="XXXX", cap=1e11):
    return SimpleNamespace(name=name, ticker=ticker, market_cap=cap)


@pytest.mark.parametrize(
    "name, cleaned",
    [
        (SHELL, "shell"),
        ("Shell plc ADRhedged", "shell"),
        ("Docebo Inc. Common Shares", "docebo"),
        ("Orion Digital Corp. Common Shares", "orion digital"),
        ("MBody AI Ltd. Ordinary Share", "mbody ai"),
        ("Sony Group Corporation American Depositary Shares (Each Representing One Share of Common Stock)", "sony"),
        ("OPay Limited American Depositary Shares, each representing ten Ordinary Shares", "opay"),
        ("GDS Holdings Limited ADS", "gds"),
        ("AMTD Digital Inc. American Depositary Shares (every five of which represent two Class A Ordinary Shares)", "amtd digital"),
        ("Grupo Aeroportuario del Pacifico, S.A.B. de C.V. Amer Dep Shares", "grupo aeroportuario del pacifico b de c v"),
        # A share description in parentheses with no "Depositary Shares" before it.
        ("Foo Industries plc (each representing ten Ordinary Shares of Bar) Common Stock", "foo industries"),
        # "Deere & Company" lost its legal form and kept a dangling ampersand.
        ("Deere & Company Common Stock", "deere"),
    ],
)
def test_the_listing_text_is_not_part_of_the_cleaned_name(name, cleaned):
    assert cleaned_company_name(node(name)) == cleaned


@pytest.mark.parametrize(
    "name, cleaned",
    [
        # Unchanged: a parenthesis that is part of the name rather than a description of the shares.
        ("Astrotech Corporation (DE) Common Stock", "astrotech de"),
        ("Super Group (SGHC) Limited Ordinary Shares", "super sghc"),
        ("Formula Systems (1985) Ltd. American Depositary Shares", "formula systems 1985"),
        # "ADS" inside a name is not the listing text.
        ("ADS-TEC ENERGY PLC Ordinary Shares", "ads tec energy"),
        # The words American and Common stay when they are the company's own.
        ("British American Tobacco p.l.c. Common Stock", "british american tobacco p l c"),
        ("Alphabet Inc. Class A Common Stock", "alphabet"),
        ("Apple Inc. Common Stock", "apple"),
        ("Taiwan Semiconductor Manufacturing Company Ltd.", "taiwan semiconductor manufacturing"),
    ],
)
def test_names_that_were_already_clean_are_left_alone(name, cleaned):
    assert cleaned_company_name(node(name)) == cleaned


def test_a_filing_that_says_shell_names_shell():
    shell = node(SHELL, "SHEL")
    sentence = "For the years ended December 31, 2024 and 2023, we had one customer, Shell, together with certain of its affiliates, that accounted for 10% or more of our revenues."
    assert "shell" in strong_aliases(shell)
    assert mentions_company(sentence, shell)


def test_a_short_name_the_filing_uses_counts_for_a_company_with_a_share_description():
    docebo, deere = node("Docebo Inc. Common Shares", "DCBO"), node("Deere & Company Common Stock", "DE")
    assert mentions_company("Docebo signed a multi-year learning platform contract.", docebo)
    assert mentions_company("PACCAR Inc. and John Deere accounted for 13.6% and 10.0% of net sales.", deere)


def test_the_name_check_still_refuses_a_place_that_happens_to_be_a_first_word():
    """The reason single first words are not aliases: "Northern Europe" is not Northern Trust, "Taiwan" is not TSMC."""
    northern = node("Northern Trust Corporation Common Stock", "NTRS")
    tsmc = node("Taiwan Semiconductor Manufacturing Company Ltd.", "TSM")
    assert not mentions_company("Within our Northern Europe segment, revenue decreased 8.9% in the United Kingdom.", northern)
    assert not mentions_company("CPC Corporation, Taiwan signed a long-term LNG contract.", tsmc)


def test_a_name_that_becomes_a_shared_word_is_still_owned_by_the_company_that_has_it():
    """Once Shell is just "shell", another company's alias for it must not be taken as Shell's."""
    shell, other = node(SHELL, "SHEL"), node("Shell Midstream Partners, L.P. Common Units", "SHLX")
    with registered_company_names([("SHEL", SHELL), ("SHLX", other.name)]):
        assert mentions_company("Shell accounted for 11% of our revenues.", shell)


# --- a hedged ADR is a second listing -----------------------------------------------------------

def test_a_hedged_adr_is_not_a_company_of_its_own():
    for name in ("Shell plc ADRhedged", "BP p.l.c. ADRhedged", "Toyota Motor Corporation ADRhedged", "Toyota Motor Corporation ADR hedged"):
        assert is_non_common_security(name), name
    # The unhedged listings, ordinary ADS lines and plain companies are untouched.
    for name in (SHELL, BP_ADS, "Toyota Motor Corporation American Depositary Shares", "Shell Midstream Partners, L.P. Common Units"):
        assert not is_non_common_security(name), name


def test_the_hedged_listing_and_the_ordinary_one_are_the_same_company():
    assert same_company("BP p.l.c. ADRhedged", BP_ADS)
    assert same_company("Toyota Motor Corporation ADRhedged", "Toyota Motor Corporation American Depositary Shares")
    assert company_key("BP p.l.c. ADRhedged") == company_key(BP_ADS)
    assert not same_company("Shell plc ADRhedged", "BP p.l.c. ADRhedged")


def public_node(name, ticker, cap=1e11):
    return Node(name=name, ticker=ticker, sector="Energy", industry="Oil & Gas Midstream", market_cap=cap, current_price=10.0)


def model_approved_disclosure(supplier, customer, share=10.0):
    return Edge(
        source_id=supplier.id, target_id=customer.id, dependency_type="Revenue Concentration", product=f"{share:g}% of revenue",
        confidence_score=0.9, source_url=URL, source_title="SEC EDGAR (10-K filed 2026-02-25; customer-concentration disclosure)",
        evidence_excerpt="Plains All American (PAA) 10-K filed 2026-02-25: BP p.l.c. and its subsidiaries accounted for approximately 10% of our revenues for the year ended December 31, 2025.",
        review_status="approved", review_note=CONSENSUS, revenue_share=share,
    )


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


def test_the_nightly_cleanup_retires_a_link_published_through_a_hedged_adr_and_keeps_the_real_one(pipeline_db):
    """PAA -> BP and PAA -> BPH were both on the site; the second is one fact through a listing nobody reads."""
    from audit_data_quality import audit_database, non_company_reason
    from cleanup_reviewed_edges import NON_COMPANY_NOTE, cleanup_reviewed_edges

    session = pipeline_db()
    plains = public_node("Plains All American Pipeline, L.P. Common Units representing limited partner interests", "PAA", 3e10)
    bp, bp_hedged = public_node(BP_ADS, "BP", 9e10), public_node("BP p.l.c. ADRhedged", "BPH", 1e9)
    session.add_all([plains, bp, bp_hedged])
    session.flush()
    real, hedged = model_approved_disclosure(plains, bp), model_approved_disclosure(plains, bp_hedged)
    session.add_all([real, hedged])
    session.commit()
    real_id, hedged_id = real.id, hedged.id
    assert "hedged-ADR line" in non_company_reason(session.get(Edge, hedged_id))
    assert non_company_reason(session.get(Edge, real_id)) is None
    session.close()

    cleanup_reviewed_edges()
    audit_database(fail_on_warnings=True)

    check = pipeline_db()
    assert check.get(Edge, real_id).review_status == "approved"
    dropped = check.get(Edge, hedged_id)
    assert dropped.review_status == "rejected" and dropped.review_note.startswith(NON_COMPANY_NOTE)
    check.close()


def test_a_person_who_approved_a_link_to_a_hedged_listing_is_not_overruled(pipeline_db):
    from cleanup_reviewed_edges import cleanup_reviewed_edges

    session = pipeline_db()
    plains, bp_hedged = public_node("Plains All American Pipeline, L.P. Common Units", "PAA", 3e10), public_node("BP p.l.c. ADRhedged", "BPH", 1e9)
    session.add_all([plains, bp_hedged])
    session.flush()
    edge = model_approved_disclosure(plains, bp_hedged)
    edge.review_note = "Human review (2026-12-07): approved. Checked by hand."
    session.add(edge)
    session.commit()
    edge_id = edge.id
    session.close()

    cleanup_reviewed_edges()

    check = pipeline_db()
    assert check.get(Edge, edge_id).review_status == "approved"
    check.close()
