"""The matching pipeline: requirement > rules > filter > retrieve > score > decide > validate."""
import re
import threading
from dataclasses import dataclass, field

from app.core.cost_sheets import REGISTRY
from app.services.boq_parser.parser import SalesLine
from app.services.item_master.normalize import canon, joined_models, model_base, norm_model, stem
from app.services.item_master.processor import Component
from app.services.validation import validator

from app.services.item_master import exclusions

from . import confidence, providers
from . import rules as mapping_rules
from .claude_evaluator import AIUnavailable
from .requirements import Requirement, ScopeItem, build_requirement, precedent_key, rebuild_scope_items, split_clauses
from .retrieval import MasterIndexes
from .scorer import STRONG_HISTORY, Scored, history_strength, identity_tokens, score_candidate

AI_UNAVAILABLE_FLAG = "AI matching was unavailable, so this was chosen by rule scoring"
MODEL_NOT_FOUND = ("Exact model {models} is not in the Item Master under {target}; "
                   "this is the closest alternative, for review only")
MIN_SELECT_SCORE = 45  # below this a scope item is reported unmatched, not guessed
# The master has few installation items, so near-misses are common there; a gap is safer.
MIN_INSTALL_SCORE = 48  # installation records are short and generic ("INSTALLATION OF BRACKET"); below the
# confidence threshold they still go to review, so a lower floor only means a suggestion is shown
TIE_MARGIN = 3
# A line the engine believes belongs to a Cost Sheet Type this run does not map is flagged, never
# given components of another type.
OTHER_SCOPE_SHARE = 0.6  # of similar verified descriptions mapped only outside the enabled types
OTHER_SCOPE_SCORE = 70  # best Item Master score outside the enabled types...
OTHER_SCOPE_MARGIN = 15  # ...beating the best enabled-type score by this much
COMPANION_SUPPORT = 0.5  # share of similar verified descriptions that must include an extra component
COMPANION_LABEL = "Used with similar verified BOQs"
# A separately named item of an untyped line may come from the other group (a unit and its copper
# piping in one client line) only when it fits that group clearly better.
CROSS_GROUP_MARGIN = 10
SCOPE_REVIEW = "scope_review"
COMBINED_LABEL = "Supply and installation (one record)"
GENERIC_SCOPE_NOTE = ("The line does not say which equipment or system its {what} covers, and no section heading "
                      "above it does; it cannot be mapped without knowing that. Review manually.")


@dataclass
class MatchConfig:
    selected_types: list[str]
    max_candidates: int = 5
    suggest_inferred: bool = True
    mode: str = "mock"  # mock | claude | openai | gemini
    # Engineers' earlier decisions: precedent_key -> {item_no: +1 approved / -1 marked wrong}
    precedents: dict = field(default_factory=dict)
    # knowledge.index.KnowledgeSnapshot: verified historical BOQs and approved reviews
    knowledge: object = None
    # Evidence-based auto-approval (see confidence.py): on, and the confidence it needs.
    auto_approve: bool = False
    auto_approve_threshold: int = 85
    add_all_matches: bool = False  # every component that passes the hard checks is added


@dataclass
class Selection:
    component: Component
    confidence: int
    selection_type: str
    reason: str
    scope_label: str
    flags: list[str] = field(default_factory=list)
    source: str = "rule"
    classification: object = None  # knowledge.index.Classification, set by the validator
    evidence: list[dict] = field(default_factory=list)  # verified examples supporting the choice
    scored: Scored | None = None  # the rule evaluation behind it: technical checks, history
    req_attrs: object = None  # the technical requirements of the scope item it answers
    margin: float | None = None  # points ahead of the next compatible candidate (None: the only one)
    ai_confidence: int | None = None  # what an AI said, recorded only
    ai_top_pick: bool = False  # the AI chose the rule engine's best candidate
    ai_review: str = ""  # the AI asked for review, and why
    assessment: object = None  # confidence.Assessment, set after validation


@dataclass
class ScopeOutcome:
    item: ScopeItem
    target_type: str
    candidates: list[Scored]
    pair: tuple = ()  # combined outcomes: the (supply, installation) scope items it can replace


@dataclass
class LineResult:
    requirement: Requirement
    in_scope: bool
    skip_reason: str = ""
    selections: list[Selection] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    engine: str = "rule"
    scope_note: str = ""  # set when the line looks like scope this run does not map
    evidence: object = None  # knowledge.index.LineEvidence
    history: list[dict] = field(default_factory=list)  # similar verified descriptions, for review
    rules: list[str] = field(default_factory=list)  # business mapping rules applied (rules.py ids)

    @property
    def status(self) -> str:
        if not self.in_scope:
            return "skipped"
        if self.scope_note:
            return SCOPE_REVIEW
        if self.selections:
            return "partial" if self.unmatched else "matched"
        return "unmatched"


