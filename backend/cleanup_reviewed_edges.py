import re
from collections import defaultdict
from datetime import datetime, timezone

from audit_data_quality import (  # noqa: F401  (HELD_NOTE_PREFIX is re-exported for callers)
    HELD_NOTE_PREFIX,
    backwards_foundry_edge,
    concentration_share_problems,
    contested_reciprocal_edges,
    direction_contested,
    endpoint_label_as_product,
    evidence_problem,
    generic_word_entity_edge,
    has_invalid_dependency_label,
    has_non_supply_label,
    has_reversed_role_label,
    is_published,
    model_verdict,
    needs_human_confirmation,
    non_company_reason,
    share_class_duplicates,
    speculative_evidence,
)
from customer_concentration import (
    SUPPLIER_TITLE_MARKER,
    describe_share,
    implausible_share,
    share_stated_by_customer,
)
from sqlalchemy import or_

from database import SessionLocal
from customer_concentration import filer_documented_direction
from evidence_quality import (
    evidence_direction,
    evidence_support,
    has_hedged_product,
    has_usable_evidence,
    product_without_hedging,
    register_company_names,
    requires_source_evidence,
    unsupported_ai_evidence,
)
from models import Edge, Node

CONCENTRATION_TYPE = "Revenue Concentration"


def product_states_share(product, share):
    """The product text repeats the share ("26.6% of JAKK revenue"), so it goes when the share does."""
    return share is not None and re.search(rf"(?<![\d.]){re.escape(f'{share:g}')}\s?%", str(product or "")) is not None


def recheck_concentration_edges(session, counts):
    """Re-derive each stored concentration share from its own evidence sentence.

    The extractor is deterministic, so its rules can be tightened after the fact:
    a share paired wrongly in an earlier run (Howmet -> GE was published at 53%, the
    commercial-aerospace segment, when the sentence says GE is ~11%) is corrected
    here, and the decisions file re-applied at the start of the next run then
    carries the corrected value instead of restoring the old one. When the sentence
    names the customer but the figure is not its own (a joint figure, a range, a blank
    cell this year: Garmin distributes for Iridium, but "Marlink Group and Garmin, together
    represented approximately 10%") the share is cleared and the link stays. Evidence that no
    longer makes the company a customer with a share (a name that is really "Southern
    Region") sends the edge back to review. A person's verdict, share included, stands,
    except on a link they turned round: the share in the customer's own report is not one
    of the supplier's revenue.
    """
    # Any edge carrying a disclosed share, whatever the panel relabelled it to: ROKU's
    # 81% survived for days as "operational supply chain dependency".
    edges = session.query(Edge).filter(
        or_(Edge.dependency_type == CONCENTRATION_TYPE, Edge.revenue_share.is_not(None)),
        Edge.review_status != "rejected",
    ).all()
    if not edges:
        return
    problems = concentration_share_problems(session, edges)
    for edge in edges:
        filer, customer = edge.source_node, edge.target_node
        if not filer or not customer:
            continue
        if edge.revenue_share is not None and share_stated_by_customer(edge):
            # Reversing ORKT -> MSFT would otherwise publish "40% of MSFT revenue".
            clear_share(edge, counts, "concentration_share_cleared_reversed")
            continue
        problem = problems.get(edge)
        # Nobody has decided a waiting or model-approved link; a person's share is theirs.
        ours = needs_human_confirmation(edge) or edge.review_status == "pending"
        if problem and problem.action == "hold":
            if needs_human_confirmation(edge):
                hold_for_human(edge, counts, "concentration_unsupported", problem.reason)
            continue
        if problem and not ours:
            counts["concentration_share_left_to_a_person"] = counts.get("concentration_share_left_to_a_person", 0) + 1
        elif problem and problem.action == "correct":
            edge.revenue_share = problem.share
            edge.product = describe_share(problem.share, filer.ticker)
            counts["concentration_share_corrected"] = counts.get("concentration_share_corrected", 0) + 1
        elif problem:
            clear_share(edge, counts, "concentration_share_cleared")

        reason = implausible_share(edge.revenue_share, customer.market_cap)
        if reason and needs_human_confirmation(edge):
            # Held notes are skipped by the consensus review, so a human decides once
            # instead of the models re-approving what this step keeps holding.
            hold_for_human(edge, counts, "concentration_held_implausible", f"{reason}; a human must confirm this disclosure")


def clear_share(edge, counts, key):
    """Take the number off a link and out of its product text; the link stays."""
    if product_states_share(edge.product, edge.revenue_share):
        edge.product = edge.dependency_type
    edge.revenue_share = None
    counts[key] = counts.get(key, 0) + 1


