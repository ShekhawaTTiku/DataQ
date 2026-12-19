"""Portable defaults derived only from saved original approvals."""
import json
import unicodedata
from datetime import timezone
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select, func, tuple_, delete
from sqlalchemy.exc import IntegrityError

from backend import rules
from backend.database import RunDetails, Blueprint, BlueprintDetails, BlueprintTemplate as T, BlueprintTemplateVersion as V
from backend.pagination import cursor_for, decode
from backend.schemas import ContextQuestionnaire, TemplateDetail, TemplateMatch, TemplatePage, DimensionWeights
from backend.scoring import SCORING_VERSION
from backend.storage import canonical_hash, schema_hash


class Source(rules.Strict):
    dataset_id: str
    run_id: str


class Create(Source):
    name: str = Field(min_length=1,max_length=100)


class Append(Source):
    expected_version: int = Field(ge=1)


class Selection(rules.Strict):
    profile_id: str
    template_id: str
    version: int = Field(ge=1)


class Apply(Selection):
    questionnaire: ContextQuestionnaire
    acknowledge_type_changes: bool = False


def key(value):
    return unicodedata.normalize("NFKC",value).strip().casefold()


def summary(name,v):
    return dict(name=name,template_id=v.template_id,version=v.version,content_hash=v.content_hash,
                created_at=v.created_at.replace(tzinfo=timezone.utc).isoformat(),
                schema_hash=v.schema_hash,scoring_version=v.scoring_version)


def detail(db, tid, version):
    t,v = db.get(T,tid), db.get(V,(tid,version))
    if not t or not v:
        raise HTTPException(404,"Template version not found.")
    try:
        data = TemplateDetail(**summary(t.name,v),columns=json.loads(v.columns_json),
            questionnaire=json.loads(v.context_json),weights=json.loads(v.weights_json),
            rules=json.loads(v.rules_json),origins=json.loads(v.origins_json))
        if digest(data)!=v.content_hash:
            raise ValueError()
        return data
    except (ValueError,TypeError) as exc:
        raise HTTPException(409,"Template evidence changed. Choose another version.") from exc


def digest(data):
    return canonical_hash("template:1",data.model_dump(mode="json",exclude={"created_at","content_hash"}))


def save(db, report, payload, tid):
    config = report.approved_config
    if not config or config.cleaning or config.scoring_version!=SCORING_VERSION or not config.file_sha256:
        raise HTTPException(409,"Choose a verified original run.")
    columns = [dict(name=c.name,inferred_type=c.inferred_type) for c in report.column_diagnostics]
    if not columns or (config.evidence and config.evidence.schema_hash!=schema_hash(columns)):
        raise HTTPException(409,"The saved column evidence is unavailable.")
    origins = config.evidence.origins if config.evidence else []
    if not origins:
        origins = [rules.RuleOrigin(id=r.id,origin="local" if report.provider_used=="default_fallback" else "planner",
                                   editable=False) for _,r in rules.entries(config.rules)]
    if tid:
        t = db.get(T,tid)
        if not t:
            raise HTTPException(404,"Template not found.")
        latest = db.scalar(select(func.max(V.version)).filter_by(template_id=tid))
        if latest!=payload.expected_version:
            raise HTTPException(409,f"Current version is {latest}. Refresh and review before saving.")
        version = latest+1
    else:
        if not key(payload.name):
            raise HTTPException(422,"Enter a template name.")
        t = T(id=str(uuid4()),name=payload.name.strip(),name_key=key(payload.name))
        version = 1
    try:
        db.add(t)
        db.flush()
        v = V(template_id=t.id,version=version,columns_json=json.dumps(columns),schema_hash=schema_hash(columns),
              scoring_version=config.scoring_version,context_json=config.questionnaire.model_dump_json(),
              weights_json=config.weights.model_dump_json(),rules_json=config.rules.model_dump_json(),
              origins_json=json.dumps([o.model_dump() for o in origins]),content_hash="")
        db.add(v)
        db.flush()
        result = TemplateDetail(**summary(t.name,v),columns=columns,questionnaire=config.questionnaire,
                                weights=config.weights,rules=config.rules,origins=origins)
        v.content_hash = result.content_hash = digest(result)
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409,"Name or version already exists. Refresh templates and try again.") from exc


