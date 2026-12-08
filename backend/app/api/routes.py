"""API routes - Basic configuration endpoints."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
import structlog

from app.api.tool_routes import router as tool_router

from app.auth.dependencies import require_admin_user

logger = structlog.get_logger()

router = APIRouter()


class ConfigResponse(BaseModel):
    """Response model for config endpoint."""

    amapPublicKey: Optional[str] = None
    features: dict = {}


@router.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "service": "atmospheric-environment-decision-support-api",
        "version": "1.0.0",
    }


@router.options("/config")
async def config_options():
    """Handle OPTIONS preflight request for /config endpoint."""
    return {}


# =============== ERA5 历史数据补采 API ===============

class ERA5HistoricalFetchRequest(BaseModel):
    """ERA5历史数据补采请求"""
    date: str  # 日期字符串 (YYYY-MM-DD)


@router.post("/fetchers/era5/historical", dependencies=[Depends(require_admin_user)])
async def fetch_era5_historical(request: ERA5HistoricalFetchRequest):
    """
    手动触发ERA5历史数据补采

    用于补采指定日期的ERA5气象数据（广东省全境825个网格点）
    """
    try:
        from app.fetchers.weather.era5_fetcher import ERA5Fetcher
        from datetime import datetime

        # 验证日期格式
        try:
            target_date = datetime.strptime(request.date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD")

        # 不能选择未来日期
        if target_date.date() > datetime.now().date():
            raise HTTPException(status_code=400, detail="Cannot fetch data for future dates")

        # 创建 fetcher 实例并执行
        fetcher = ERA5Fetcher()
        result = await fetcher.fetch_and_store_for_date(request.date)

        if result.get("success"):
            return {
                "success": True,
                "message": f"ERA5 data fetched successfully for {request.date}",
                "data": result
            }
        else:
            return {
                "success": False,
                "message": f"ERA5 data fetch completed with errors for {request.date}",
                "data": result
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("era5_historical_fetch_failed", date=request.date, error=str(e))
        raise HTTPException(status_code=500, detail=f"Failed to fetch ERA5 historical data: {str(e)}")


# Canonical tools API (mounted under /api by core.routing).
router.include_router(tool_router)
