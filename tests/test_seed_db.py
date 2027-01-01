import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import seed_db  # noqa: E402
from models import Base, Node  # noqa: E402


def asset(symbol, name, exchange="NASDAQ", marginable=True, tradable=True, **extra):
    # A real UUID: alpaca-py validates the id, and a made-up one would fail the library check below for the wrong reason.
    return {"id": str(uuid.uuid5(uuid.NAMESPACE_DNS, symbol)), "class": "us_equity", "symbol": symbol, "name": name, "exchange": exchange,
            "status": "active", "marginable": marginable, "tradable": tradable, "shortable": True, "easy_to_borrow": True,
            "fractionable": True, **extra}


# What Alpaca returned on 2026-10-31: ordinary assets plus ones on the new Texas Stock Exchange.
PAYLOAD = [
    asset("AAPL", "Apple Inc. Common Stock"),
    asset("TXNC", "Texan Example Corp Common Stock", exchange="TXSE"),
    asset("MSFT", "Microsoft Corporation Common Stock"),
    asset("TXDL", "Dual Listed Example Inc.", exchange="TXSE"),
]


# An exchange code nobody has heard of yet, as TXSE was on 2026-10-31.
UNKNOWN = asset("NEWV", "New Venue Example Inc.", exchange="NEWEX")


def test_an_asset_on_an_unknown_exchange_is_skipped_not_fatal():
    nodes, skipped = seed_db.new_company_nodes([*PAYLOAD, UNKNOWN], set())
    assert [node.ticker for node in nodes] == ["AAPL", "TXNC", "MSFT", "TXDL"]
    assert skipped == {"NEWEX": 1}


def test_companies_that_moved_to_the_texas_exchange_are_kept():
    """Energy Transfer and USA Compression moved from NYSE to TXSE; a database re-seeded without them
    lost ET -> BP, Caterpillar -> USAC and Cummins -> USAC, all reviewed and approved."""
    # As Alpaca returned them on 2027-01-01: every one of them marked not marginable.
    assets = [
        asset(symbol, name, exchange="TXSE", marginable=False)
        for symbol, name in (
            ("ET", "Energy Transfer LP Common Units"),
            ("SUN", "Sunoco LP Common Units"),
            ("SUNC", "SunocoCorp LLC Common Units"),
            ("USAC", "USA Compression Partners, LP Common Units"),
            ("DDS", "Dillard's, Inc. Class A Common Stock"),
            ("DDT", "Dillard's, Inc. 7.50% Capital Securities"),
            ("ET-PI", "Energy Transfer LP Preferred Units"),
        )
    ]
    nodes, skipped = seed_db.new_company_nodes(assets, set())
    assert [node.ticker for node in nodes] == ["ET", "SUN", "SUNC", "USAC", "DDS"]
    assert skipped == {}


def test_a_second_listing_under_a_tracked_name_stays_out_on_later_nights():
    assets = [asset("TWNB", "Twin Example Inc."), asset("TWNA", "Twin Example Inc.")]
    first, _ = seed_db.new_company_nodes(assets, set())
    assert [node.ticker for node in first] == ["TWNB"]
    # Whichever order Alpaca lists them in.
    for listing in (assets, assets[::-1]):
        assert seed_db.new_company_nodes(listing, {"TWNB"})[0] == []


def test_a_new_ticker_for_a_company_whose_old_one_is_gone_is_added():
    nodes, _ = seed_db.new_company_nodes([asset("NEWT", "Renamed Example Inc.")], {"OLDT"})
    assert [node.ticker for node in nodes] == ["NEWT"]


def test_the_library_would_have_rejected_the_whole_list():
    """Why the seeder asks for raw data: alpaca-py's strict model refuses an exchange it does not know and
    takes every other asset down with it. If a library upgrade learns TXSE this test may be deleted."""
    from typing import List

    from alpaca.trading.models import Asset
    from pydantic import TypeAdapter, ValidationError

    try:
        TypeAdapter(List[Asset]).validate_python(PAYLOAD)
    except ValidationError as error:
        assert "TXSE" in str(error)
    else:
        pytest.skip("alpaca-py now accepts TXSE; the raw-data path is still correct but no longer needed")


@pytest.mark.parametrize(
    ("entry", "kept"),
    [
        (asset("BRK.B", "Berkshire Hathaway Class B"), False),
        (asset("RDS-A", "Dash Class A"), False),
        (asset("OTCX", "Over The Counter Inc.", exchange="OTC"), False),
        (asset("EMPT", "Empty Exchange Inc.", exchange=""), False),
        (asset("NONE", "No Exchange Inc.", exchange=None), False),
        (asset("NOMG", "Not Marginable Inc.", marginable=False), False),
        (asset("NOTR", "Not Tradable Inc.", tradable=False), False),
        (asset("NYNM", "New York Example Inc. Common Stock", exchange="NYSE", marginable=False), False),
        (asset("TXNT", "Texas Example Inc. Common Stock", exchange="TXSE", tradable=False), False),
        (asset("NYSX", "New York Example Inc.", exchange="NYSE"), True),
        (asset("ARCX", "Arca Example ETF", exchange="ARCA"), True),
        (asset("BTSX", "Bats Example Inc.", exchange="BATS"), True),
    ],
)
def test_the_existing_filters_are_unchanged(entry, kept):
    nodes, _ = seed_db.new_company_nodes([entry], set())
    assert bool(nodes) is kept


