"""Local rule authoring. No planner models or expression evaluation."""
import json
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from backend.database import Blueprint, BlueprintDetails, BlueprintTemplate, BlueprintTemplateVersion
from backend.schemas import (BlueprintResponse, ContextQuestionnaire, DimensionWeights, RuleOrigin,
                             SuggestedRules, TemplateRef)
from backend.storage import canonical_hash


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Switch(Strict):
    id: str
    enabled: bool


class Draft(Strict):
    enabled: bool
    source_rule_id: str | None = None


class Validity(Draft):
    kind: Literal["validity"]
    column: str
    expected_format: Literal["numeric","datetime","boolean","email","non_negative","positive","non_empty_string"]


class Consistency(Draft):
    kind: Literal["consistency"]
    left_col: str
    operator: Literal["<=", "<", ">=", ">", "==", "!="]
    right_col: str


class Range(Draft):
    kind: Literal["accuracy"]
    column: str
    rule_type: Literal["range"]
    min_val: float | None = None
    max_val: float | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.min_val is None and self.max_val is None:
            raise ValueError("Enter at least one bound.")
        if self.min_val is not None and self.max_val is not None and self.min_val > self.max_val:
            raise ValueError("Minimum must not exceed maximum.")
        return self


class Allowed(Draft):
    kind: Literal["accuracy"]
    column: str
    rule_type: Literal["allowed_values"]
    allowed_values: list[str] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def distinct(self):
        self.allowed_values = [v.strip() for v in self.allowed_values]
        if any(not v or len(v)>200 for v in self.allowed_values) or len({v.lower() for v in self.allowed_values}) != len(self.allowed_values):
            raise ValueError("Use distinct nonblank values up to 200 characters.")
        return self


class Weights(DimensionWeights):
    model_config = ConfigDict(strict=True, extra="forbid")


class Revision(Strict):
    profile_id: str
    questionnaire: ContextQuestionnaire
    weights: Weights
    switches: list[Switch]
    custom: list[Validity | Consistency | Range | Allowed] = Field(max_length=100)


def entries(rules):
    for group in SuggestedRules.model_fields:
        for rule in getattr(rules, group):
            yield group, rule


def unique_checks(rules):
    seen = set()
    reverse = {"<":">", ">":"<", "<=":">=", ">=":"<=", "==":"==", "!=":"!="}
    for group, r in entries(rules):
        if not r.enabled:
            continue
        if group == "consistency_rules":
            a, op, b = r.left_col, r.operator.value, r.right_col
            key = (group,a,op,b) if a<b else (group,b,reverse[op],a)
        elif group == "validity_checks":
            key = (group,r.column,r.expected_format)
        else:
            key = (group,r.column,r.rule_type,r.min_val,r.max_val,
                   tuple(sorted(v.strip().lower() for v in r.allowed_values or [])))
        if key in seen:
            raise HTTPException(422, "Duplicate enabled checks. Disable one before continuing.")
        seen.add(key)


def reference(db, detail):
    if detail and detail.template_id:
        t = db.get(BlueprintTemplate, detail.template_id)
        v = db.get(BlueprintTemplateVersion, (detail.template_id, detail.template_version))
        if not t or not v:
            raise HTTPException(409, "Template evidence is unavailable.")
        return TemplateRef(template_id=t.id, name=t.name, version=v.version, content_hash=v.content_hash)


def response(db, b, d):
    rationale = json.loads(b.rationale_json)
    return BlueprintResponse(blueprint_id=b.id, dataset_id=b.dataset_id, provider_used=b.provider_used,
        model_used=b.model_used, fallback_triggered=b.fallback_triggered, fallback_reason=b.fallback_reason,
        weights=json.loads(b.weights_json), suggested_rules=json.loads(b.rules_json),
        overall_strategy=rationale["overall_strategy"], dimension_rationales=rationale["dimension_rationales"],
        profile_id=d.profile_id, origins=json.loads(d.origins_json), template=reference(db,d),
        parent_blueprint_id=d.parent_blueprint_id)


