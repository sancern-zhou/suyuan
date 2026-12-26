"""管理员个人评测集。历史业务记录只读。"""
import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field

from app.agent.evaluation import EvaluationStore
from app.auth.dependencies import require_admin_user
from app.services import jiangsu_review_evaluation as evaluation
from app.services import jiangsu_review_evaluation_report as reports
from app.utils.path_config import get_data_registry

Scene = Literal['order', 'event']
router = APIRouter(prefix='/api/jiangsu/review-evaluation', dependencies=[Depends(require_admin_user)])


class Selection(BaseModel):
    review_id: str = Field(pattern=r'^review_[0-9a-f]{32}$')
    version: int = Field(ge=1)


class Batch(BaseModel):
    scene: Scene
    name: str = Field(min_length=1, max_length=80)
    items: list[Selection] = Field(min_length=1, max_length=20)


class Label(BaseModel):
    case_id: str = Field(pattern=r'^[0-9a-f]{64}$')
    expected: str = Field(max_length=16)
    # 判定说明选填：评测对照的是结论，说明只供评分后回看。
    note: str = Field(default='', max_length=1000)


def _store(user=Depends(require_admin_user)):
    return EvaluationStore(get_data_registry() / 'evaluations', 'jiangsu-ops', user.id)


async def _call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except FileNotFoundError as exc:
        raise HTTPException(404, '评测记录不存在') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/event-checks')
async def event_checks(baseline: str | None = Query(None, pattern='^[a-f0-9]{64}$'),
                       since: AwareDatetime | None = Query(None), until: AwareDatetime | None = Query(None),
                       store=Depends(_store)):
    """扫描已完成执行并评分。默认自现行口径适用起点（2026-12-13）起；since/until 须带时区，
    按执行完成时间取闭区间。指定报告时仅对它的冻结判据重新评分。"""
    return await _call(evaluation.submit_checks, store, baseline, since, until)


@router.get('/event-checks/{rid}')
async def event_report(rid: str, store=Depends(_store)):
    return await _call(reports.report, store, rid)


@router.get('/event-checks/{rid}/bundles')
async def review_bundles(rid: str, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=20),
                         store=Depends(_store)):
    return {'items': await _call(reports.bundles, store, rid, offset, limit)}


@router.post('/event-verdicts')
async def event_verdict(body: reports.Verdict, store=Depends(_store)):
    return {'verdict_id': await _call(reports.import_verdict, store, body)}


@router.get('/event-verdicts/{vid}')
async def event_verdict_record(vid: str, store=Depends(_store)):
    return await _call(reports.verdict_record, store, vid)


@router.get('/sources')
async def sources(scene: Scene, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    return {'items': await _call(evaluation.sources.list_sources, scene, limit, offset)}


@router.get('/datasets')
async def datasets(scene: Scene, store=Depends(_store)):
    return {'items': await _call(evaluation.catalog, store, scene)}


@router.post('/datasets')
async def freeze(body: Batch, store=Depends(_store)):
    return await _call(evaluation.freeze, store, body.scene, body.name, [i.model_dump() for i in body.items])


@router.get('/datasets/{key}')
async def detail(key: str, store=Depends(_store)):
    return await _call(evaluation.detail, store, key)


@router.get('/datasets/{key}/cases/{cid}')
async def evidence(key: str, cid: str, store=Depends(_store)):
    return await _call(evaluation.evidence, store, key, cid)


@router.post('/datasets/{key}/labels')
async def label(key: str, body: Label, store=Depends(_store)):
    return await _call(evaluation.label, store, key, body.case_id, body.expected, body.note)


@router.post('/datasets/{key}/score')
async def score(key: str, store=Depends(_store)):
    """提交评分作业；后台 worker 完成后经 result 揭示 AI 结论与指标。"""
    return await _call(evaluation.submit_score, store, key)


@router.get('/jobs/{job_id}')
async def job(job_id: str, store=Depends(_store)):
    return await _call(evaluation.job_status, store, job_id)


@router.get('/datasets/{key}/result')
async def result(key: str, store=Depends(_store)):
    return await _call(evaluation.result, store, key)
