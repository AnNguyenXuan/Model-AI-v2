"""
Điểm khởi chạy duy nhất (CLI) cho Hệ thống Tín hiệu Định lượng BTC H2B-V2
(6-Station Order-Flow & Derivatives Microstructure Signal System — Binance USDT-M Futures 24/7).

Các chế độ:
  1. Backtest kiểm chứng chiến lược offline (mặc định dùng CSV nội bộ):
       python main.py --mode backtest --config config/config.yaml
  2. Chạy realtime 24/7 (dùng trong Docker trên VPS Linux):
       python main.py --mode live --config config/config.yaml
     Hoặc chạy thử đúng 1 chu kỳ:
       python main.py --mode live --config config/config.yaml --once
  3. Kiểm tra kết nối Telegram Bot:
       python main.py --mode test-telegram --config config/config.yaml
"""

from __future__ import annotations

import argparse
import sys

from src.config import load_config, setup_logging
from src.data.pipeline import timeframe_to_seconds
from src.data.providers.base import MarketDataProvider
from src.data.providers.binance import BinanceProvider
from src.notifier.telegram import TelegramNotifier
from src.runner.backtest_runner import run_backtest_mode
from src.runner.live_runner import LiveRunner
from src.storage.state_store import StateStore
from src.strategy.factory import build_engines


def build_telegram_notifier(cfg: dict) -> TelegramNotifier:
    tg_cfg = cfg.get("telegram", {})
    entry_tf = cfg.get("timeframes", {}).get("entry", "1h")
    return TelegramNotifier(
        enabled=bool(tg_cfg.get("enabled", True)),
        tz_offset_hours=int(tg_cfg.get("display_timezone_offset_hours", 7)),
        timeout_sec=int(tg_cfg.get("request_timeout_sec", 10)),
        asset_name=str(tg_cfg.get("asset_name", "BITCOIN [H2B-V2 QUANT]")),
        asset_icon=str(tg_cfg.get("asset_icon", "🟣")),
        bot_title=str(tg_cfg.get("bot_title", "BTC H2B-V2 BOT")),
        container_name=str(tg_cfg.get("container_name", "btc-h2b-v2-signal-bot")),
        entry_tf_label=entry_tf.upper(),
        entry_tf_sec=timeframe_to_seconds(entry_tf),
        signal_footer=str(
            tg_cfg.get(
                "signal_footer",
                "Nhánh H2B-V2 6-Station Quant (Z>=2.0 + Eff>=0.50 + OI24h<3.5% + Funding<=3bps + EWMA VolTarget). SL cứng 2.5 ATR, thoát kênh 36H.",
            )
        ),
    )


def build_live_provider(cfg: dict) -> MarketDataProvider:
    data_cfg = cfg["data"]
    provider_name = str(data_cfg.get("provider", "binance")).lower()
    if provider_name == "binance":
        bn_cfg = data_cfg.get("binance", {})
        return BinanceProvider(
            base_url=bn_cfg.get("base_url"),
            market_type=bn_cfg.get("market", "futures"),
            enrich_derivatives=bool(bn_cfg.get("enrich_derivatives", True)),
            timeout_sec=int(bn_cfg.get("timeout_sec", 15)),
            max_retries=int(bn_cfg.get("max_retries", 3)),
            retry_backoff_sec=float(bn_cfg.get("retry_backoff_sec", 2.0)),
        )
    raise ValueError(f"Live provider không được hỗ trợ: {provider_name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="BTC H2B-V2 (6-Station Quant Order-Flow) Realtime Signal & Backtest Bot")
    parser.add_argument(
        "--mode",
        choices=["backtest", "live", "test-telegram"],
        required=True,
        help="Chế độ hoạt động: backtest | live | test-telegram",
    )
    parser.add_argument("--config", default="config/config.yaml", help="Đường dẫn file config YAML")
    parser.add_argument("--env", default=".env", help="Đường dẫn file biến môi trường .env")
    parser.add_argument(
        "--provider",
        choices=["binance", "csv"],
        default=None,
        help="Ghi đè nguồn dữ liệu backtest (mặc định dùng CSV nội bộ)",
    )
    parser.add_argument("--start-date", default=None, help="Ngày bắt đầu backtest YYYY-MM-DD (UTC)")
    parser.add_argument("--end-date", default=None, help="Ngày kết thúc backtest YYYY-MM-DD (UTC)")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Chỉ chạy đúng 1 chu kỳ live rồi thoát (dùng để kiểm tra nhanh)",
    )
    args = parser.parse_args()

    cfg = load_config(config_path=args.config, env_path=args.env)
    logger = setup_logging(cfg)

    if args.mode == "test-telegram":
        notifier = build_telegram_notifier(cfg)
        ok = notifier.send_test_message()
        if ok:
            print("Gửi tin nhắn kiểm tra Telegram thành công!")
            sys.exit(0)
        print("Gửi tin nhắn Telegram thất bại. Hãy kiểm tra TELEGRAM_BOT_TOKEN và TELEGRAM_CHAT_ID trong .env.")
        sys.exit(1)

    if args.mode == "backtest":
        run_backtest_mode(
            cfg,
            provider_override=args.provider,
            start_date_override=args.start_date,
            end_date_override=args.end_date,
        )
        return

    provider = build_live_provider(cfg)
    engines = build_engines(cfg)
    store = StateStore(db_path=cfg.get("storage", {}).get("db_path", "data/btc_h2b_v2_signals.db"))
    notifier = build_telegram_notifier(cfg)

    runner = LiveRunner(
        cfg=cfg,
        provider=provider,
        engines=engines,
        store=store,
        notifier=notifier,
    )

    if args.once:
        res = runner.run_once()
        logger.info("Chế độ --once hoàn tất: %s", res)
    else:
        runner.run_forever()


if __name__ == "__main__":
    main()