def hold_for_human(edge, counts, key, reason):
    """Send an edge back for review with a note the consensus panel skips."""
    edge.review_status = "pending"
    edge.review_note = f"{HELD_NOTE_PREFIX} hold: {reason}."[:1000]
    edge.reviewed_at = None
    counts[key] = counts.get(key, 0) + 1


def hold_impossible_share_totals(session, counts):
    """A supplier cannot sell more than all of its revenue.

    ROKU published 81% to both Best Buy and Walmart, HLIT 175% across two customers: a
    combined figure ("Amazon, Best Buy and Walmart in total accounted for 81%") copied
    onto each named customer.
    """
    totals = defaultdict(list)
    for edge in session.query(Edge).filter(Edge.revenue_share.is_not(None)).all():
        if is_published(edge):
            totals[edge.source_id].append(edge)
    for group in totals.values():
        total = sum(edge.revenue_share or 0 for edge in group)
        if len(group) < 2 or total <= 100:
            continue
        for edge in group:
            if needs_human_confirmation(edge):
                hold_for_human(
                    edge, counts, "concentration_totals_over_100",
                    f"this supplier's disclosed shares total {total:.0f}% of its revenue, "
                    "which usually means a combined figure was copied onto each customer",
                )


def correct_foundry_direction(session, counts):
    """Store TSMC's foundry work as TSM -> customer, in the database itself.

    The export used to flip these while publishing, which hid the fix from the audit,
    produced INTC <-> TSM in both directions, and also flipped ASML's lithography
    machines into TSM -> ASML. Correcting the stored edge lets every later check see it.
    """
    for edge in session.query(Edge).filter(Edge.review_status != "rejected").all():
        if not backwards_foundry_edge(edge):
            continue
        mirror = (
            session.query(Edge)
            .filter(
                Edge.source_id == edge.target_id,
                Edge.target_id == edge.source_id,
                Edge.dependency_type == edge.dependency_type,
                Edge.id != edge.id,
            )
            .first()
        )
        if mirror is not None:
            # TSM -> X under this label already exists (and a human may have rejected
            # it); the backwards copy adds nothing either way.
            edge.review_status = "rejected"
            edge.review_note = f"Automated cleanup: backwards duplicate of TSMC foundry edge #{mirror.id}."
            edge.reviewed_at = datetime.now(timezone.utc)
            counts["foundry_duplicates_rejected"] = counts.get("foundry_duplicates_rejected", 0) + 1
            continue
        edge.source_id, edge.target_id = edge.target_id, edge.source_id
        counts["foundry_direction_corrected"] = counts.get("foundry_direction_corrected", 0) + 1
    session.flush()
    # The relationships still point at the old nodes until they are reloaded.
    session.expire_all()


def repair_hedged_products(session, counts):
    """A model's "Not specified ..., but likely ..." is not a product (TCX -> EchoStar)."""
    for edge in session.query(Edge).filter(Edge.review_status != "rejected").all():
        if not has_hedged_product(edge.product, edge.dependency_type):
            continue
        product = product_without_hedging(edge.product)
        if not product and edge.revenue_share is not None and edge.source_node is not None:
            product = describe_share(edge.revenue_share, edge.source_node.ticker)
        # The frontend hides a product equal to the relationship type.
        edge.product = product or edge.dependency_type
        counts["hedged_products_repaired"] = counts.get("hedged_products_repaired", 0) + 1


def repair_endpoint_products(session, counts):
    """An endpoint's industry is not a product (36 links read "Auto Parts", "Semiconductors")."""
    for edge in session.query(Edge).filter(Edge.review_status != "rejected").all():
        if not endpoint_label_as_product(edge):
            continue
        if edge.revenue_share is not None and edge.source_node is not None:
            edge.product = describe_share(edge.revenue_share, edge.source_node.ticker)
        else:
            # The frontend hides a product equal to the relationship type, so the
            # misleading line disappears instead of being replaced by a guess.
            edge.product = edge.dependency_type
        counts["industry_products_cleared"] = counts.get("industry_products_cleared", 0) + 1


def resolve_reciprocal_duplicates(session, counts):
    """One relationship published in both directions goes to a human.

    See audit_data_quality.contested_reciprocal_edges for which side is kept.
    """
    published = [edge for edge in session.query(Edge).all() if is_published(edge)]
    for edge in contested_reciprocal_edges(published):
        if edge.review_status != "approved":
            continue
        mirror = next(
            (other for other in published if other.source_id == edge.target_id and other.target_id == edge.source_id),
            None,
        )
        hold_for_human(
            edge, counts, "reciprocal_held",
            f"the opposite direction is also published (edge #{getattr(mirror, 'id', '?')}); "
            "a human must decide which direction is correct",
        )


