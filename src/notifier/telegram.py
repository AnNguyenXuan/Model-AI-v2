"""
TelegramNotifier: gửi tín hiệu Vàng (Entry, SL, TP1, TP2), cập nhật trạng thái
chạm TP/SL, báo cáo sức khỏe hàng ngày (Heartbeat) và cảnh báo lỗi hệ thống.
"""

from __future__ import annotations

import html
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import requests

from src.models import Direction, TradePlan, TradeStatus

logger = logging.getLogger("h2b_v2_bot.notifier.telegram")


class TelegramNotifier:
    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        enabled: bool = True,
        tz_offset_hours: int = 7,
        timeout_sec: int = 10,
        max_retries: int = 3,
        asset_name: str = "VÀNG",
        asset_icon: str = "🟡",
        bot_title: str = "GOLD BOT",
        container_name: str = "gold-signal-bot",
        entry_tf_label: str = "1H",
        entry_tf_sec: int = 3600,
        signal_footer: str = "Gợi ý: Chốt 50% khối lượng tại TP1, giữ 50% còn lại hướng tới TP2.",
    ):
        self.bot_token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        self.enabled = enabled
        self.local_tz = timezone(timedelta(hours=tz_offset_hours))
        self.tz_label = f"UTC+{tz_offset_hours}" if tz_offset_hours >= 0 else f"UTC{tz_offset_hours}"
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.asset_name = asset_name
        self.asset_icon = asset_icon
        self.bot_title = bot_title
        self.container_name = container_name
        self.entry_tf_label = entry_tf_label
        self.entry_tf_sec = int(entry_tf_sec)
        self.signal_footer = signal_footer

    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send_raw(self, text_html: str) -> bool:
        """Gửi tin nhắn HTML lên Telegram kèm retry."""
        if not self.enabled:
            logger.info("Telegram đang tắt (telegram.enabled=false), bỏ qua gửi tin.")
            return False

        if not self.is_configured():
            logger.warning("Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID trong .env.")
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        for attempt in range(1, self.max_retries + 1):
            try:
                resp = requests.post(url, json=payload, timeout=self.timeout_sec)
                if resp.status_code == 200:
                    return True
                logger.warning(
                    "Telegram trả mã %d (lần %d/%d): %s",
                    resp.status_code,
                    attempt,
                    self.max_retries,
                    resp.text[:200],
                )
            except requests.RequestException as exc:
                logger.warning(
                    "Lỗi mạng gửi Telegram (lần %d/%d): %s",
                    attempt,
                    self.max_retries,
                    exc,
                )
            if attempt < self.max_retries:
                time.sleep(2.0 * attempt)

        logger.error("Gửi tin nhắn Telegram thất bại sau %d lần thử.", self.max_retries)
        return False

    def format_signal_message(
        self,
        plan: TradePlan,
        market_price: Optional[float] = None,
    ) -> str:
        """Định dạng tin nhắn tín hiệu mới rõ ràng, thoát ký tự HTML an toàn."""
        icon = "🟢" if plan.direction == Direction.BUY else "🔴"
        sl_atr_mult = (plan.risk_distance / plan.atr_1h) if plan.atr_1h > 0 else 0.0
        tp1_dist = abs(plan.tp1 - plan.entry)
        tp2_dist = abs(plan.tp2 - plan.entry)

        close_ts = plan.timestamp + self.entry_tf_sec
        dt_utc = datetime.fromtimestamp(close_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        dt_local = datetime.fromtimestamp(close_ts, tz=self.local_tz).strftime(
            f"%H:%M {self.tz_label}"
        )

        trend_safe = html.escape(plan.trend_summary)
        setup_safe = html.escape(plan.setup_reason)
        id_safe = html.escape(plan.signal_id)
        sym_safe = html.escape(plan.symbol)
        label_safe = html.escape(plan.strategy_label)
        name_safe = html.escape(plan.strategy_name)

        mkt_line = ""
        if market_price is not None and plan.entry > 0:
            if plan.direction == Direction.BUY:
                slip_bps = (market_price - plan.entry) / plan.entry * 10000.0
            else:
                slip_bps = (plan.entry - market_price) / plan.entry * 10000.0
            mkt_line = (
                f"📡 <b>Giá thị trường gửi:</b> <code>{market_price:,.2f}</code> "
                f"(trượt <code>{slip_bps:+.1f} bps</code>)\n"
            )

        return (
            f"{self.asset_icon} <b>TÍN HIỆU {html.escape(self.asset_name)} ({sym_safe}) — {icon} {plan.direction.value} [{label_safe}]</b>\n"
            f"🧠 <b>Chiến lược:</b> {label_safe} (<code>{name_safe}</code>)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 <b>Entry (tín hiệu):</b> <code>{plan.entry:,.2f}</code>\n"
            f"{mkt_line}"
            f"🛑 <b>Stop Loss:</b>  <code>{plan.stop_loss:,.2f}</code> (-{plan.risk_distance:.2f} USD | {sl_atr_mult:.1f} ATR)\n"
            f"🎯 <b>TP1 ({plan.rr_tp1:.1f}R):</b> <code>{plan.tp1:,.2f}</code> (+{tp1_dist:.2f} USD)\n"
            f"🎯 <b>TP2 ({plan.rr_tp2:.1f}R):</b> <code>{plan.tp2:,.2f}</code> (+{tp2_dist:.2f} USD)\n"
            f"⚖️ <b>Rủi ro gợi ý:</b> {plan.risk_pct:.2f}% tài khoản\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Xu hướng:</b>   {trend_safe}\n"
            f"📌 <b>Setup:</b>      {setup_safe}\n"
            f"⚡ <b>Độ tin cậy:</b> {int(plan.confidence * 100)}%\n"
            f"⏰ <b>Thời gian:</b>  {dt_utc} ({dt_local})\n"
            f"🆔 <b>Signal ID:</b>  <code>#{id_safe}</code>\n"
            f"<i>{html.escape(self.signal_footer)}</i>"
        )

    def send_signal(self, plan: TradePlan, market_price: Optional[float] = None) -> bool:
        return self.send_raw(self.format_signal_message(plan, market_price=market_price))

    def format_update_message(
        self,
        plan: TradePlan,
        event: TradeStatus,
        market_price: Optional[float] = None,
    ) -> str:
        sym = html.escape(plan.symbol)
        sig_id = html.escape(plan.signal_id)
        lbl = html.escape(plan.strategy_label)
        sname = html.escape(plan.strategy_name)
        strat_line = f"🧠 <b>Chiến lược:</b> {lbl} (<code>{sname}</code>)\n"
        r_str = f"{plan.realized_r:+.2f}R" if plan.realized_r is not None else "N/A"
        exit_str = f"{plan.exit_price:,.2f}" if plan.exit_price is not None else "N/A"

        if event == TradeStatus.TP1_HIT:
            return (
                f"🎯 <b>CHẠM TP1 — {sym} {plan.direction.value} [{lbl}]</b> (<code>#{sig_id}</code>)\n"
                f"{strat_line}"
                f"Giá đã đạt mục tiêu TP1 <code>{plan.tp1:,.2f}</code> (+{plan.rr_tp1:.1f}R).\n"
                f"👉 Chốt 50% vị thế và giữ phần còn lại theo kế hoạch hướng tới TP2 <code>{plan.tp2:,.2f}</code>."
            )
        if event == TradeStatus.TP2_HIT:
            return (
                f"✅ <b>HOÀN TẤT TP2 — {sym} {plan.direction.value} [{lbl}]</b> (<code>#{sig_id}</code>)\n"
                f"{strat_line}"
                f"Giá chạm mục tiêu TP2 <code>{plan.tp2:,.2f}</code>.\n"
                f"📈 Kết quả ròng ước tính: <b>{r_str}</b> (giữ {plan.bars_held} nến {self.entry_tf_label})."
            )
        if event == TradeStatus.BE_HIT:
            return (
                f"🛡️ <b>ĐÓNG HÒA VỐN (BE) — {sym} {plan.direction.value} [{lbl}]</b> (<code>#{sig_id}</code>)\n"
                f"{strat_line}"
                f"Phần vị thế còn lại đã đóng tại Entry <code>{plan.entry:,.2f}</code> sau khi chạm TP1.\n"
                f"📈 Kết quả bảo toàn: <b>{r_str}</b>."
            )
        if event == TradeStatus.SL_HIT:
            return (
                f"🛑 <b>CHẠM STOP LOSS — {sym} {plan.direction.value} [{lbl}]</b> (<code>#{sig_id}</code>)\n"
                f"{strat_line}"
                f"Giá chạm SL <code>{exit_str}</code>.\n"
                f"📉 Kết quả: <b>{r_str}</b> (giữ {plan.bars_held} nến {self.entry_tf_label})."
            )
        if event == TradeStatus.SIGNAL_EXIT:
            mkt_part = ""
            if market_price is not None and plan.exit_price and plan.exit_price > 0:
                if plan.direction == Direction.BUY:
                    slip_bps = (plan.exit_price - market_price) / plan.exit_price * 10000.0
                else:
                    slip_bps = (market_price - plan.exit_price) / plan.exit_price * 10000.0
                mkt_part = (
                    f"\n📡 Giá thị trường lúc gửi: <code>{market_price:,.2f}</code> "
                    f"(trượt <code>{slip_bps:+.1f} bps</code>)."
                )
            return (
                f"🔄 <b>TÍN HIỆU THOÁT LỆNH — {sym} {plan.direction.value} [{lbl}]</b> (<code>#{sig_id}</code>)\n"
                f"{strat_line}"
                f"Đóng vị thế chủ động theo kênh thoát tại giá tín hiệu <code>{exit_str}</code>.{mkt_part}\n"
                f"📊 Kết quả ròng ước tính: <b>{r_str}</b> (giữ {plan.bars_held} nến {self.entry_tf_label})."
            )
        return (
            f"⌛ <b>HẾT HẠN KÈO — {sym} {plan.direction.value} [{lbl}]</b> (<code>#{sig_id}</code>)\n"
            f"{strat_line}"
            f"Đóng theo giá đóng cửa <code>{exit_str}</code> sau {plan.bars_held} nến {self.entry_tf_label}.\n"
            f"📊 Kết quả ước tính: <b>{r_str}</b>."
        )

    def send_trade_update(
        self,
        plan: TradePlan,
        event: TradeStatus,
        market_price: Optional[float] = None,
    ) -> bool:
        return self.send_raw(self.format_update_message(plan, event, market_price=market_price))

    def send_heartbeat(
        self,
        symbol: str,
        last_price: float,
        open_count: int,
        weekly_stats: Dict[str, Any],
        active_strategies: Optional[list[str]] = None,
    ) -> bool:
        now_local = datetime.now(self.local_tz).strftime(f"%Y-%m-%d %H:%M {self.tz_label}")
        strat_line = ""
        if active_strategies:
            strat_line = f"🧠 Chiến lược: <b>{html.escape(', '.join(active_strategies))}</b>\n"
        msg = (
            f"{self.asset_icon} <b>{html.escape(self.bot_title)} HEARTBEAT — {html.escape(symbol)}</b>\n"
            f"{strat_line}"
            f"⏰ Thời điểm: {now_local}\n"
            f"💰 Giá đóng cửa {self.entry_tf_label} gần nhất: <code>{last_price:,.2f}</code>\n"
            f"📂 Tín hiệu đang mở: <b>{open_count}</b>\n"
            f"📊 7 ngày qua: {weekly_stats.get('total_signals', 0)} tín hiệu | "
            f"Đã đóng: {weekly_stats.get('closed_signals', 0)} "
            f"(Thắng: {weekly_stats.get('wins', 0)}, Tổng: {weekly_stats.get('total_r', 0.0):+.2f}R)"
        )
        return self.send_raw(msg)

    def send_error_alert(self, error_detail: str) -> bool:
        safe = html.escape(error_detail[:500])
        msg = (
            f"⚠️ <b>CẢNH BÁO LỖI HỆ THỐNG {html.escape(self.bot_title)}</b>\n"
            f"Bot gặp lỗi liên tiếp khi lấy dữ liệu/xử lý:\n"
            f"<code>{safe}</code>\n"
            f"Vui lòng kiểm tra <code>docker logs {html.escape(self.container_name)}</code> trên VPS."
        )
        return self.send_raw(msg)

    def send_test_message(self) -> bool:
        now_local = datetime.now(self.local_tz).strftime(f"%Y-%m-%d %H:%M:%S {self.tz_label}")
        msg = (
            f"✅ <b>Kết nối Telegram thành công!</b>\n"
            f"{html.escape(self.bot_title)} ({html.escape(self.asset_name)} - {self.entry_tf_label}) đã sẵn sàng gửi tín hiệu.\n"
            f"⏰ {now_local}"
        )
        return self.send_raw(msg)