def persist(db, b, d, *, commit: bool = True):
    db.add(b)
    db.flush()
    db.add(d)
    db.flush()
    result = response(db,b,d)
    if commit:
        db.commit()
    return result


def revise(db, dataset, parent_id, request, *, commit: bool = True):
    parent = db.get(Blueprint,parent_id)
    if not parent or parent.dataset_id != dataset.id:
        raise HTTPException(404, "Blueprint not found.")
    detail = db.get(BlueprintDetails,parent_id)
    if not detail or detail.profile_id != request.profile_id or request.questionnaire != ContextQuestionnaire.model_validate_json(parent.questionnaire_json):
        raise HTTPException(409, "Review the current profile and create a new blueprint.")
    if abs(sum(request.weights.model_dump().values())-100)>1e-6:
        raise HTTPException(422, "Weights must total 100%.")
    digest = canonical_hash("revision:1",request.model_dump(mode="json"))
    prior = db.scalar(select(BlueprintDetails).filter_by(parent_blueprint_id=parent_id,revision_hash=digest))
    if prior:
        return response(db,db.get(Blueprint,prior.blueprint_id),prior)
    origins = {o["id"]:o for o in json.loads(detail.origins_json)}
    switches = {s.id:s.enabled for s in request.switches}
    fixed = {r.id:g for g,r in entries(SuggestedRules.model_validate_json(parent.rules_json)) if not origins[r.id]["editable"]}
    if switches.keys()!=fixed.keys() or len(switches)!=len(request.switches):
        raise HTTPException(422, "Provide one switch per proposed rule.")
    groups = {g:[] for g in SuggestedRules.model_fields}
    for group,r in entries(SuggestedRules.model_validate_json(parent.rules_json)):
        if r.id in fixed:
            groups[group].append(dict(r.model_dump(),enabled=switches[r.id]))
    columns = {c["name"] for c in json.loads(dataset.profile_json)["columns"]}
    for draft in request.custom:
        group = next(g for g in groups if g.startswith(draft.kind))
        if draft.source_rule_id is not None and fixed.get(draft.source_rule_id)!=group:
            raise HTTPException(422, "Choose a proposed check of the same kind.")
        if isinstance(draft,Consistency):
            names = [draft.left_col,draft.right_col]
            description = f"{draft.left_col} {draft.operator} {draft.right_col}"
        else:
            names = [draft.column]
            if isinstance(draft,Validity):
                description = f"{draft.column} is {draft.expected_format}"
            elif isinstance(draft,Range):
                description = f"{draft.column} in [{draft.min_val if draft.min_val is not None else '-∞'}, {draft.max_val if draft.max_val is not None else '∞'}]"
            else:
                description = draft.column + " in " + ", ".join(draft.allowed_values)
        if len(set(names))!=len(names) or not set(names)<=columns:
            raise HTTPException(422, "Choose distinct columns from this profile.")
        uid = "usr_"+uuid4().hex
        groups[group].append(dict(draft.model_dump(exclude={"kind","source_rule_id"}),id=uid,description=description))
        origins[uid] = RuleOrigin(id=uid,origin="custom",editable=True,source_rule_id=draft.source_rule_id).model_dump()
    rules = SuggestedRules(**groups)
    unique_checks(rules)
    b = Blueprint(id=str(uuid4()),dataset_id=dataset.id,source_sheet=parent.source_sheet,
                  provider_used=parent.provider_used,model_used=parent.model_used,
                  fallback_triggered=parent.fallback_triggered,fallback_reason=parent.fallback_reason,
                  questionnaire_json=parent.questionnaire_json,rationale_json=parent.rationale_json,
                  rules_json=rules.model_dump_json(),weights_json=request.weights.model_dump_json())
    d = BlueprintDetails(blueprint_id=b.id,parent_blueprint_id=parent_id,profile_id=detail.profile_id,
                         schema_hash=detail.schema_hash,revision_hash=digest,template_id=detail.template_id,
                         template_version=detail.template_version,
                         origins_json=json.dumps([origins[r.id] for _,r in entries(rules)]))
    return persist(db,b,d,commit=commit)