EXCERPT_REJECTION_NOTE = "Automated cleanup: the evidence excerpt does not support this link"


def reopen_cleared_rejections(session, counts):
    """Send an automated evidence rejection back to a person once the rules clear it.

    The evidence rules get better; a link rejected under an older version (Elastic ->
    eBay, before "Elasticsearch" named Elastic; SSR Mining -> Bank of Montreal, before
    "16% sold to Bank of Montreal" was read) should not stay rejected when the current
    rules would keep it. It goes back to the review queue, never straight to the site,
    and a person's own rejection is never reopened.
    """
    rejected = session.query(Edge).filter(
        Edge.review_status == "rejected",
        Edge.review_note.like(f"{EXCERPT_REJECTION_NOTE}%"),
    ).all()
    for edge in rejected:
        verdict, reason = evidence_support(edge.evidence_excerpt, edge.source_node, edge.target_node)
        if verdict == "unsupported":
            continue
        if verdict == "backwards":
            reason = "the excerpt says the supply runs the other way"
        elif verdict == "named":
            direction, phrase = evidence_direction(edge.evidence_excerpt, edge.source_node, edge.target_node)
            reason = (
                f'the excerpt says the supply runs the other way ("{phrase[:150]}")' if direction == "backward"
                else "the current evidence rules no longer reject it"
            )
        hold_for_human(edge, counts, "reopened_after_rule_fix", f"reopened after an evidence-rule fix: {reason}")


HELD_VEHICLE_NOTE = "Automated cleanup: the site does not link funds, trusts, banks and other financial companies, REITs or blank-check companies"
VEHICLE_REJECTION = re.compile(
    rf"^(?:Ollama (?:consensus )?review: Non-operating financial vehicle or fund is not a useful|{re.escape(HELD_VEHICLE_NOTE)})"
)


def reopen_wrong_vehicle_rejections(session, counts):
    """Send a "non-operating vehicle" rejection back to the panel once neither end is one.

    The name test used to be a substring match, so " spac" read AST SpaceMobile, Space
    Exploration Technologies and MDA Space as blank-check companies and "Our Bond, Inc." as
    a bond: their links were rejected at 0.96 before any model saw them. Only a rejection
    whose whole reason was the vehicle rule is touched (a person's verdict, or a model's
    own rationale, never matches), and only when the current rule clears both companies.
    The edge goes back to pending without a hold note, so the nightly panel reviews it
    like any new link; nothing is approved here.
    """
    from review_edges_with_ollama import is_non_operating_vehicle  # imports the Ollama client; only this step needs it

    rejected = session.query(Edge).filter(
        Edge.review_status == "rejected",
        or_(
            Edge.review_note.like("Ollama%Non-operating financial vehicle%"),
            Edge.review_note.like(f"{HELD_VEHICLE_NOTE}%"),
        ),
    ).all()
    for edge in rejected:
        if not VEHICLE_REJECTION.match(str(edge.review_note or "")):
            continue
        if is_non_operating_vehicle(edge.source_node) or is_non_operating_vehicle(edge.target_node):
            continue
        edge.review_status = "pending"
        edge.review_note = (
            "Automated cleanup: reopened after a rule fix; neither company is a fund, ETF, trust, "
            "bond issue or blank-check company, so the review panel looks at this link again."
        )
        edge.reviewed_at = None
        counts["reopened_vehicle_rule_fix"] = counts.get("reopened_vehicle_rule_fix", 0) + 1