def listing(db,q,cursor,limit,tid=None):
    filters = [q,tid]
    stmt = select(T.name,T.name_key,V).join(V,V.template_id==T.id)
    if tid:
        if not db.get(T,tid):
            raise HTTPException(404,"Template not found.")
        stmt = stmt.where(T.id==tid).order_by(V.version.desc())
        if cursor is not None:
            stmt = stmt.where(V.version<decode(cursor,filters,int)[0])
    else:
        latest = select(V.template_id,func.max(V.version).label("latest")).group_by(V.template_id).subquery()
        stmt = stmt.join(latest,(latest.c.template_id==T.id)&(latest.c.latest==V.version)).order_by(T.name_key,T.id)
        if q:
            stmt = stmt.where(T.name_key.contains(key(q),autoescape=True))
        if cursor is not None:
            stmt = stmt.where(tuple_(T.name_key,T.id)>tuple(decode(cursor,filters,str,str)))
    rows = db.execute(stmt.limit(limit+1)).all()
    token = None
    if len(rows)>limit:
        _,name_key,v = rows[limit-1]
        token = cursor_for(filters,v.version) if tid else cursor_for(filters,name_key,v.template_id)
    return TemplatePage(items=[summary(name,v) for name,_,v in rows[:limit]],next_cursor=token)


def match(db,dataset,p):
    t = detail(db,p.template_id,p.version)
    columns = json.loads(dataset.profile_json)["columns"]
    current = {c["name"]:c["inferred_type"] for c in columns}
    expected = {c.name:c.inferred_type for c in t.columns}
    context = {k:getattr(t.questionnaire,k) for k in ("primary_key_column","date_column")}
    operands = {r.id:({r.left_col,r.right_col} if hasattr(r,"left_col") else {r.column}) for _,r in rules.entries(t.rules)}
    required = set(context.values()).difference({None}).union(*operands.values())
    changed = {k for k in expected.keys()&current.keys() if expected[k]!=current[k]}
    affected = changed | (required-current.keys())
    ambiguous = (len(current)!=len(columns) or len(expected)!=len(t.columns)
                 or len({key(c) for c in current})!=len(current) or len({key(c) for c in expected})!=len(expected))
    return TemplateMatch(template=t,profile_id=p.profile_id,missing_columns=sorted(expected.keys()-current.keys()),
        required_missing=sorted(required-current.keys()),extra_columns=sorted(current.keys()-expected.keys()),
        type_changes=[dict(name=k,expected=expected[k],actual=current[k]) for k in sorted(changed)],
        affected_rule_ids=[i for i,names in operands.items() if names & affected],
        affected_context_fields=[k for k,v in context.items() if v in affected],
        can_apply=not ambiguous and required<=current.keys() and t.scoring_version==SCORING_VERSION)


def apply(db,dataset,p):
    m = match(db,dataset,p)
    if not m.can_apply or (m.type_changes and not p.acknowledge_type_changes):
        raise HTTPException(409,"Review missing columns and acknowledge type changes or choose another template.")
    t = m.template
    ids = {o.id:("usr_" if o.editable else "tpl_")+uuid4().hex for o in t.origins}
    for _,r in rules.entries(t.rules):
        r.id = ids[r.id]
    origins = [dict(id=ids[o.id],origin="template",editable=o.editable,original_origin=o.original_origin or o.origin,
                    source_rule_id=ids.get(o.source_rule_id)) for o in t.origins]
    b = Blueprint(id=str(uuid4()),dataset_id=dataset.id,source_sheet=dataset.selected_sheet,provider_used="template",
        model_used=f"{t.template_id} v{t.version}",fallback_triggered=False,questionnaire_json=p.questionnaire.model_dump_json(),
        weights_json=t.weights.model_dump_json(), rules_json=t.rules.model_dump_json(),
        rationale_json=json.dumps(dict(overall_strategy=f"Review inherited checks from {t.name} v{t.version}.",
          dimension_rationales={k:f"Inherited {value}% from the saved template." for k,value in t.weights.model_dump().items()})))
    d = BlueprintDetails(blueprint_id=b.id,profile_id=p.profile_id,schema_hash=schema_hash(json.loads(dataset.profile_json)["columns"]),
        template_id=t.template_id,template_version=t.version,origins_json=json.dumps(origins),
        revision_hash=canonical_hash("apply:1",[t.content_hash,p.model_dump(mode="json")]))
    return rules.persist(db,b,d)


def remove(db,tid,version):
    """Only remove an unused version family, preserving all referenced evidence."""
    latest = db.scalar(select(func.max(V.version)).filter_by(template_id=tid))
    if latest is None:
        raise HTTPException(404,"Template not found.")
    if latest!=version:
        raise HTTPException(409,f"Current version is {latest}. Refresh templates before deleting.")
    for model in (BlueprintDetails,RunDetails):
        if db.scalar(select(model.template_id).filter_by(template_id=tid).limit(1)):
            raise HTTPException(409,"Saved blueprints or runs still reference this template.")
    db.execute(delete(V).where(V.template_id==tid))
    db.execute(delete(T).where(T.id==tid))
    db.commit()
    return {"deleted":tid}
