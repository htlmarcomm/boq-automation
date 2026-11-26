"""The plain-language mapping logic document (mapping_logic.md): read by the AI with every line, and
translated into engine rules when it changes. The AI itself is faked here; what is tested is what the
system does with the document and with what the AI answers."""
import json

import pytest

from app.core.config import get_settings
from app.services.ai_matching import claude_evaluator, logic_doc, providers, rules
from app.services.ai_matching.claude_evaluator import AIUnavailable
from app.services.ai_matching.logic_doc import CompiledLogic, CompiledRule

from test_mapping_rules import engine, idx, line, picks  # noqa: F401  (idx is a fixture)


def rule(**kw) -> CompiledRule:
    base = dict(id="hauling", name="Hauling means lifting", source="Hauling is lifting and shifting",
                trigger=r"\bHAULING\b", unless="", blocked_by="", confirmed_by="", assumed_note="",
                activities=["installation"], default_activities=[], queries=["LIFTING SHIFTING"], words=["LIFTING", "SHIFTING"],
                implies=[], services=[], require=r"\bLIFTING\b|\bSHIFTING\b", forbid="", forbid_unless_line="",
                work=True, work_type="Lowside Installation")
    base.update(kw)
    return CompiledRule(**base)


@pytest.fixture
def doc(tmp_path, monkeypatch):
    """A document in a temporary place, a fake AI, and a count of its calls."""
    settings = get_settings()
    path = tmp_path / "mapping_logic.md"
    monkeypatch.setattr(settings, "mapping_logic_path", str(path))
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "storage")
    logic_doc._memo.clear()
    state = {"calls": 0, "answer": CompiledLogic(rules=[rule()], guidance_only=[], questions=[])}

    def fake_complete(mode, system, user, schema):
        state["calls"] += 1
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"]

    monkeypatch.setattr(providers, "complete", fake_complete)

    def write(body: str) -> None:
        path.write_text(body, encoding="utf-8")

    state["write"] = write
    yield state
    logic_doc._memo.clear()


def test_a_document_with_only_notes_changes_nothing(doc):
    doc["write"]("<!-- how to use this file -->\n\n# Mapping logic\n<!-- nothing yet -->")
    assert logic_doc.text() == "# Mapping logic"
    doc["write"]("<!-- only a note -->")
    doc["calls"] = 0
    assert logic_doc.prompt_section() == ""
    assert logic_doc.ensure_compiled("claude") == "" and doc["calls"] == 0
    assert claude_evaluator.system_prompt() == claude_evaluator.SYSTEM
    assert rules.active_rules() == rules._load("", "")


def test_a_missing_document_is_fine(doc):
    assert logic_doc.text() == "" and logic_doc.prompt_section() == ""
    assert claude_evaluator.system_prompt() == claude_evaluator.SYSTEM


def test_the_ai_is_told_the_document_with_every_provider_prompt(doc):
    doc["write"]("- Hauling means lifting and shifting.\n<!-- private note -->")
    prompt = claude_evaluator.system_prompt()
    assert prompt.startswith(claude_evaluator.SYSTEM)
    assert "Hauling means lifting and shifting." in prompt and "private note" not in prompt
    assert "never overrides" in prompt  # the hard checks stay in force


def test_editing_the_document_changes_the_prompt_without_a_restart(doc):
    doc["write"]("- First version.")
    assert "First version" in claude_evaluator.system_prompt()
    doc["write"]("- Second version, now longer.")
    prompt = claude_evaluator.system_prompt()
    assert "Second version" in prompt and "First version" not in prompt


def test_the_document_is_translated_once_and_again_only_when_edited(doc):
    doc["write"]("- Hauling means lifting and shifting.")
    assert logic_doc.ensure_compiled("claude") == "" and doc["calls"] == 1
    assert [r["id"] for r in logic_doc.compiled()["rules"]] == ["doc_hauling"]
    assert logic_doc.ensure_compiled("claude") == "" and doc["calls"] == 1  # unchanged: no second call
    doc["write"]("- Hauling means lifting and shifting. Also for cranes.")
    assert logic_doc.ensure_compiled("claude") == "" and doc["calls"] == 2


