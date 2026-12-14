"""Factory khởi tạo các Engine chiến lược BTC từ `config/config.yaml`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

from src.data.pipeline import timeframe_to_seconds
from src.risk.trade_planner import TradePlanner
from src.strategy.base import BaseStrategy
from src.strategy.btc.orderflow_delta import BtcOrderFlowDeltaStrategy
from src.strategy.btc.orderflow_delta_v2 import BtcOrderFlowDeltaV2Strategy
from src.strategy.btc.turtle_breakout import BtcTurtleBreakoutStrategy


@dataclass
class EngineSpec:
    name: str
    label: str
    tag: str
    risk_pct: float
    strategy: BaseStrategy
    planner: TradePlanner


_STRATEGY_CLASSES = {
    "btc_orderflow_delta_v2_1h": BtcOrderFlowDeltaV2Strategy,
    "btc_orderflow_delta_1h": BtcOrderFlowDeltaStrategy,
    "btc_turtle_1h": BtcTurtleBreakoutStrategy,
}


def build_engines(cfg: Dict[str, Any]) -> List[EngineSpec]:
    """Khởi tạo tất cả các nhánh có `enabled: true` trong `cfg["engines"]`."""
    entry_tf = cfg.get("timeframes", {}).get("entry", "1h")
    entry_tf_sec = timeframe_to_seconds(entry_tf)

    engines_cfg = cfg.get("engines")
    if not engines_cfg:
        raise ValueError("Thiếu cấu hình `engines` trong file YAML.")

    specs: List[EngineSpec] = []
    for item in engines_cfg:
        if not item.get("enabled", True):
            continue
        engine_type = item["type"]
        cls = _STRATEGY_CLASSES.get(engine_type)
        if cls is None:
            raise ValueError(
                f"Loại strategy '{engine_type}' không hợp lệ. Hỗ trợ: {sorted(_STRATEGY_CLASSES)}"
            )
        name = str(item["name"])
        label = str(item.get("label", name.upper()))
        tag = str(item.get("tag", name[:6].upper()))
        risk_pct = float(item.get("risk_per_trade_pct", 0.50))

        strat = cls(item.get("strategy", {}), name=name, label=label, tag=tag)
        planner = TradePlanner(item.get("risk", {}), risk_pct=risk_pct, entry_tf_sec=entry_tf_sec)
        specs.append(
            EngineSpec(
                name=name,
                label=label,
                tag=tag,
                risk_pct=risk_pct,
                strategy=strat,
                planner=planner,
            )
        )

    if not specs:
        raise ValueError("Không có nhánh Engine nào đang bật (`enabled: true`) trong config.yaml.")
    return specs
