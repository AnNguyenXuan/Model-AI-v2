"""
LiveRunner 24/7 UTC cho BTC H2B-V2 (6-Station Quant Order-Flow) trên VPS Linux (Docker):
- Đánh thức đúng HH:00:10 UTC ngay sau khi nến 1H đóng hoàn toàn (chống repaint tuyệt đối).
- Tự động nạp 3 luồng Binance USDT-M Futures (Klines + Open Interest + Funding Rate 8H).
- Lưu trạng thái vị thế & tiến trình xử lý nến bền vững trong SQLite (`data/btc_h2b_v2_signals.db`).
- Ghi nhận kiểm toán trượt giá thật ra cả Telegram và `logs/btc_h2b_v2_slippage_log.csv`.
"""

from __future__ import annotations

import csv
import logging
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.backtest.engine import build_market_context
from src.data.pipeline import (
    align_higher_timeframe,
    clean_candles,
    drop_unclosed_candles,
    timeframe_to_seconds,
    validate_no_gaps,
)
from src.data.providers.base import MarketDataProvider
from src.features.registry import build_features
from src.models import Direction, TradePlan
from src.notifier.telegram import TelegramNotifier
from src.storage.state_store import StateStore
from src.strategy.factory import EngineSpec

logger = logging.getLogger("h2b_v2_bot.runner.live")


