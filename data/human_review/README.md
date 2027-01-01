# Review-page decisions

Each JSON file here is one review session from `docs/review.html`
(https://kdigitalsystems.github.io/Hephaestus/review.html). The page opens it as a
pull request; once merged, the next pipeline run applies it with
`backend/apply_human_review.py` as a human verdict and records it in
`data/edge_review_decisions.json`.

```json
{
  "reviewed_on": "2026-09-29",
  "decisions": [
    {"edge_id": 2981, "source_ticker": "SNX", "target_ticker": "AAPL", "type": "Supply Chain", "action": "reverse", "note": ""}
  ]
}
```

`action` is `approve`, `reject` or `reverse`. Applying a file twice changes nothing,
and files apply in name order, so a later session overrides an earlier one. CI checks
every file with `python3 backend/apply_human_review.py --check`.

An `approve` or a `reverse` may also carry `"set_type"`, the label to publish the link
under (at most 80 characters, and not a role or partnership label). A backwards link's
label was written for the wrong supplier, so a reversal usually needs one. To correct
the label of a link an earlier session approved, add `set_type` to that session's own
entry: a later file that relabels it would leave the earlier entry unable to find the edge.