def line_scope(line: SalesLine, req: Requirement, selected: list[str]) -> tuple[list[str], str]:
    """Which Cost Sheet Types to search for this line, or why it is out of scope."""
    if not line.row.cost_sheet_type:
        # Other BOQ formats rarely state a Cost Sheet Type: search every selected type that fits
        # the line's activities; match_line keeps the group whose items fit best.
        targets = [t for t in selected if t in REGISTRY and REGISTRY[t].activity in req.activities]
        if not targets:
            return [], f"Line scope ({', '.join(req.activities)}) has no selected Cost Sheet Type"
        return targets, ""
    # A Sales BOM row states its own type, and verified BOQs give it components of that type only.
    if line.row.cost_sheet_type not in REGISTRY or line.row.cost_sheet_type not in selected:
        return [], f"Cost Sheet Type '{line.row.cost_sheet_type}' is not selected"
    return [line.row.cost_sheet_type], ""


def _specific(s: Scored, item: ScopeItem) -> float:
    """How closely the record's own words fit the line: words it shares count, words it adds that the
    line never mentions ("IDU" for a hi-wall line) count against it."""
    own = identity_tokens(s.component)
    return len(own & item.line_tokens) - 0.5 * len(own - item.line_tokens)


def _rank_key(item: ScopeItem):
    """Order for equally scored candidates (scores saturate): the record whose own words appear most
    in the line is the more specific one ("DISMANTLING HI WALL UNIT" over "DISMANTLING OF IDU" for a
    hi-wall line), and an installation code answers installation work rather than a supply record."""
    def key(s: Scored):
        t = REGISTRY.get(s.component.cost_sheet_type)  # the record's own type says what it is, not its code
        right_kind = (t.activity == item.activity) if t else (
            (item.activity == "installation") == s.component.item_no.upper().startswith("IN-"))
        return (-s.score, -_specific(s, item), 0 if right_kind else 1)
    return key


def _top(o: ScopeOutcome) -> float:
    # A little for specificity, so equally scored groups are told apart by the more specific record.
    return max((x.score + 0.05 * _specific(x, o.item) for x in o.candidates if not x.rejected), default=0)


def _same_record_key(c: Component) -> tuple:
    """Records that say the same thing: "COLLAR DAMPER" and "COLLAR - DAMPER", "FIRE DAMPER" and
    "FIRE DAMPERS". They are one choice, not two equally good ones."""
    a = c.attrs
    # Every word and figure counts: "2 SLOT" is not "3 SLOT", "NON INSULATED" is not "INSULATED".
    words = frozenset(stem(w) for w in re.findall(r"[A-Z0-9][A-Z0-9.]*", c.canon_brief))
    return (words, frozenset(a.sizes | a.soft_sizes), frozenset(a.dims), frozenset(a.models),
            tuple(sorted(a.capacity.items())), frozenset(a.thickness), c.combined, c.install_like)


def _canonical_duplicate(scored: list[Scored]) -> tuple[list[Scored], dict[str, list[str]]]:
    """Identical briefs under several Item Nos: keep the best-populated record, note the rest."""
    groups: dict[tuple, list[Scored]] = {}
    for s in scored:
        groups.setdefault(_same_record_key(s.component), []).append(s)
    kept, dupes = [], {}
    for group in groups.values():
        group.sort(key=lambda s: (-s.score, s.component.cost == 0, not s.component.family, s.component.item_no))
        kept.append(group[0])
        if len(group) > 1:
            dupes[group[0].component.item_no] = [g.component.item_no for g in group[1:]]
    kept.sort(key=lambda s: -s.score)
    return kept, dupes