def reject_held_junk(session, counts):
    """Links waiting for a person that the rules reject without reading further.

    Hundreds of links were held before the evidence rules existed ("Evidence excerpt does
    not name both companies"); the ones whose excerpt is plainly junk, or whose other end
    is a fund or a bank, should not cost a person a click. Anything the rules find
    doubtful stays in the queue.
    """
    from review_edges_with_ollama import is_non_operating_vehicle  # imports the Ollama client; only this step needs it

    # The pipeline's session does not autoflush; without this the query cannot see the
    # holds made earlier in this same run.
    session.flush()
    held = session.query(Edge).filter(
        Edge.review_status == "pending",
        Edge.review_note.like(f"{HELD_NOTE_PREFIX}%"),
    ).all()
    for edge in held:
        # The review step rejects these before it holds anything; the ones held before it
        # did (34 for an excerpt that named one company, 5 for backward wording) are the
        # backlog. A person's verdict is never pending, so none is touched here.
        vehicles = [node for node in (edge.source_node, edge.target_node) if is_non_operating_vehicle(node)]
        if vehicles:
            names = ", ".join(f"{node.ticker} {node.name}" for node in vehicles)
            edge.review_status = "rejected"
            edge.review_note = f"{HELD_VEHICLE_NOTE}: {names}."[:1000]
            edge.reviewed_at = datetime.now(timezone.utc)
            counts["rejected_held_vehicle"] = counts.get("rejected_held_vehicle", 0) + 1
            continue
        if not requires_source_evidence(edge.source_url) or filer_documented_direction(edge):
            continue
        if not has_usable_evidence(edge.evidence_excerpt):
            continue  # missing evidence is not junk evidence; a person can find a source
        verdict, reason = evidence_support(edge.evidence_excerpt, edge.source_node, edge.target_node)
        if verdict == "unsupported":
            edge.review_status = "rejected"
            edge.review_note = f"Automated cleanup: the evidence excerpt does not support this link ({reason})."[:1000]
            edge.reviewed_at = datetime.now(timezone.utc)
            counts["rejected_held_junk"] = counts.get("rejected_held_junk", 0) + 1


SUPPLIER_REJECTION_NOTE = "Automated cleanup: the filing sentence does not support this supplier link"
NON_COMPANY_NOTE = "Automated cleanup: a warrant, preferred or rights line, or a second listing of the same company, is not a company to link"
DUPLICATE_LISTING_NOTE = "Automated cleanup: repeats a link through another listing of the same company"


def supplier_statement_edges(session, status_filter):
    return session.query(Edge).filter(Edge.source_title.like(f"%{SUPPLIER_TITLE_MARKER}%"), status_filter).all()


def recheck_supplier_statements(session, counts):
    """Read every stored supplier statement again with the current rules.

    The reader gets stricter (a drug partner, a sales channel, "DoW" read as Dow were all
    published); links made under older rules fall out here without anyone clicking through
    them. A person's verdict stands, and a link a later rule fix supports again is reopened
    for a person, never put straight back on the site.
    """
    live = supplier_statement_edges(session, Edge.review_status != "rejected")
    rejected = supplier_statement_edges(session, Edge.review_status == "rejected")
    rejected = [edge for edge in rejected if str(edge.review_note or "").startswith(SUPPLIER_REJECTION_NOTE)]
    if not (live or rejected):
        return
    from auto_discover_edges import build_supplier_index, clean_company_name  # heavy module; import lazily
    from supplier_dependence import supplier_statement_problem

    # The index discovery reads filings with, private companies included: a statement naming one
    # must survive this re-read exactly as one naming a listed company does.
    index = build_supplier_index(session)
    for edge in live:
        if not needs_human_confirmation(edge) and edge.review_status != "pending":
            continue  # a person approved it
        if str(edge.review_note or "").startswith("Human review"):
            continue
        reason = supplier_statement_problem(edge, index, clean_company_name)
        if reason:
            edge.review_status = "rejected"
            edge.review_note = f"{SUPPLIER_REJECTION_NOTE} ({reason})."[:1000]
            edge.reviewed_at = datetime.now(timezone.utc)
            counts["rejected_supplier_statement"] = counts.get("rejected_supplier_statement", 0) + 1
    for edge in rejected:
        if non_company_reason(edge):
            continue  # rejected for that reason too, and that does not clear
        if supplier_statement_problem(edge, index, clean_company_name) is None:
            hold_for_human(edge, counts, "reopened_supplier_statement",
                           "reopened after a supplier-statement rule fix: the current rules support it")


def reject_non_company_edges(session, counts):
    """A warrant, a preferred line or a right is not a company, and a company is not its own supplier."""
    for edge in session.query(Edge).filter(Edge.review_status != "rejected").all():
        if not (needs_human_confirmation(edge) or edge.review_status == "pending"):
            continue
        if str(edge.review_note or "").startswith("Human review") or "Manual" in (edge.source_url or ""):
            continue
        reason = non_company_reason(edge)
        if reason:
            edge.review_status = "rejected"
            edge.review_note = f"{NON_COMPANY_NOTE} ({reason})."[:1000]
            edge.reviewed_at = datetime.now(timezone.utc)
            counts["rejected_non_company"] = counts.get("rejected_non_company", 0) + 1


def resolve_share_class_duplicates(session, counts):
    """One link published through two listings of a company (GOOG and GOOGL) keeps one."""
    published = [edge for edge in session.query(Edge).all() if is_published(edge)]
    for edge, kept in share_class_duplicates(published):
        edge.review_status = "rejected"
        edge.review_note = f"{DUPLICATE_LISTING_NOTE} (edge #{kept.id})."
        edge.reviewed_at = datetime.now(timezone.utc)
        counts["rejected_duplicate_listing"] = counts.get("rejected_duplicate_listing", 0) + 1


