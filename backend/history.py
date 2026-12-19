"""Indexed summary queries. Keep full snapshots and diagnostics out of the result set."""
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, func, select, tuple_
from sqlalchemy.orm import Session

from backend.database import (Blueprint, BlueprintTemplate, BlueprintTemplateVersion as Version,
                              QualityRun as Run, RunDetails as D, get_db)
from backend.pagination import cursor_for, decode
from backend.schemas import RunPage, RunSummary, TrendPage
from backend.storage import DIMENSIONS

router = APIRouter(prefix="/api")


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_utc: AwareDatetime | None = None
    to_utc: AwareDatetime | None = None
    cursor: str | None = Field(None,max_length=4096)
    version: int | None = Field(None,ge=1)


class RunQuery(Window):
    limit: int = Field(25,ge=1,le=100)
    q: str | None = Field(None,max_length=255)
    dataset_id: str | None = None
    sheet: str | None = None
    kind: Literal["original","cleaned","legacy"] | None = None
    health_status: Literal["Excellent","Good","Needs Attention","Critical"] | None = None
    template_id: str | None = None


class TrendQuery(Window):
    limit: int = Field(100,ge=1,le=250)
    kind: Literal["original","cleaned"] = "original"
    group_by: Literal["source","schema","template"]
    group_key: str = Field(min_length=1)


def conditions(p):
    if p.from_utc and p.to_utc and p.from_utc>=p.to_utc:
        raise HTTPException(422,"Choose an end time after the start.")
    if isinstance(p,TrendQuery):
        group = {"source":D.source_key,"schema":D.schema_hash,"template":D.template_id}[p.group_by]
        yield group==p.group_key
        template = p.group_by=="template"
    else:
        template = bool(p.template_id)
        if p.q:
            yield D.filename.contains(p.q,autoescape=True)
        for key,col in [("dataset_id",Run.dataset_id),("sheet",D.sheet),("health_status",D.health_status),("template_id",D.template_id)]:
            if getattr(p,key) is not None:
                yield col==getattr(p,key)
    if p.version:
        if not template:
            raise HTTPException(422,"Choose a template before filtering by version.")
        yield D.template_version==p.version
    if p.kind:
        yield D.kind==p.kind
    if p.from_utc:
        yield D.created_at>=p.from_utc.astimezone(timezone.utc).replace(tzinfo=None)
    if p.to_utc:
        yield D.created_at<p.to_utc.astimezone(timezone.utc).replace(tzinfo=None)


def summary(row):
    values = dict(row)
    raw = values.pop("dimension_summary_json")
    template_id,version,name,digest = [values.pop(k) for k in ("template_id","template_version","name","content_hash")]
    if name and digest:
        values["template"] = dict(template_id=template_id,version=version,name=name,content_hash=digest)
    values["created_at"] = values["created_at"].replace(tzinfo=timezone.utc).isoformat()
    values["provider_used"] = values["provider_used"] or "unknown"
    try:
        return RunSummary(**values,dimensions=json.loads(raw))
    except (TypeError,ValueError):
        return RunSummary(**values,dimensions=[dict(dimension=k,status="unknown") for k in DIMENSIONS])


def listing(db,p,where,ascending=False):
    fingerprint = p.model_dump(mode="json",exclude={"cursor","limit"})
    scorer = case((func.json_valid(Run.approved_config_json)==1,func.json_extract(Run.approved_config_json,"$.scoring_version")))
    stmt = select(D.run_id,D.created_at,D.kind,D.filename,D.sheet,D.row_count,D.col_count,D.source_key,
        D.schema_hash,D.comparison_hash,D.template_id,D.template_version,D.source_run_id,D.provisional,
        D.health_status,D.dimension_summary_json,D.analytics_json.is_not(None).label("analytics_available"),
        Run.dataset_id,Run.blueprint_id,Run.overall_score,Blueprint.provider_used,scorer.label("scoring_version"),
        BlueprintTemplate.name,Version.content_hash).select_from(D).join(Run,Run.id==D.run_id).outerjoin(
        Blueprint,Blueprint.id==Run.blueprint_id).outerjoin(BlueprintTemplate,BlueprintTemplate.id==D.template_id).outerjoin(
        Version,and_(Version.template_id==D.template_id,Version.version==D.template_version)).where(*where)
    if p.cursor is not None:
        timestamp,uid = decode(p.cursor,fingerprint,str,str)
        try:
            key = (datetime.strptime(timestamp,"%Y-%m-%dT%H:%M:%S.%f"),uid)
        except ValueError as exc:
            raise HTTPException(422,"Invalid cursor timestamp.") from exc
        pair = tuple_(D.created_at,D.run_id)
        stmt = stmt.where(pair>key if ascending else pair<key)
    order = (D.created_at,D.run_id) if ascending else (D.created_at.desc(),D.run_id.desc())
    rows = db.execute(stmt.order_by(*order).limit(p.limit+1)).mappings().all()
    token = None
    if len(rows)>p.limit:
        last = rows[p.limit-1]
        token = cursor_for(fingerprint,last.created_at.isoformat(timespec="microseconds"),last.run_id)
    return dict(items=[summary(row) for row in rows[:p.limit]],next_cursor=token)


@router.get("/runs")
def runs(p: Annotated[RunQuery, Query()],db: Session = Depends(get_db)) -> RunPage:
    return RunPage(**listing(db,p,list(conditions(p))))


@router.get("/trends")
def trends(p: Annotated[TrendQuery, Query()],db: Session = Depends(get_db)) -> TrendPage:
    where = list(conditions(p))
    total,known,distinct = db.execute(select(func.count(),func.count(D.comparison_hash),
        func.count(func.distinct(D.comparison_hash))).select_from(D).where(*where)).one()
    return TrendPage(group_by=p.group_by,group_key=p.group_key,kind=p.kind,mixed_configuration=distinct>1,
                     unknown_configuration=known<total,**listing(db,p,where,True))
