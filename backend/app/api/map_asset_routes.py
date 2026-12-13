"""共享 GeoJSON 地图资产接口（交互式 ECharts 地图按需加载）。"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.auth.dependencies import require_current_user
from app.services.map_assets import available_region_names, boundaries_for_region

router = APIRouter(
    prefix="/api/map-assets",
    tags=["map-assets"],
    dependencies=[Depends(require_current_user)],
)


@router.get("")
async def get_map_asset(
    region: str | None = Query(default=None, max_length=64, description="省全名/简称/拼音/adcode；缺省或全国别名返回全国边界"),
) -> Response:
    # 首次调用会读 ~3MB 边界资产、全国序列化也在数十毫秒级，按事件循环纪律放线程。
    boundaries = await asyncio.to_thread(boundaries_for_region, region)
    if boundaries is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "unknown_map_region",
                "region": region,
                "available": available_region_names(),
            },
        )
    payload = await asyncio.to_thread(
        lambda: json.dumps(boundaries, ensure_ascii=False, separators=(",", ":"))
    )
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Cache-Control": "private, max-age=86400"},
    )
