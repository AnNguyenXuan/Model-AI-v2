"""Interface chung cho mọi chiến lược phát hiện tín hiệu."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from src.models import MarketContext, SignalCandidate, TradePlan


class BaseStrategy(ABC):
    @abstractmethod
    def evaluate(self, ctx: MarketContext) -> Optional[SignalCandidate]:
        """
        Đánh giá trạng thái thị trường tại thời điểm nến entry vừa đóng.
        Trả về `SignalCandidate` nếu có tín hiệu đạt chuẩn, ngược lại trả về `None`.
        """
        raise NotImplementedError

    def should_exit(self, ctx: MarketContext, trade: TradePlan) -> Optional[str]:
        """
        Tùy chọn cho chiến lược có cơ chế thoát chủ động (vd phá kênh Donchian ngược chiều).
        Trả về chuỗi lý do thoát lệnh nếu cần đóng vị thế ở nến kế tiếp, mặc định `None`.
        """
        return None
