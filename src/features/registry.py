"""
Feature Registry: ánh xạ tên hàm chỉ báo trong `config.yaml` sang hàm Python thật.

Hỗ trợ cả chỉ báo trả về 1 series (`ema`, `rsi`, `atr`, `adx`) và chỉ báo trả về
nhiều series dạng dict (`macd` -> `<alias>_line`, `<alias>_signal`, `<alias>_hist`),
khắc phục hoàn toàn lỗi crash tuple của phiên bản cũ.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional

from src.features.indicators import adx, atr, ema, macd, rsi
from src.models import Candle

INDICATOR_REGISTRY: Dict[str, Callable] = {
    "ema": ema,
    "rsi": rsi,
    "atr": atr,
    "adx": adx,
    "macd": macd,
}


def build_features(
    candles: List[Candle], indicator_specs: Dict[str, dict]
) -> Dict[str, List[Optional[float]]]:
    """Tính toàn bộ feature cho một chuỗi nến theo đặc tả trong `config.yaml`."""
    features: Dict[str, List[Optional[float]]] = {}
    for alias, raw_spec in indicator_specs.items():
        spec = dict(raw_spec)
        func_name = spec.pop("func", None)
        if not func_name:
            raise ValueError(f"Feature '{alias}' thiếu khóa 'func' trong config.yaml")

        func = INDICATOR_REGISTRY.get(func_name)
        if func is None:
            raise ValueError(
                f"Indicator '{func_name}' (feature '{alias}') chưa đăng ký. "
                f"Hợp lệ: {sorted(INDICATOR_REGISTRY)}"
            )

        output = func(candles, **spec)
        if isinstance(output, dict):
            for sub_name, series in output.items():
                features[f"{alias}_{sub_name}"] = series
        else:
            features[alias] = output

    return features


def slice_features_at(
    features: Dict[str, List[Optional[float]]], index: int
) -> Dict[str, Optional[float]]:
    """Trích snapshot giá trị của toàn bộ feature tại đúng chỉ số nến `index`."""
    return {name: series[index] for name, series in features.items()}