class LiveRunner:
    def __init__(
        self,
        cfg: Dict[str, Any],
        provider: MarketDataProvider,
        engines: List[EngineSpec],
        store: StateStore,
        notifier: TelegramNotifier,
    ):
        self.cfg = cfg
        self.provider = provider
        self.engines = engines
        self.engines_by_name = {e.name: e for e in engines}
        self.store = store
        self.notifier = notifier

        self.symbol = cfg["symbol"]
        self.display_symbol = cfg.get("display_symbol", "BTCUSDT")
        self.market_profile = str(cfg.get("market_profile", "crypto_24_7")).lower()
        self.tf_entry = cfg["timeframes"]["entry"]
        self.tf_trend = cfg["timeframes"]["trend"]
        self.tf_macro = cfg["timeframes"]["macro"]
        self.entry_tf_sec = timeframe_to_seconds(self.tf_entry)

        prov_cfg = cfg["data"].get("binance", {})
        self.lookback_1h = int(prov_cfg.get("live_lookback_entry", 300))
        self.lookback_4h = int(prov_cfg.get("live_lookback_trend", 260))
        self.lookback_1d = int(prov_cfg.get("live_lookback_macro", 100))

        live_cfg = cfg.get("live", {})
        self.candle_close_delay_sec = int(live_cfg.get("candle_close_delay_sec", 10))
        self.poll_sleep_max_sec = int(live_cfg.get("poll_sleep_max_sec", 30))
        self.heartbeat_hour_utc = int(live_cfg.get("heartbeat_hour_utc", 1))
        self.max_consecutive_errors = int(live_cfg.get("max_consecutive_errors", 3))
        self.slippage_log_path: Optional[str] = live_cfg.get("slippage_log_path")
        self.tp1_close_ratio = float(cfg.get("backtest", {}).get("tp1_close_ratio", 0.0))
        self.max_total_open = int(
            cfg.get("portfolio", {}).get("max_total_open_signals", len(engines))
        )

        self._stop_event = threading.Event()
        self._consecutive_errors = 0

    def request_stop(self, *_args) -> None:
        logger.info("Nhận tín hiệu dừng (SIGTERM/SIGINT), đang thoát an toàn...")
        self._stop_event.set()

    def run_once(self, now_ts: Optional[int] = None) -> Dict[str, Any]:
        """Thực thi đúng 1 chu kỳ kiểm tra trên các nến ĐÃ ĐÓNG CỬA (UTC)."""
        ref_ts = int(time.time()) if now_ts is None else now_ts

        feat_cfg = self.cfg.get("features", {})
        need_1d = bool(feat_cfg.get("macro_1d"))

        raw_1h = self.provider.fetch_candles(self.symbol, self.tf_entry, limit=self.lookback_1h)
        raw_4h = self.provider.fetch_candles(self.symbol, self.tf_trend, limit=self.lookback_4h)
        raw_1d = self.provider.fetch_candles(self.symbol, self.tf_macro, limit=self.lookback_1d) if need_1d else []

        candles_1h = drop_unclosed_candles(clean_candles(raw_1h), self.tf_entry, now_ts=ref_ts)
        candles_4h = drop_unclosed_candles(clean_candles(raw_4h), self.tf_trend, now_ts=ref_ts)
        candles_1d = drop_unclosed_candles(clean_candles(raw_1d), self.tf_macro, now_ts=ref_ts) if need_1d else []

        if not candles_1h or not candles_4h:
            logger.warning("Không đủ nến 1H hoặc 4H đã đóng cửa để đánh giá.")
            return {"status": "insufficient_data"}

        gaps = validate_no_gaps(candles_1h[-48:], self.tf_entry)
        if gaps:
            logger.warning("Phát hiện %d khoảng trống bất thường trong 48 nến %s gần nhất.", len(gaps), self.tf_entry)

        latest_1h = candles_1h[-1]
        last_processed_raw = self.store.get_kv("last_processed_1h_ts")
        last_processed_ts = int(last_processed_raw) if last_processed_raw else 0

        if latest_1h.timestamp <= last_processed_ts:
            logger.debug("Nến 1H ts=%d đã được xử lý trước đó, bỏ qua.", latest_1h.timestamp)
            self._maybe_send_heartbeat(latest_1h.close, ref_ts)
            return {"status": "already_processed", "timestamp": latest_1h.timestamp}

        # 1. Cập nhật vòng đời SL/Expired cho các vị thế đang mở
        new_candles = [c for c in candles_1h if c.timestamp > last_processed_ts]
        open_trades = self.store.get_open_signals()
        events_sent = 0
        default_planner = self.engines[0].planner

        for trade in open_trades:
            eng = self.engines_by_name.get(trade.strategy_name)
            planner = eng.planner if eng is not None else default_planner
            for bar in new_candles:
                event = planner.evaluate_active_trade(
                    trade, bar, tp1_close_ratio=self.tp1_close_ratio
                )
                if event is not None:
                    self.store.update_signal(trade)
                    self.notifier.send_trade_update(trade, event)
                    events_sent += 1
                    logger.info(
                        "Cập nhật kèo [%s] %s -> %s",
                        trade.strategy_label,
                        trade.signal_id,
                        event.value,
                    )
                    if not trade.is_open:
                        self.store.set_kv(
                            f"last_closed_1h_ts:{trade.strategy_name}", str(bar.timestamp)
                        )
                        break
                elif trade.is_open and bar.timestamp > trade.timestamp:
                    self.store.update_signal(trade)

        # 2. Tính chỉ báo & đồng bộ đa khung không look-ahead
        features_1h = build_features(candles_1h, feat_cfg.get("entry_1h", {}))
        features_4h = build_features(candles_4h, feat_cfg.get("trend_4h", {}))
        features_1d = build_features(candles_1d, feat_cfg.get("macro_1d", {})) if need_1d else {}

        aligned_4h = align_higher_timeframe(candles_1h, self.tf_entry, candles_4h, self.tf_trend)
        aligned_1d = align_higher_timeframe(candles_1h, self.tf_entry, candles_1d, self.tf_macro)

        last_idx = len(candles_1h) - 1
        idx_4h = aligned_4h[last_idx]
        idx_1d = aligned_1d[last_idx]

        new_signal_ids: List[str] = []

        if idx_4h is not None:
            ctx = build_market_context(
                display_symbol=self.display_symbol,
                i_1h=last_idx,
                idx_4h=idx_4h,
                idx_1d=idx_1d,
                candles_1h=candles_1h,
                candles_4h=candles_4h,
                candles_1d=candles_1d,
                features_1h=features_1h,
                features_4h=features_4h,
                features_1d=features_1d,
                window_1h=220,
            )

            total_open = len(self.store.get_open_signals())

            for eng in self.engines:
                kv_eval_key = f"last_eval_ts:{eng.name}"
                saved_eval = self.store.get_kv(kv_eval_key)
                if saved_eval and hasattr(eng.strategy, "set_last_eval_ts"):
                    eng.strategy.set_last_eval_ts(int(saved_eval))

                # Kiểm tra thoát chủ động theo kênh Donchian 36H
                eng_open = self.store.get_open_signals(strategy_name=eng.name)
                for open_tr in list(eng_open):
                    exit_reason = eng.strategy.should_exit(ctx, open_tr)
                    if exit_reason is not None:
                        ev = eng.planner.close_on_signal_exit(
                            open_tr,
                            exit_price=latest_1h.close,
                            closed_time=latest_1h.timestamp + self.entry_tf_sec,
                        )
                        live_px = self.provider.fetch_live_price(self.symbol)
                        self._record_slippage(
                            plan=open_tr,
                            event_type="SIGNAL_EXIT",
                            candle_close_ts=latest_1h.timestamp + self.entry_tf_sec,
                            signal_price=latest_1h.close,
                            market_price=live_px,
                            dispatch_ts=int(time.time()),
                        )
                        self.store.update_signal(open_tr)
                        self.notifier.send_trade_update(open_tr, ev, market_price=live_px)
                        self.store.set_kv(
                            f"last_closed_1h_ts:{eng.name}", str(latest_1h.timestamp)
                        )
                        events_sent += 1
                        total_open = max(0, total_open - 1)
                        logger.info(
                            "Thoát chủ động [%s] %s (%s) -> %+.2fR | signal=%.2f market=%s",
                            open_tr.strategy_label,
                            open_tr.signal_id,
                            exit_reason,
                            open_tr.realized_r or 0.0,
                            latest_1h.close,
                            f"{live_px:.2f}" if live_px is not None else "N/A",
                        )

                candidate = eng.strategy.evaluate(ctx)
                if hasattr(eng.strategy, "get_last_eval_ts"):
                    self.store.set_kv(kv_eval_key, str(eng.strategy.get_last_eval_ts()))

                if candidate is None:
                    continue

                if total_open >= self.max_total_open:
                    logger.info(
                        "Bỏ qua tín hiệu [%s] do đã đạt trần %d lệnh mở đồng thời.",
                        eng.label,
                        self.max_total_open,
                    )
                    continue

                eng_open = self.store.get_open_signals(strategy_name=eng.name)
                if len(eng_open) >= eng.planner.max_active_signals:
                    continue

                last_closed_raw = self.store.get_kv(f"last_closed_1h_ts:{eng.name}")
                last_closed_ts = int(last_closed_raw) if last_closed_raw else 0
                cooldown_sec = eng.planner.cooldown_bars_after_close * self.entry_tf_sec
                if last_closed_ts > 0 and (latest_1h.timestamp - last_closed_ts) < cooldown_sec:
                    continue

                plan = eng.planner.build_plan(
                    candidate=candidate,
                    recent_1h_candles=ctx.recent_1h_candles,
                    display_symbol=self.display_symbol,
                )
                if plan is not None and self.store.save_signal(plan):
                    live_px = self.provider.fetch_live_price(self.symbol)
                    self._record_slippage(
                        plan=plan,
                        event_type="ENTRY",
                        candle_close_ts=latest_1h.timestamp + self.entry_tf_sec,
                        signal_price=plan.entry,
                        market_price=live_px,
                        dispatch_ts=int(time.time()),
                    )
                    self.notifier.send_signal(plan, market_price=live_px)
                    new_signal_ids.append(plan.signal_id)
                    total_open += 1
                    logger.info(
                        "PHÁT TÍN HIỆU MỚI [%s]: %s %s @ %.2f (mkt=%s) | SL=%.2f | Risk=%.2f%%",
                        plan.strategy_label,
                        plan.signal_id,
                        plan.direction.value,
                        plan.entry,
                        f"{live_px:.2f}" if live_px is not None else "N/A",
                        plan.stop_loss,
                        plan.risk_pct,
                    )

        self.store.set_kv("last_processed_1h_ts", str(latest_1h.timestamp))
        self._maybe_send_heartbeat(latest_1h.close, ref_ts)

        return {
            "status": "ok",
            "timestamp": latest_1h.timestamp,
            "close": latest_1h.close,
            "events_sent": events_sent,
            "new_signal_ids": new_signal_ids,
        }

    def _record_slippage(
        self,
        plan: TradePlan,
        event_type: str,
        candle_close_ts: int,
        signal_price: float,
        market_price: Optional[float],
        dispatch_ts: int,
    ) -> None:
        if not self.slippage_log_path:
            return
        path = Path(self.slippage_log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_header = not path.exists()

        slip_bps_str = ""
        if market_price is not None and signal_price > 0:
            is_buy_action = (
                (event_type == "ENTRY" and plan.direction == Direction.BUY)
                or (event_type != "ENTRY" and plan.direction == Direction.SELL)
            )
            diff = (market_price - signal_price) if is_buy_action else (signal_price - market_price)
            slip_bps_str = f"{diff / signal_price * 10000.0:.2f}"

        fields = [
            "signal_id",
            "event_type",
            "strategy_name",
            "direction",
            "risk_pct",
            "candle_close_utc",
            "dispatch_utc",
            "latency_sec",
            "signal_price",
            "bot_market_price",
            "bot_slippage_bps",
            "user_received_price",
            "user_slippage_bps",
            "notes",
        ]
        with open(path, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            if write_header:
                writer.writeheader()
            writer.writerow(
                {
                    "signal_id": plan.signal_id,
                    "event_type": event_type,
                    "strategy_name": plan.strategy_name,
                    "direction": plan.direction.value,
                    "risk_pct": f"{plan.risk_pct:.2f}",
                    "candle_close_utc": datetime.fromtimestamp(candle_close_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                    "dispatch_utc": datetime.fromtimestamp(dispatch_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                    "latency_sec": dispatch_ts - candle_close_ts,
                    "signal_price": f"{signal_price:.2f}",
                    "bot_market_price": f"{market_price:.2f}" if market_price is not None else "",
                    "bot_slippage_bps": slip_bps_str,
                    "user_received_price": "",
                    "user_slippage_bps": "",
                    "notes": "",
                }
            )

    def _maybe_send_heartbeat(self, last_price: float, now_ts: int) -> None:
        now_dt = datetime.fromtimestamp(now_ts, tz=timezone.utc)
        today_str = now_dt.strftime("%Y-%m-%d")
        if now_dt.hour != self.heartbeat_hour_utc:
            return
        if self.store.get_kv("last_heartbeat_date") == today_str:
            return

        week_ago = now_ts - 7 * 86400
        stats = self.store.get_recent_stats(since_ts=week_ago)
        open_count = len(self.store.get_open_signals())
        active_strats = [f"{e.label} ({e.name})" for e in self.engines]
        if self.notifier.send_heartbeat(
            self.display_symbol, last_price, open_count, stats, active_strategies=active_strats
        ):
            self.store.set_kv("last_heartbeat_date", today_str)

    def _sleep_interruptible(self, total_seconds: float) -> None:
        end = time.time() + max(0.0, total_seconds)
        while not self._stop_event.is_set():
            rem = end - time.time()
            if rem <= 0:
                break
            self._stop_event.wait(timeout=min(rem, self.poll_sleep_max_sec))

    def _next_candle_run_ts(self, now_ts: int) -> int:
        step = self.entry_tf_sec
        return ((now_ts // step) + 1) * step + self.candle_close_delay_sec

    def run_forever(self) -> None:
        signal.signal(signal.SIGINT, self.request_stop)
        signal.signal(signal.SIGTERM, self.request_stop)

        labels = ", ".join(e.label for e in self.engines)
        logger.info(
            "Khởi động BTC H2B-V2 Signal Bot 24/7 (%s | TF=%s | Engines: %s)",
            self.display_symbol,
            self.tf_entry,
            labels,
        )

        self._safe_cycle()

        while not self._stop_event.is_set():
            now_ts = int(time.time())
            next_ts = self._next_candle_run_ts(now_ts)
            wait_sec = max(1, next_ts - now_ts)
            next_str = datetime.fromtimestamp(next_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            logger.info("Đợi đến mốc đóng nến tiếp theo: %s (sau %ds)", next_str, wait_sec)

            self._sleep_interruptible(wait_sec)
            if self._stop_event.is_set():
                break

            self._safe_cycle()

        logger.info("BTC H2B-V2 Signal Bot (%s) đã dừng an toàn.", self.display_symbol)

    def _safe_cycle(self) -> None:
        try:
            res = self.run_once()
            self._consecutive_errors = 0
            logger.info("Chu kỳ hoàn tất: %s", res)
        except Exception as exc:
            self._consecutive_errors += 1
            logger.exception("Lỗi trong chu kỳ live (lần liên tiếp %d): %s", self._consecutive_errors, exc)
            if self._consecutive_errors == self.max_consecutive_errors:
                self.notifier.send_error_alert(str(exc))
