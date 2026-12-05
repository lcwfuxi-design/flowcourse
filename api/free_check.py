"""限免（0 积分）状态检查。

随 FlowCourse 一起分发，只用标准库，不需要额外的 worker 脚本或独立 Python 环境。

依据是 CodeBuddy 自己在本地留的产品目录缓存：

    ~/.workbuddy/cache/acc-product-config*.json

里面有两处信息可以相互印证某型号当下是否免费：
  1. ``models[].credits == "x0.00"``       —— 标价就是 0
  2. ``modelPromotions[]``                   —— 限免活动开启、覆盖该型号、折扣系数为 0、
                                                且当前时间落在活动窗口内

两条都成立才认定"限免中"。只满足一条时按"无法确认"处理，**不放行**。
宁可让用户看到"无法确认免费"，也不要替他花积分。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

CACHE_DIRS = [
    Path.home() / ".workbuddy" / "cache",
    Path.home() / ".codebuddy" / "cache",
]

FREE_CREDIT_MARKS = {"x0.00", "0.00", "0", 0, 0.0}


def _catalogue_file() -> Path | None:
    """取最新的一份产品目录缓存。"""
    newest = None
    newest_mtime = -1.0
    for base in CACHE_DIRS:
        if not base.is_dir():
            continue
        for path in base.glob("acc-product-config*.json"):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime > newest_mtime:
                newest, newest_mtime = path, mtime
    return newest


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _promo_window_covers(schedule: dict, now: datetime) -> bool:
    try:
        start = datetime.fromisoformat(str(schedule["validFrom"]))
        end = datetime.fromisoformat(str(schedule["validUntil"]))
    except (KeyError, TypeError, ValueError):
        return False
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return start <= now < end


def check(model: str = "hy4flash-free") -> tuple[bool, str]:
    """返回 (是否确认免费, 说明)。

    只有 (True, "...") 才允许发请求。其余一律视为不可确认。
    """
    path = _catalogue_file()
    if not path:
        return False, "找不到 CodeBuddy 的产品目录缓存，无法确认限免状态"

    data = _load(path)
    if not isinstance(data, dict):
        return False, "产品目录缓存读不出来（格式异常）"

    models = data.get("models") or []
    priced_free = False
    seen = False
    for item in models:
        if not isinstance(item, dict) or item.get("id") != model:
            continue
        seen = True
        if item.get("credits") in FREE_CREDIT_MARKS:
            priced_free = True
        break

    if not seen:
        return False, f"产品目录里没有型号 {model}，可能已下线或 ID 写错"
    if not priced_free:
        return False, f"型号 {model} 当前标价不是 0 积分"

    now = datetime.now(timezone.utc)
    for promo in data.get("modelPromotions") or []:
        if not isinstance(promo, dict):
            continue
        if promo.get("enabled") is not True:
            continue
        if model not in (promo.get("modelIds") or []):
            continue
        factor = (promo.get("discount") or {}).get("factor")
        if factor != 0:
            continue
        if _promo_window_covers(promo.get("schedule") or {}, now):
            return True, f"{model} 限免中（标价 0 且有生效中的 0 折活动）"

    return False, f"型号 {model} 标价为 0，但当前没有生效中的限免活动"


def snapshot(model: str = "hy4flash-free") -> dict:
    """给界面用的完整状态。"""
    ok, reason = check(model)
    path = _catalogue_file()
    return {
        "model": model,
        "free": ok,
        "reason": reason,
        "catalogue": str(path) if path else "",
    }