class MatchingEngine:
    """Safe to share between threads: match_line only reads the indexes and the config."""

    def __init__(self, indexes: MasterIndexes, config: MatchConfig, ai_client=None, ai_failure_limit: int = 0):
        self.indexes = indexes
        self.config = config
        self.ai_client = ai_client
        # 0 = never give up on the provider. Otherwise, after this many failures in a row the
        # remaining lines skip the call (each would only wait and fail the same way).
        self.ai_failure_limit = ai_failure_limit
        self._ai_failures = 0
        self._ai_lock = threading.Lock()

    def _evaluate(self, payload: dict):
        with self._ai_lock:
            if self.ai_failure_limit and self._ai_failures >= self.ai_failure_limit:
                raise AIUnavailable(f"AI matching skipped after {self._ai_failures} failed calls in a row")
        try:
            answer = providers.evaluate(self.config.mode, payload, self.ai_client)  # the one real call
        except AIUnavailable:
            with self._ai_lock:
                self._ai_failures += 1
            raise
        with self._ai_lock:
            self._ai_failures = 0
        return answer

    def _shortlist(self, item: ScopeItem, req: Requirement, target: str,
                   precedent: dict | None = None, evidence=None) -> ScopeOutcome:
        """Several independent retrievals, merged by Item No., then scored on one scale."""
        attrs = item.attrs or req.attrs
        index = self.indexes.index(target)
        precedent = precedent or {}
        history = evidence.items if evidence is not None else {}
        found: dict[str, tuple[Component, float]] = {}

        def add(c: Component, sim: float) -> None:
            if c.item_no not in found or sim > found[c.item_no][1]:
                found[c.item_no] = (c, sim)

        for c, sim in index.search(item.query, k=40):  # the full scope wording
            add(c, sim)
        for query in self._rule_queries(item, attrs):  # the work the line describes, in master wording
            for c, sim in index.search(query, k=25):
                add(c, sim)
        noun = " ".join(item.head_tokens)
        if noun and noun != canon(item.query):  # the component noun alone, plus its sizes
            sizes = " ".join(f"{s:g} MM" for s in sorted(attrs.sizes | attrs.soft_sizes))
            for c, sim in index.search(f"{noun} {sizes}".strip(), k=25):
                add(c, sim)
        for c in index.by_models(attrs.models):  # exact model or its family, from every master column
            add(c, 1.0)
        if item.is_head:  # equipment of this capacity and unit type anywhere in the master
            for c in index.by_spec(attrs):
                add(c, found.get(c.item_no, (c, 0.3))[1])
        for c in index.by_item_nos({n for n, v in precedent.items() if v > 0} | set(history)):
            add(c, found.get(c.item_no, (c, 0.4))[1])  # verified or approved before: always considered
        scored = [score_candidate(item, attrs, c, sim, precedent.get(c.item_no, 0), history.get(c.item_no))
                  for c, sim in found.values()]
        self._apply_model_gate(attrs.models, target, scored)
        return ScopeOutcome(item, target, scored)

    @staticmethod
    def _rule_queries(item: ScopeItem, attrs) -> list[str]:
        """Stage 2 functional retrieval: "Loading / unloading" is searched as "LIFTING SHIFTING"."""
        if not item.rules or not item.is_head:
            return []
        sizes = " ".join(f"{x:g} MM" for x in sorted(attrs.sizes | attrs.soft_sizes)) if attrs else ""
        out = []
        for h in item.rules.hits:
            for q in h.rule.queries:
                text = re.sub(r"\s+", " ", q.format(object=h.object_text, sizes=sizes)).strip()
                if item.activity == "installation" and not text.startswith("INSTALLATION"):
                    text = f"INSTALLATION OF {text}"
                if text and text not in out:
                    out.append(text)
        return out

    @staticmethod
    def _apply_model_gate(models: set[str], target: str, scored: list[Scored]) -> None:
        """An exact model outranks every generic item; without one, nothing is chosen silently."""
        if not models:
            return
        names = ", ".join(sorted(models))
        if any(s.model_exact and not s.rejected for s in scored):
            for s in scored:
                if not s.model_exact and not s.rejected:
                    s.conflicts.append(f"Exact model {names} is in the Item Master")
        elif any(s.model_hit and not s.rejected for s in scored):
            # "FXFSQ50" in the BOQ, "FXFSQ50ARV16" in the master: the family is the model asked for.
            for s in scored:
                if not s.model_hit and not s.rejected:
                    s.conflicts.append(f"Generic item: model family {names} is in the Item Master")
        else:
            for s in scored:
                if not s.rejected:
                    s.warnings.append(MODEL_NOT_FOUND.format(models=names, target=target))

    def _evidence(self, line: SalesLine, req: Requirement):
        kb = self.config.knowledge
        if kb is None or kb.empty:
            return None
        # Only eligible records count as evidence: a verified use of an excluded one is ignored.
        return kb.evidence(line.row.text, line.context, req.attrs, set(self.indexes.eligible),
                           self.config.selected_types)

    def match_line(self, line: SalesLine) -> LineResult:
        req = build_requirement(line)
        excluded = exclusions.term_in(" ".join([line.row.text, line.row.extra or ""]))
        if excluded:
            # Hard exclusion of the parent: no retrieval, history, AI or manual suggestion can map it.
            names = ", ".join(exclusions.brands())
            return LineResult(req, in_scope=False, skip_reason=(
                f"Excluded: the description names {excluded}. Lines naming an excluded brand or term "
                f"({names}) get no new component mapping."))
        line_rules = self._apply_rules(line, req)
        self._resolve_spaced_models(line, req)
        precedent = self.config.precedents.get(precedent_key(line.row.text, line.context), {})
        targets, why = line_scope(line, req, self.config.selected_types)
        if not targets:
            return LineResult(req, in_scope=False, skip_reason=why)
        evidence = self._evidence(line, req)
        result = LineResult(req, in_scope=True, evidence=evidence,
                            history=evidence.payload() if evidence is not None else [], rules=line_rules.ids)
        for h in line_rules.hits:
            result.notes.append(f"Mapping rule applied: {h.rule.name}"
                                + (f" ({h.object_text.title()})" if h.object_text else ""))
        if req.generic_object:
            # SITC (or supply / installation) of what? Never guessed: an engineer decides.
            what = "SITC" if {"supply", "installation"} <= set(req.stated_activities) else "scope"
            result.scope_note = GENERIC_SCOPE_NOTE.format(what=what)
            validator.finalize_line(result, self.indexes, line, self.config.selected_types,
                                    self.config.knowledge, evidence)
            return result
        self._note_excluded_model(req, result)
        groups = list(dict.fromkeys(REGISTRY[t].group for t in targets))
        best: tuple[float, str, list[ScopeOutcome]] | None = None
        per_group: dict[str, list[ScopeOutcome]] = {}
        for group in groups:
            outs = []
            for item in req.scope_items:
                target = next((t for t in targets if REGISTRY[t].group == group and REGISTRY[t].activity == item.activity), None)
                if target is None:
                    continue
                if item.selection_type == "Inferred" and not self.config.suggest_inferred:
                    continue
                outs.append(self._shortlist(item, req, target, precedent, evidence))
            per_group[group] = outs
            strength = sum(_top(o) for o in outs)
            if best is None or strength > best[0]:
                best = (strength, group, outs)
        outcomes = list(best[2]) if best else []
        if len(groups) > 1 and best:
            result.notes.append(f"This BOQ line has no Cost Sheet Type; {best[1]} items fitted it best.")
            outcomes = self._mix_groups(outcomes, best[1], per_group, result)

        outcomes += self._combined(req, line, outcomes, precedent, evidence)
        outcomes += self._companions(req, evidence, outcomes)
        self._note_blank_cost_sheet(req, result, outcomes)
        result.candidates = self._candidate_payload(outcomes)
        if not line.row.cost_sheet_type:
            self._check_scope(req, outcomes, evidence, result)
        if self.config.mode in providers.AI_MODES:
            try:
                self._decide_with_ai(line, req, outcomes, result)
                result.engine = self.config.mode
            except AIUnavailable as e:
                result.notes.append(f"{e}. Fell back to rule scoring; manual review required.")
                self._decide_with_rules(req, outcomes, result)
                for s in result.selections:
                    s.flags.append(AI_UNAVAILABLE_FLAG)
        else:
            self._decide_with_rules(req, outcomes, result)
        self._resolve_combined(outcomes, result)
        notes = line_rules.notes()
        for s in result.selections:
            s.flags.extend(n for n in notes if n not in s.flags)
        if result.scope_note:
            # Never put components of one type on work that looks like another: leave it to an engineer.
            if result.selections:
                result.notes.append("Suggestions withheld for review: " + "; ".join(
                    f"{s.component.item_no} {s.component.item_brief}" for s in result.selections[:4]))
            result.selections = []
        validator.finalize_line(result, self.indexes, line, self.config.selected_types,
                                self.config.knowledge, evidence)
        confidence.assess_line(result, self.config.auto_approve_threshold, self.config.auto_approve,
                               self.config.add_all_matches)
        return result

    @staticmethod
    def _mix_groups(outcomes: list[ScopeOutcome], chosen: str, per_group: dict[str, list[ScopeOutcome]],
                    result: LineResult) -> list[ScopeOutcome]:
        """A separately named item ("... along with copper piping") is searched in every group the
        run maps; it moves to another group only when it fits there clearly better. The line's
        main item always stays in the group that fits the line as a whole."""
        out = []
        for o in outcomes:
            if o.item.is_head or o.item.selection_type == "Inferred":
                out.append(o)
                continue
            alt = max((a for g, outs in per_group.items() if g != chosen for a in outs if a.item is o.item),
                      key=_top, default=None)
            floor = MIN_INSTALL_SCORE if o.item.activity == "installation" else MIN_SELECT_SCORE
            if alt is not None and _top(alt) >= floor and _top(alt) >= _top(o) + CROSS_GROUP_MARGIN:
                result.notes.append(f"{o.item.label} fits {alt.target_type} better than {o.target_type}; "
                                    "this line needs components of more than one group.")
                out.append(alt)
            else:
                out.append(o)
        return out

    def _companions(self, req: Requirement, evidence, outcomes: list[ScopeOutcome]) -> list[ScopeOutcome]:
        """Components that similar verified BOQs consistently include but no scope item asked for
        (an installation item for an equipment line, for example). Suggested for review only."""
        if evidence is None or not req.scope_items:
            return []
        covered = {s.component.item_no for o in outcomes for s in o.candidates}
        head = next((i for i in req.scope_items if i.is_head), req.scope_items[0])
        extra = []
        for no, ev in evidence.items.items():
            c = self.indexes.by_no.get(no)
            if c is None or c.excluded or no in covered or c.cost_sheet_type not in self.config.selected_types:
                continue
            if ev.support < COMPANION_SUPPORT or history_strength(ev) < STRONG_HISTORY:
                continue
            activity = REGISTRY[c.cost_sheet_type].activity
            item = ScopeItem(label=COMPANION_LABEL, query=c.item_brief, activity=activity,
                             selection_type="Inferred", head_tokens=sorted(c.token_set),
                             line_tokens=set(head.line_tokens) | c.token_set, attrs=head.attrs, is_head=False)
            scored = score_candidate(item, head.attrs or req.attrs, c, 0.5, 0, ev)
            if not scored.rejected:
                scored.reasons.insert(0, "Not named in the line")
                extra.append(ScopeOutcome(item, c.cost_sheet_type, [scored]))
        return extra

    def _check_scope(self, req: Requirement, outcomes: list[ScopeOutcome], evidence, result: LineResult) -> None:
        """Flag a line that is really Lowside (or other unsupported) work, instead of forcing a match."""
        if evidence is not None and evidence.other_scope_share >= OTHER_SCOPE_SHARE \
                and any(sim >= 0.6 for _, sim, _ in evidence.parents):
            types = sorted({c.scope_type for p, _, _ in evidence.parents for c in p.components
                            if c.scope_type and c.scope_type not in self.config.selected_types})
            result.scope_note = (f"Similar verified BOQ descriptions were mapped to {', '.join(types) or 'other'} "
                                 f"components. This looks outside this run's Cost Sheet Types "
                                 f"({', '.join(self.config.selected_types)}); review manually.")
            return
        others = [t for t in REGISTRY if t not in self.config.selected_types and t in self.indexes.by_type]
        heads = [i for i in req.scope_items if i.is_head]
        if not others or not heads:
            return
        best_in = max((x.score for o in outcomes if o.item.is_head for x in o.candidates if not x.rejected),
                      default=0)
        best_out: Scored | None = None
        for item in heads:
            for t in others:
                if REGISTRY[t].activity != item.activity:
                    continue
                for x in self._shortlist(item, req, t).candidates:
                    if not x.rejected and (best_out is None or x.score > best_out.score):
                        best_out = x
        if best_out is not None and best_out.score >= OTHER_SCOPE_SCORE \
                and best_out.score >= best_in + OTHER_SCOPE_MARGIN:
            c = best_out.component
            result.scope_note = (f"The closest Item Master record is {c.cost_sheet_type}: {c.item_no} {c.item_brief} "
                                 f"(score {best_out.score} against {best_in} for this run's types). This looks "
                                 f"outside this run's Cost Sheet Types ({', '.join(self.config.selected_types)}); "
                                 "review manually.")

    def _apply_rules(self, line: SalesLine, req: Requirement) -> mapping_rules.LineRules:
        """Recognise the work the line describes (rules.py) and shape its scope items for it."""
        own = canon(line.row.text)
        ctx = [canon(c) for c in line.context]
        found = mapping_rules.find(split_clauses(own)[0], own, ctx)
        if not found:
            return found
        req.rules = found.ids
        if not line.row.cost_sheet_type:  # a stated Cost Sheet Type already fixes the activity
            activities = found.activities(req.stated_activities)
            if activities and activities != req.activities:
                req.activities = activities
                rebuild_scope_items(req)
        words = {w for h in found.hits for w in h.rule.words}
        implied = [w for h in found.hits for w in h.rule.implies]
        services = {s for h in found.hits for s in h.rule.services}
        for item in req.scope_items:
            if not item.is_head:
                continue
            item.rules, item.line_canon = found, own
            item.line_tokens = set(item.line_tokens) | words
            if item.attrs is not None:
                item.line_tokens |= item.attrs.sides
                if services and not item.attrs.services:
                    item.attrs.services = set(services)
                    item.attrs.service_fit = set(services)
            item.head_tokens = list(dict.fromkeys(item.head_tokens + implied))
        return found

    def _combined(self, req: Requirement, line: SalesLine, outcomes: list[ScopeOutcome], precedent: dict,
                  evidence) -> list[ScopeOutcome]:
        """A line asking for supply and installation (or SITC) of one thing: also search records that
        are both in one ("SITC COLLAR DAMPER"). _resolve_combined decides between them."""
        if line.row.cost_sheet_type or not {"supply", "installation"} <= set(req.activities):
            return []
        extra = []
        for sup in [o for o in outcomes if o.item.activity == "supply" and o.item.is_head]:
            ins = next((o for o in outcomes if o.item.activity == "installation" and o.item.label == sup.item.label),
                       None)
            if ins is None:
                continue
            item = ScopeItem(label=COMBINED_LABEL, query=sup.item.query, activity="supply", selection_type="Explicit",
                             head_tokens=list(sup.item.head_tokens), line_tokens=set(sup.item.line_tokens),
                             attrs=sup.item.attrs, is_head=False, combined=True, rules=sup.item.rules,
                             line_canon=sup.item.line_canon)
            # Few records are combined, and text search ranks them below the plain item of the same
            # name, so every one of the type is considered.
            index = self.indexes.index(sup.target_type)
            pool = [c for c in index.components if c.combined]
            if not pool:
                continue
            sims = {c.item_no: sim for c, sim in index.search(f"SUPPLY INSTALLATION {sup.item.query}", k=60)}
            history = evidence.items if evidence is not None else {}
            scored = [score_candidate(item, item.attrs or req.attrs, c, sims.get(c.item_no, 0.2),
                                      precedent.get(c.item_no, 0), history.get(c.item_no)) for c in pool]
            o = ScopeOutcome(item, sup.target_type, scored, pair=(sup.item, ins.item))
            extra.append(o)
        return extra

    @staticmethod
    def _resolve_combined(outcomes: list[ScopeOutcome], result: LineResult) -> None:
        """Rules 5 and 6. Separate supply and installation components both found: keep them (the
        Item Master represents the scope in parts). Otherwise a reliable combined record that covers
        the whole scope replaces the partial answer. Never both."""
        for o in outcomes:
            if not o.item.combined or not o.pair:
                continue
            sup_item, ins_item = o.pair

            def picked(label: str, activity: str):
                return next((s for s in result.selections if s.scope_label == label
                             and s.component.cost_sheet_type in REGISTRY
                             and REGISTRY[s.component.cost_sheet_type].activity == activity), None)

            sup, ins = picked(sup_item.label, "supply"), picked(ins_item.label, "installation")
            if sup is not None and ins is not None:
                continue  # Case A: the scope is represented by its separate components
            live = sorted((s for s in o.candidates if not s.rejected), key=_rank_key(o.item))
            ranked, dupes = _canonical_duplicate(live)
            if not ranked or ranked[0].score < MIN_SELECT_SCORE:
                continue
            best = ranked[0]
            label = sup_item.label
            result.selections = [s for s in result.selections if s is not sup and s is not ins]
            result.unmatched = [u for u in result.unmatched if not u.startswith(f"{label} [")
                                and not u.startswith(f"{label}: ")]
            flags = list(best.warnings)
            if len(ranked) > 1 and ranked[0].score - ranked[1].score <= TIE_MARGIN:
                flags.append(f"Equally relevant alternative: {ranked[1].component.item_no} {ranked[1].component.item_brief}")
            if best.component.item_no in dupes:
                flags.append("Same brief under other Item Nos: " + ", ".join(dupes[best.component.item_no][:4]))
            reason = ("The Item Master represents supply and installation of this item as one record, and no "
                      "separate pair was found; " + ("; ".join(best.reasons) or "closest text match"))
            result.selections.append(Selection(
                best.component, best.score, "Explicit", reason, label, flags, scored=best,
                req_attrs=o.item.attrs, margin=ranked[0].score - ranked[1].score if len(ranked) > 1 else None))
            result.notes.append(f"Supply and installation mapped to the combined record {best.component.item_no} "
                                f"{best.component.item_brief}.")

    def _resolve_spaced_models(self, line: SalesLine, req: Requirement) -> None:
        """'FXAQ 32 ARV16' or 'FXAQ-32-ARV16' counts as a model only if the master has that model."""
        joined = joined_models(line.row.text)
        found = {m for m in joined if m in self.indexes.models}
        if not found:
            return
        fragments = set().union(*(joined[m] for m in found))
        for item in req.scope_items:
            if item.is_head and item.attrs is not None:
                item.attrs.models = (item.attrs.models - fragments) | found

    def _note_excluded_model(self, req: Requirement, result: LineResult) -> None:
        """The line names a model that only exists as an excluded component: say so, so the gap is
        understood, instead of an unexplained "model not in the Item Master"."""
        head = next((i for i in req.scope_items if i.is_head), None)
        stated = head.attrs.models if head and head.attrs else set()
        bases = lambda ms: {model_base(norm_model(m)) for m in ms} - {""}  # noqa: E731  FXFSQ50 ~ FXFSQ50ARV16
        named = {m for m in stated if m in self.indexes.excluded_models
                 or model_base(norm_model(m)) in bases(self.indexes.excluded_models)}
        named = {m for m in named if m not in self.indexes.models
                 and model_base(norm_model(m)) not in bases(self.indexes.models)}
        if named:
            result.notes.append(f"Model {', '.join(sorted(named))} is only listed as an excluded component "
                                f"({', '.join(exclusions.brands())}); none is suggested. Choose an eligible "
                                "alternative by hand if one applies.")

    def _note_blank_cost_sheet(self, req: Requirement, result: LineResult, outcomes: list[ScopeOutcome]) -> None:
        """Blank-type records are never selected, but a strong one is worth a human's attention."""
        if "" not in self.indexes.by_type or not outcomes:
            return
        o = outcomes[0]
        hits = self.indexes.index("").search(o.item.query, k=10)
        scored = [score_candidate(o.item, req.attrs, c, sim) for c, sim in hits]
        live = [s for s in scored if not s.rejected and s.score >= 70]
        if live:
            best = max(live, key=lambda s: s.score)
            result.notes.append(f"Possible match {best.component.item_no} ({best.component.item_brief}) "
                                "has a blank Cost Sheet Type in the Item Master and needs manual review.")

    def _candidate_payload(self, outcomes: list[ScopeOutcome]) -> list[dict]:
        """What the engine considered: viable candidates, and the nearest rejections with reasons."""
        out = []
        for o in outcomes:
            live = sorted((s for s in o.candidates if not s.rejected), key=_rank_key(o.item))
            ranked, _ = _canonical_duplicate(live)
            dead = sorted((s for s in o.candidates if s.rejected), key=lambda s: (not s.model_hit, -s.score))
            # Rejections shown: other series of the same model now compete with the generic
            # near-misses for these places, and both are worth an engineer's glance.
            for decision, group in (("candidate", ranked[: self.config.max_candidates]),
                                    ("rejected", dead[: self.config.max_candidates])):
                for s in group:
                    c = s.component
                    out.append({"scope": o.item.label, "activity": o.item.activity, "item_no": c.item_no,
                                "item_brief": c.item_brief, "cost_sheet_type": c.cost_sheet_type,
                                "score": s.score, "decision": decision, "exact_model": s.model_hit,
                                "historical_uses": s.history.parents if s.history else 0,
                                "reasons": s.reasons, "warnings": s.warnings, "conflicts": s.conflicts})
        return out

    def _decide_with_rules(self, req: Requirement, outcomes: list[ScopeOutcome], result: LineResult) -> None:
        for o in outcomes:
            if o.item.combined:
                continue  # decided by _resolve_combined, against the separate supply and installation picks
            live = sorted((s for s in o.candidates if not s.rejected), key=_rank_key(o.item))
            ranked, dupes = _canonical_duplicate(live)
            optional = o.item.selection_type == "Inferred"
            companion = o.item.label == COMPANION_LABEL
            if optional and not companion:
                # "Remote controller included" is in the unit price: listed as a candidate for the
                # engineer, never added on the engine's own judgement.
                continue
            threshold = MIN_INSTALL_SCORE if o.item.activity == "installation" else MIN_SELECT_SCORE
            if not ranked or ranked[0].score < threshold:
                if not optional:
                    near = f" (closest: {ranked[0].component.item_brief}, score {ranked[0].score})" if ranked else ""
                    result.unmatched.append(f"{o.item.label} [{o.target_type}]: no reliable Item Master match{near}")
                continue
            best = ranked[0]
            flags = list(best.warnings)
            if len(ranked) > 1 and ranked[0].score - ranked[1].score <= TIE_MARGIN:
                flags.append(f"Equally relevant alternative: {ranked[1].component.item_no} {ranked[1].component.item_brief}")
            if best.component.item_no in dupes:
                flags.append("Same brief under other Item Nos: " + ", ".join(dupes[best.component.item_no][:4]))
            reason = "; ".join(best.reasons) or "Closest text match"
            if companion:
                reason = f"Verified BOQs include it with this kind of line; suggested for review. {reason}"
            result.selections.append(Selection(
                best.component, best.score, o.item.selection_type, reason, o.item.label, flags, scored=best,
                req_attrs=o.item.attrs or req.attrs,
                margin=ranked[0].score - ranked[1].score if len(ranked) > 1 else None))

    def _decide_with_ai(self, line: SalesLine, req: Requirement, outcomes: list[ScopeOutcome],
                            result: LineResult) -> None:
        shortlist, allowed = [], {}
        for o in outcomes:
            if o.item.combined:
                continue
            live = sorted((s for s in o.candidates if not s.rejected), key=_rank_key(o.item))
            ranked, _ = _canonical_duplicate(live)
            ranked = ranked[:12]
            shortlist.append({
                "scope_item": o.item.label, "activity": o.item.activity, "stated_as": o.item.selection_type,
                "cost_sheet_type": o.target_type,
                "candidates": [{"item_no": s.component.item_no, "item_brief": s.component.item_brief,
                                "description": s.component.description, "exact_model_match": s.model_hit,
                                "family": s.component.family, "uom": s.component.uom,
                                "used_in_verified_boqs": s.history.historical if s.history else 0,
                                "approved_in_reviews": (s.history.parents - s.history.historical) if s.history else 0,
                                "rule_score": s.score, "rule_notes": s.reasons + s.warnings} for s in ranked],
            })
            for i, s in enumerate(ranked):
                runner = max((x.score for x in ranked if x is not s), default=None)
                allowed[s.component.item_no] = (s, o, i == 0, None if runner is None else s.score - runner)
        payload = {"sales_line": line.row.text, "parent_sections": line.context,
                   "uom": line.row.uom, "quantity": line.row.billable_qty,
                   "line_cost_sheet_type": line.row.cost_sheet_type or None,
                   "selected_cost_sheet_types": self.config.selected_types,
                   "extracted_requirements": req.as_dict(), "suggest_inferred": self.config.suggest_inferred,
                   "historical_evidence": result.history, "rule_scope_concern": result.scope_note or None,
                   "shortlist": shortlist}
        answer = self._evaluate(payload)
        groups = {REGISTRY[t].group.lower() for t in self.config.selected_types if t in REGISTRY}
        if (answer.scope_category == "other" or (answer.scope_category in ("highside", "lowside")
                                                  and answer.scope_category not in groups)) and not result.scope_note:
            why = f": {answer.review_reason}" if answer.review_reason else ""
            result.scope_note = (f"The AI judged this line to be {answer.scope_category} scope{why}, which this run "
                                 "does not map. Not mapped automatically; review manually.")
        req_extra = answer.requirements.model_dump()
        req.additional = list(dict.fromkeys(req.additional + req_extra.get("additional_requirements", [])))
        result.unmatched.extend(answer.unresolved)
        if answer.needs_review and answer.review_reason:
            result.notes.append(answer.review_reason)
        for sel in answer.selections:
            if sel.item_no not in allowed:
                result.notes.append(f"The AI proposed {sel.item_no}, which was not shortlisted; discarded.")
                continue
            if sel.selection_type == "Inferred" and not self.config.suggest_inferred:
                continue
            scored, o, top, margin = allowed[sel.item_no]
            flags = list(scored.warnings)
            if sel.selection_type == "Explicit" and o.item.selection_type == "Inferred":
                sel.selection_type = "Inferred"  # the line does not name it, whatever the AI calls it
            result.selections.append(Selection(
                scored.component, sel.confidence, sel.selection_type, sel.reason, o.item.label, flags,
                source=self.config.mode, scored=scored, req_attrs=o.item.attrs or req.attrs, margin=margin,
                ai_confidence=sel.confidence, ai_top_pick=top,
                ai_review=(answer.review_reason or "The AI requested review") if answer.needs_review else ""))
