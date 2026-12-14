"""
SQLite StateStore: lưu trạng thái tín hiệu & tiến trình xử lý nến bền vững qua mọi lần
restart VPS/Docker cho hệ thống Multi-Engine (3-Engine).
"""

from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from src.models import Direction, TradePlan, TradeStatus


class StateStore:
    def __init__(self, db_path: str = "data/signals.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    signal_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    timestamp INTEGER NOT NULL,
                    entry REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    risk_distance REAL NOT NULL,
                    atr_1h REAL NOT NULL,
                    rr_tp1 REAL NOT NULL,
                    rr_tp2 REAL NOT NULL,
                    confidence REAL NOT NULL,
                    trend_summary TEXT NOT NULL,
                    setup_reason TEXT NOT NULL,
                    strategy_name TEXT NOT NULL DEFAULT 'btc_h2b_v2_orderflow',
                    strategy_label TEXT NOT NULL DEFAULT 'BTC H2B-V2 QUANT',
                    risk_pct REAL NOT NULL DEFAULT 0.50,
                    status TEXT NOT NULL,
                    tp1_hit_time INTEGER,
                    closed_time INTEGER,
                    exit_price REAL,
                    realized_r REAL,
                    bars_held INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                )
                """
            )
            # Tự động nâng cấp schema nếu DB cũ từ bản 1-Engine chưa có cột Multi-Engine
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(signals)").fetchall()
            }
            if "strategy_name" not in cols:
                conn.execute(
                    "ALTER TABLE signals ADD COLUMN strategy_name TEXT NOT NULL DEFAULT 'btc_h2b_v2_orderflow'"
                )
            if "strategy_label" not in cols:
                conn.execute(
                    "ALTER TABLE signals ADD COLUMN strategy_label TEXT NOT NULL DEFAULT 'BTC H2B-V2 QUANT'"
                )
            if "risk_pct" not in cols:
                conn.execute(
                    "ALTER TABLE signals ADD COLUMN risk_pct REAL NOT NULL DEFAULT 0.50"
                )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def has_signal(self, signal_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM signals WHERE signal_id = ?", (signal_id,)
            ).fetchone()
            return row is not None

    def save_signal(self, plan: TradePlan) -> bool:
        """
        Lưu tín hiệu mới. Trả về `True` nếu lưu thành công, `False` nếu `signal_id`
        đã tồn tại (chống gửi trùng tuyệt đối).
        """
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO signals (
                        signal_id, symbol, direction, timestamp, entry, stop_loss,
                        tp1, tp2, risk_distance, atr_1h, rr_tp1, rr_tp2, confidence,
                        trend_summary, setup_reason, strategy_name, strategy_label,
                        risk_pct, status, tp1_hit_time, closed_time, exit_price,
                        realized_r, bars_held, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plan.signal_id,
                        plan.symbol,
                        plan.direction.value,
                        plan.timestamp,
                        plan.entry,
                        plan.stop_loss,
                        plan.tp1,
                        plan.tp2,
                        plan.risk_distance,
                        plan.atr_1h,
                        plan.rr_tp1,
                        plan.rr_tp2,
                        plan.confidence,
                        plan.trend_summary,
                        plan.setup_reason,
                        plan.strategy_name,
                        plan.strategy_label,
                        plan.risk_pct,
                        plan.status.value,
                        plan.tp1_hit_time,
                        plan.closed_time,
                        plan.exit_price,
                        plan.realized_r,
                        plan.bars_held,
                        int(time.time()),
                    ),
                )
                conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def update_signal(self, plan: TradePlan) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE signals
                SET status = ?, tp1_hit_time = ?, closed_time = ?,
                    exit_price = ?, realized_r = ?, bars_held = ?
                WHERE signal_id = ?
                """,
                (
                    plan.status.value,
                    plan.tp1_hit_time,
                    plan.closed_time,
                    plan.exit_price,
                    plan.realized_r,
                    plan.bars_held,
                    plan.signal_id,
                ),
            )
            conn.commit()

    def get_open_signals(self, strategy_name: Optional[str] = None) -> List[TradePlan]:
        with self._connect() as conn:
            if strategy_name is not None:
                rows = conn.execute(
                    "SELECT * FROM signals WHERE strategy_name = ? AND status IN (?, ?) ORDER BY timestamp ASC",
                    (strategy_name, TradeStatus.ACTIVE.value, TradeStatus.TP1_HIT.value),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM signals WHERE status IN (?, ?) ORDER BY timestamp ASC",
                    (TradeStatus.ACTIVE.value, TradeStatus.TP1_HIT.value),
                ).fetchall()
        return [self._row_to_plan(r) for r in rows]

    def get_recent_stats(self, since_ts: int) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, realized_r FROM signals WHERE timestamp >= ?",
                (since_ts,),
            ).fetchall()

        total = len(rows)
        closed = [
            r for r in rows if r["status"] not in (TradeStatus.ACTIVE.value, TradeStatus.TP1_HIT.value)
        ]
        wins = sum(1 for r in closed if (r["realized_r"] or 0.0) > 0)
        total_r = sum((r["realized_r"] or 0.0) for r in closed)
        return {
            "total_signals": total,
            "closed_signals": len(closed),
            "wins": wins,
            "total_r": round(total_r, 2),
        }

    def get_kv(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def set_kv(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
            conn.commit()

    @staticmethod
    def _row_to_plan(row: sqlite3.Row) -> TradePlan:
        return TradePlan(
            signal_id=row["signal_id"],
            symbol=row["symbol"],
            direction=Direction(row["direction"]),
            timestamp=int(row["timestamp"]),
            entry=float(row["entry"]),
            stop_loss=float(row["stop_loss"]),
            tp1=float(row["tp1"]),
            tp2=float(row["tp2"]),
            risk_distance=float(row["risk_distance"]),
            atr_1h=float(row["atr_1h"]),
            rr_tp1=float(row["rr_tp1"]),
            rr_tp2=float(row["rr_tp2"]),
            confidence=float(row["confidence"]),
            trend_summary=str(row["trend_summary"]),
            setup_reason=str(row["setup_reason"]),
            strategy_name=str(row["strategy_name"]),
            strategy_label=str(row["strategy_label"]),
            risk_pct=float(row["risk_pct"]),
            status=TradeStatus(row["status"]),
            tp1_hit_time=row["tp1_hit_time"],
            closed_time=row["closed_time"],
            exit_price=row["exit_price"],
            realized_r=row["realized_r"],
            bars_held=int(row["bars_held"]),
        )
