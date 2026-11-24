from types import SimpleNamespace as D

from app.services.gaps import classify, summarize


def d(status, unmatched=(), notes=(), candidates=(), id=1):
    return D(id=id, row_number=id, description="x", status=status, unmatched=list(unmatched), notes=list(notes),
             candidates=list(candidates))


def test_causes():
    assert classify(d("incomplete")) == ["unit_qty_missing"]
    assert classify(d("matched")) == [] and classify(d("approved")) == []
    assert classify(d("scope_review", notes=["The line does not say which equipment or system its SITC covers"])) == ["unclear_description"]
    assert classify(d("scope_review")) == ["scope_review"]
    near = "Pipe [Lowside Supply]: no reliable Item Master match (closest: GI PIPE 25 MM, score 31)"
    assert classify(d("unmatched", [near])) == ["weak_match"]
    assert classify(d("unmatched", ["Pipe [Lowside Supply]: no reliable Item Master match"])) == ["no_master_record"]
    assert classify(d("unmatched", candidates=[{"decision": "rejected"}])) == ["weak_match"]
    assert classify(d("unmatched")) == ["no_master_record"]


def test_summary_groups_and_counts():
    out = summarize([d("unmatched", id=1), d("unmatched", id=2), d("incomplete", id=3), d("approved", id=4)])
    assert out["total"] == 3
    assert {g["code"]: g["count"] for g in out["groups"]} == {"no_master_record": 2, "unit_qty_missing": 1}