def test_a_translated_rule_changes_what_the_engine_finds(doc, idx):  # noqa: F811
    before = engine(idx).match_line(line("Hauling of equipment to site"))
    assert "CO-L01" not in picks(before)
    doc["write"]("- Hauling means lifting and shifting.")
    logic_doc.ensure_compiled("claude")
    ids = [r.id for r in rules.active_rules()]
    assert ids[: len(rules.DEFAULT_RULES)] == [r.id for r in rules.DEFAULT_RULES]  # built-in logic first, intact
    assert ids[-1] == "doc_hauling"
    after = engine(idx).match_line(line("Hauling of equipment to site"))
    assert "doc_hauling" in after.rules and picks(after) == ["CO-L01"]
    # the built-in logic is unchanged beside it
    assert picks(engine(idx).match_line(line("Loading / Unloading"))) == ["CO-L01"]


def test_a_translated_rule_never_replaces_a_built_in_one(doc):
    doc["write"]("- Dismantling is supply.")
    doc["answer"] = CompiledLogic(rules=[rule(id="dismantling", name="Mine", trigger=r"\bDISMANTLING\b")],
                                  guidance_only=[], questions=[])
    logic_doc.ensure_compiled("claude")
    by_id = {r.id: r for r in rules.active_rules()}
    assert by_id["dismantling"].name == "Dismantling work"  # the default stands
    assert by_id["doc_dismantling"].name == "Mine"  # the document's own rule sits beside it


def test_unusable_rules_are_dropped_and_reported_not_applied(doc):
    doc["write"]("- Several statements.")
    doc["answer"] = CompiledLogic(rules=[
        rule(id="good"),
        rule(id="broken", name="Broken", trigger="("),
        rule(id="lower", name="Lower", trigger=r"\bhauling\b"),
        rule(id="empty", name="Empty", trigger=r"\bHAULING\b|"),
        rule(id="runaway", name="Runaway", trigger=r"(A+)+B"),
        rule(id="bare", name="Bare", trigger=""),
    ], guidance_only=["Prefer BMS thermostats inside BMS sections"], questions=["Which size is 'large'?"])
    logic_doc.ensure_compiled("claude")
    c = logic_doc.compiled()
    assert [r["id"] for r in c["rules"]] == ["doc_good"]
    assert len(c["dropped"]) == 5
    assert c["guidance_only"] and c["questions"]
    assert [r.id for r in rules.active_rules()][-1] == "doc_good"


def test_activities_and_services_are_limited_to_what_the_engine_knows(doc):
    doc["write"]("- Odd.")
    doc["answer"] = CompiledLogic(rules=[rule(activities=["installation", "demolition"], services=["WATER", "STEAM"],
                                              work_type="Imaginary Type")], guidance_only=[], questions=[])
    logic_doc.ensure_compiled("claude")
    r = logic_doc.compiled()["rules"][0]
    assert r["activities"] == ["installation"] and r["services"] == ["WATER"] and r["work_type"] == ""


def test_an_unavailable_ai_leaves_matching_working(doc, idx):  # noqa: F811
    doc["write"]("- Hauling means lifting and shifting.")
    doc["answer"] = AIUnavailable("rate limited")
    warning = logic_doc.ensure_compiled("claude")
    assert "rate limited" in warning and logic_doc.compiled() == {}
    assert [r.id for r in rules.active_rules()] == [r.id for r in rules.DEFAULT_RULES]
    assert picks(engine(idx).match_line(line("Loading / Unloading"))) == ["CO-L01"]
    assert "Hauling means" in claude_evaluator.system_prompt()  # the AI still reads the text
    doc["answer"] = CompiledLogic(rules=[rule()], guidance_only=[], questions=[])
    assert logic_doc.ensure_compiled("claude") == "" and logic_doc.compiled()  # a later run retries


def test_without_an_ai_provider_the_document_is_not_translated(doc):
    doc["write"]("- Hauling means lifting and shifting.")
    assert "no AI provider" in logic_doc.ensure_compiled("mock") and doc["calls"] == 0


def test_a_stale_translation_is_never_used_for_a_changed_document(doc):
    doc["write"]("- Hauling means lifting and shifting.")
    logic_doc.ensure_compiled("claude")
    doc["write"]("- Something else entirely.")
    assert logic_doc.compiled() == {} and logic_doc.compiled_json() == ""
    assert "doc_hauling" not in [r.id for r in rules.active_rules()]