def cleanup_reviewed_edges():
    session = SessionLocal()
    counts = {"rejected_non_supply": 0, "rejected_unsupported_ai": 0, "pending_role_labels": 0}
    try:
        register_company_names(session.query(Node.ticker, Node.name).filter(Node.ticker.is_not(None)).all())
        reopen_cleared_rejections(session, counts)
        session.flush()
        reopen_wrong_vehicle_rejections(session, counts)
        session.flush()
        # Whose links are they? Companies first, then their statements, then repeats.
        reject_non_company_edges(session, counts)
        session.flush()
        recheck_supplier_statements(session, counts)
        session.flush()
        resolve_share_class_duplicates(session, counts)
        session.flush()
        # Direction first: the reciprocal check must see the corrected foundry edges.
        correct_foundry_direction(session, counts)
        recheck_concentration_edges(session, counts)
        session.flush()
        # Before the industry check: "Specialty Chemicals (specific product not mentioned)" is ODC's industry.
        repair_hedged_products(session, counts)
        repair_endpoint_products(session, counts)
        resolve_reciprocal_duplicates(session, counts)
        hold_impossible_share_totals(session, counts)
        approved_edges = session.query(Edge).filter(Edge.review_status == "approved").all()
        for edge in approved_edges:
            if not str(edge.evidence_excerpt or "").strip():
                # Six links were published with a citation but no excerpt at all.
                hold_for_human(edge, counts, "pending_missing_evidence",
                               "published without an evidence excerpt; a human must confirm the source")
                continue
            if unsupported_ai_evidence(edge.source_url, edge.evidence_excerpt):
                edge.review_status = "rejected"
                edge.review_note = "Automated cleanup: AI-derived relationship has no usable source excerpt."
                edge.reviewed_at = datetime.now(timezone.utc)
                counts["rejected_unsupported_ai"] += 1
                continue

            if has_non_supply_label(
                edge.dependency_type,
                edge.product,
                edge.evidence_excerpt,
                edge.review_note,
            ) or has_invalid_dependency_label(edge.dependency_type):
                edge.review_status = "rejected"
                edge.review_note = (
                    f"Automated cleanup: '{edge.dependency_type or edge.product}' "
                    "is not an operational supply-chain relationship."
                )[:1000]
                edge.reviewed_at = datetime.now(timezone.utc)
                counts["rejected_non_supply"] += 1
                continue

            if has_reversed_role_label(edge.dependency_type):
                edge.review_status = "pending"
                edge.review_note = (
                    f"Automated cleanup: '{edge.dependency_type}' is a role label, "
                    "not a supply-chain dependency type."
                )[:1000]
                edge.reviewed_at = None
                counts["pending_role_labels"] += 1
                continue

            if speculative_evidence(edge):
                edge.review_status = "rejected"
                edge.review_note = "Automated cleanup: relationship evidence is speculative, not verified."
                edge.reviewed_at = datetime.now(timezone.utc)
                counts.setdefault("rejected_speculative", 0)
                counts["rejected_speculative"] += 1
                continue

            if direction_contested(edge) and model_verdict(edge):
                # Held, not merely pending: an "Automated cleanup" note put the edge back
                # in the review queue, the panel approved it again, and this step demoted
                # it again - the same four edges, every day.
                hold_for_human(edge, counts, "pending_wrong_direction",
                               "the approving model's own rationale says the direction is backwards")
                continue

            if generic_word_entity_edge(edge) and model_verdict(edge):
                hold_for_human(edge, counts, "pending_generic_entity",
                               "a company was matched from a place or generic word in the excerpt, not its name")
                continue

            problem = evidence_problem(edge)
            if problem:
                verdict, reason = problem
                if verdict == "unsupported":
                    edge.review_status = "rejected"
                    edge.review_note = f"Automated cleanup: the evidence excerpt does not support this link ({reason})."[:1000]
                    edge.reviewed_at = datetime.now(timezone.utc)
                    counts["rejected_unsupported_excerpt"] = counts.get("rejected_unsupported_excerpt", 0) + 1
                else:
                    hold_for_human(edge, counts, f"pending_excerpt_{verdict}", reason)

        reject_held_junk(session, counts)
        session.commit()
        print("Reviewed edge cleanup:", counts)
    finally:
        session.close()


if __name__ == "__main__":
    cleanup_reviewed_edges()
