"""本地 CodeBuddy 产品目录的限免预检。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_CACHE_AGE = timedelta(hours=24)
FILE_CLOCK_TOLERANCE = timedelta(seconds=1)
FREE_PRICE_MARKS = {"x0.00", "0.00", "0"}


def _cache_dirs() -> list[Path]:
    profile = os.environ.get("CODEBUDDY_CONFIG_DIR", "").strip()
    if profile:
        return [Path(profile).expanduser().resolve() / "cache"]
    home = Path.home()
    return [home / ".workbuddy" / "cache", home / ".codebuddy" / "cache"]


def _fresh_catalogue(now: datetime) -> Path:
    catalogues: list[tuple[Path, float]] = []
    for directory in _cache_dirs():
        entries = [
            (path, path.stat().st_mtime)
            for path in directory.glob("acc-product-config*.json")
            if path.is_file()
        ]
        if entries and catalogues:
            raise ValueError("检测到两套 CodeBuddy 产品目录，请指定当前 CLI 的配置目录")
        catalogues.extend(entries)
    if not catalogues:
        raise ValueError("找不到 CodeBuddy 的产品目录缓存，无法确认限免状态")
    path, modified = max(catalogues, key=lambda entry: entry[1])
    if sum(mtime == modified for _, mtime in catalogues) > 1:
        raise ValueError("无法区分最新的 CodeBuddy 产品目录，请刷新当前 CLI 的模型列表")
    age = now.timestamp() - modified
    if not -FILE_CLOCK_TOLERANCE.total_seconds() <= age < MAX_CACHE_AGE.total_seconds():
        raise ValueError("CodeBuddy 产品目录缓存过旧或时间异常，请在 CLI 刷新后重试")
    return path


def _numeric_zero(value: object) -> bool:
    return type(value) in (int, float) and value == 0


def _promotion_active(promotion: object, model: str, now: datetime) -> bool:
    if not isinstance(promotion, dict) or promotion.get("enabled") is not True:
        return False
    ids = promotion.get("modelIds")
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids) or model not in ids:
        return False
    discount = promotion.get("discount")
    schedule = promotion.get("schedule")
    if not isinstance(discount, dict) or not isinstance(schedule, dict):
        return False
    if not _numeric_zero(discount.get("factor")):
        return False
    try:
        start = datetime.fromisoformat(schedule["validFrom"])
        end = datetime.fromisoformat(schedule["validUntil"])
    except (KeyError, TypeError, ValueError):
        return False
    return start.tzinfo is not None and end.tzinfo is not None and start <= now < end


def check(model: str = "hy4flash-free") -> tuple[bool, str]:
    """仅当近期目录同时确认零标价和生效中的活动时放行。"""
    now = datetime.now(timezone.utc)
    try:
        path = _fresh_catalogue(now)
    except ValueError as exc:
        return False, str(exc)
    except OSError:
        return False, "无法读取 CodeBuddy 产品目录缓存"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False, "产品目录缓存读不出来（格式异常）"
    if not isinstance(data, dict):
        return False, "产品目录缓存格式异常"
    models = data.get("models")
    promotions = data.get("modelPromotions")
    if not isinstance(models, list) or not isinstance(promotions, list):
        return False, "产品目录缺少有效的模型或活动列表"
    matches = [item for item in models if isinstance(item, dict) and item.get("id") == model]
    if len(matches) != 1:
        return False, f"产品目录无法唯一确认型号 {model}，可能已下线或 ID 写错"
    price = matches[0].get("credits")
    if not (_numeric_zero(price) or (isinstance(price, str) and price in FREE_PRICE_MARKS)):
        return False, f"型号 {model} 的零积分标价无法确认"
    if not any(_promotion_active(promotion, model, now) for promotion in promotions):
        return False, f"型号 {model} 没有能确认的生效限免活动"
    return True, f"{model} 限免中（近期目录显示零标价和有效活动）"


def snapshot(model: str = "hy4flash-free") -> dict:
    ok, reason = check(model)
    return {"model": model, "free": ok, "reason": reason}