def test_existing_tickers_and_repeated_names_are_not_added_twice():
    assets = [asset("AAPL", "Apple Inc."), asset("NEWX", "New Example Inc."), asset("NEWY", "New Example Inc."), asset("NEWZ", "Another Inc.")]
    nodes, _ = seed_db.new_company_nodes(assets, {"AAPL"})
    assert [node.ticker for node in nodes] == ["NEWX", "NEWZ"]


@pytest.mark.parametrize("junk", [None, "AAPL", 7, [], {}, {"symbol": "ONLYSYM"}, {"name": "Only A Name"}, {"symbol": "", "name": "x"}])
def test_malformed_entries_are_skipped(junk):
    nodes, _ = seed_db.new_company_nodes([junk, asset("GOOD", "Good Inc.")], set())
    assert [node.ticker for node in nodes] == ["GOOD"]


def test_new_nodes_are_public_companies_awaiting_their_sector():
    node = seed_db.new_company_nodes([asset("AAPL", "Apple Inc.")], set())[0][0]
    assert (node.entity_type, node.sector, node.name) == ("Company", "Pending Update", "Apple Inc.")


class FakeClient:
    """Stands in for TradingClient: refuses to parse like the real library unless asked for raw data."""

    created_with = None

    def __init__(self, api_key, secret_key, paper=True, raw_data=False, **_):
        type(self).created_with = {"paper": paper, "raw_data": raw_data}
        self.raw_data = raw_data

    def get_all_assets(self, _request):
        if not self.raw_data:
            raise ValueError("10 validation errors for list[Asset]: exchange Input should be ... input_value='TXSE'")
        return [*PAYLOAD, UNKNOWN]


def test_the_whole_seeding_run_survives_a_new_exchange(monkeypatch, capsys):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(seed_db, "SessionLocal", factory)
    monkeypatch.setattr(seed_db, "TradingClient", FakeClient)
    monkeypatch.setattr(seed_db, "get_alpaca_credentials", lambda: ("key", "secret"))

    seed_db.seed_database_from_alpaca()

    assert FakeClient.created_with == {"paper": True, "raw_data": True}
    assert sorted(ticker for (ticker,) in factory().query(Node.ticker)) == ["AAPL", "MSFT", "TXDL", "TXNC"]
    assert "Skipped assets on exchanges outside NASDAQ/NYSE/ARCA/BATS/TXSE: NEWEX 1." in capsys.readouterr().out
    seed_db.seed_database_from_alpaca()  # a second night adds nothing and does not fail
    assert factory().query(Node).count() == 4


def test_a_real_failure_still_stops_the_run(monkeypatch):
    class Broken(FakeClient):
        def get_all_assets(self, _request):
            raise RuntimeError("Alpaca is down")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(seed_db, "SessionLocal", sessionmaker(bind=engine, autoflush=False))
    monkeypatch.setattr(seed_db, "TradingClient", Broken)
    monkeypatch.setattr(seed_db, "get_alpaca_credentials", lambda: ("key", "secret"))
    with pytest.raises(RuntimeError):
        seed_db.seed_database_from_alpaca()  # exits non-zero so a pipeline does not export an unseeded graph


def run_metrics_step(tmp_path, database_ready, seeder_works):
    """Run the workflow's "Update Market Metrics" shell as Actions does (bash -e), with a stand-in
    interpreter that records which scripts were started."""
    workflow = (ROOT / ".github" / "workflows" / "gpu_pipeline.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Update Market Metrics", 1)[1].split("\n      - name:", 1)[0]
    script = textwrap.dedent(step.split("        run: |\n", 1)[1])
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> calls.log\n'
        'case "$1" in\n'
        f"  */db_health.py) exit {0 if database_ready else 1} ;;\n"
        "  */db_snapshot.py) exit 1 ;;\n"
        f"  */seed_db.py) exit {0 if seeder_works else 1} ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)
    calls = [line.split()[0].rsplit("/", 1)[-1] for line in (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()]
    return result, calls


def test_the_scheduled_run_adds_new_listings_to_a_database_it_already_has(tmp_path):
    result, calls = run_metrics_step(tmp_path, database_ready=True, seeder_works=True)
    assert result.returncode == 0, result.stderr
    assert calls == ["db_health.py", "seed_db.py", "seed_private_companies.py", "update_metrics.py"]
    assert "::warning" not in result.stdout


def test_a_failed_listing_refresh_does_not_cost_the_publish(tmp_path):
    result, calls = run_metrics_step(tmp_path, database_ready=True, seeder_works=False)
    assert result.returncode == 0, result.stderr
    assert calls[-1] == "update_metrics.py"
    assert "::warning title=Company universe not refreshed::" in result.stdout


def test_a_failed_first_seeding_still_stops_the_run(tmp_path):
    result, calls = run_metrics_step(tmp_path, database_ready=False, seeder_works=False)
    assert result.returncode != 0
    assert "update_metrics.py" not in calls