def test_the_environment_override_still_applies_after_the_document(doc, monkeypatch):
    doc["write"]("- Hauling means lifting and shifting.")
    logic_doc.ensure_compiled("claude")
    monkeypatch.setattr(get_settings(), "mapping_rules_json", json.dumps([{"id": "doc_hauling", "enabled": False}]))
    assert "doc_hauling" not in [r.id for r in rules.active_rules()]
    monkeypatch.setattr(get_settings(), "mapping_rules_json", "not json")
    assert rules.active_rules()[-1].id == "doc_hauling"  # a broken override keeps the rules before it


# ---- through the real provider SDKs (fake HTTP servers): the document reaches the AI, and translation works
LOGIC = CompiledLogic(rules=[rule()], guidance_only=["Prefer BMS thermostats"], questions=[])


def test_gemini_gets_the_document_and_translates_it(doc, monkeypatch):
    import json as _json

    from test_gemini_provider import ANSWER, fake_client

    from app.services.ai_matching import gemini_evaluator

    doc["write"]("- Hauling means lifting and shifting.")
    seen = {}
    monkeypatch.setattr(gemini_evaluator, "_shared_client", lambda *a: fake_client(_json.dumps(ANSWER), seen=seen))
    gemini_evaluator.evaluate({"sales_line": "x"})
    assert "Hauling means lifting and shifting." in _json.dumps(seen["systemInstruction"])
    seen.clear()
    monkeypatch.setattr(gemini_evaluator, "_shared_client", lambda *a: fake_client(LOGIC.model_dump_json(), seen=seen))
    out = gemini_evaluator.complete("translate", "<mapping_logic>x</mapping_logic>", CompiledLogic)
    assert out.rules[0].id == "hauling" and "translate" in _json.dumps(seen["systemInstruction"])
    assert "guidance_only" in _json.dumps(seen["generationConfig"]["responseJsonSchema"])


def test_openai_gets_the_document_and_translates_it(doc, monkeypatch):
    import json as _json

    from test_openai_provider import ANSWER, fake_client

    from app.services.ai_matching import openai_evaluator

    doc["write"]("- Hauling means lifting and shifting.")
    seen = {}
    monkeypatch.setattr(openai_evaluator, "_shared_client", lambda *a: fake_client(_json.dumps(ANSWER), seen=seen))
    openai_evaluator.evaluate({"sales_line": "x"})
    assert "Hauling means lifting and shifting." in seen["messages"][0]["content"]
    monkeypatch.setattr(openai_evaluator, "_shared_client", lambda *a: fake_client(LOGIC.model_dump_json(), seen=seen))
    out = openai_evaluator.complete("translate", "<mapping_logic>x</mapping_logic>", CompiledLogic)
    assert out.rules[0].id == "hauling" and seen["messages"][0]["content"] == "translate"
    assert seen["response_format"]["json_schema"]["strict"] is True  # the schema is accepted in strict mode


def test_claude_gets_the_document_and_translates_it(doc, monkeypatch):
    from types import SimpleNamespace

    from app.services.ai_matching.claude_evaluator import ClaudeLineResult, ClaudeRequirements

    doc["write"]("- Hauling means lifting and shifting.")
    seen = []
    empty = ClaudeLineResult(requirements=ClaudeRequirements(equipment_or_component="x", activities=[],
                                                             additional_requirements=[]),
                             selections=[], unresolved=[], needs_review=False)

    class Messages:
        def parse(self, **kw):
            seen.append(kw)
            parsed = LOGIC if kw["output_format"] is CompiledLogic else empty
            return SimpleNamespace(stop_reason="end_turn", parsed_output=parsed)

    client = SimpleNamespace(beta=SimpleNamespace(messages=Messages()))
    claude_evaluator.evaluate({"sales_line": "x"}, client)
    assert "Hauling means lifting and shifting." in seen[0]["system"]
    monkeypatch.setattr(claude_evaluator, "_shared_client", lambda *a: client)
    out = claude_evaluator.complete("translate", "<mapping_logic>x</mapping_logic>", CompiledLogic)
    assert out.rules[0].id == "hauling" and seen[1]["system"] == "translate"
