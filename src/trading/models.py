from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class SignalSettings:
    symbol: str
    direction: str  # "long" | "short"
    leverage: int
    deposit_usdt: float
    position_pct: float
    entry_price: float
    stop_loss: float
    take_profits: List[float]
    confidence: float
    risk_reward: float
    timeframe: str
    reasoning: List[str] = field(default_factory=list)


@dataclass
class TradingSignal:
    symbol: str
    direction: str
    order_type: str
    mode: str
    leverage: int
    deposit_usdt: float
    position_pct: float
    entry_price: float
    take_profit: float      # TP1 - ближний (частичный фикс)
    take_profit_2: float    # TP2 - дальний (максимальный потенциал)
    stop_loss: float
    confidence: float
    reasoning: List[str]
    timeframe: str
    raw: Optional[dict] = None

    def _format_price(self, price: float) -> str:
        """
        Форматирует цену с правильным количеством знаков после запятой.
        - Цены > 1000: 2 знака (97342.12)
        - Цены 1-1000: 3 знака (123.456)
        - Цены 0.01-1: 4 знака (0.5678)
        - Цены < 0.01: 6 знаков (0.000012)
        """
        if price >= 1000:
            return f"{price:.2f}"
        elif price >= 1:
            return f"{price:.3f}"
        elif price >= 0.01:
            return f"{price:.4f}"
        else:
            return f"{price:.6f}"

    def format_plain(self) -> str:
        # Расчет расстояний до TP/SL в процентах от цены
        tp1_distance_pct = ((self.take_profit - self.entry_price) / self.entry_price) * 100
        tp2_distance_pct = ((self.take_profit_2 - self.entry_price) / self.entry_price) * 100
        sl_distance_pct = ((self.entry_price - self.stop_loss) / self.entry_price) * 100

        # R:R (по TP1)
        risk = abs(self.entry_price - self.stop_loss)
        reward1 = abs(self.take_profit - self.entry_price)
        rr1 = reward1 / risk if risk > 0 else 0

        # Профит/убыток:
        # - pos%: % по марже/позиции (price% * leverage)
        # - dep%: % от депозита с учётом размера позиции (pos% * position_pct)
        loss_pos_pct = abs(sl_distance_pct) * self.leverage
        profit_pos_tp1_pct = abs(tp1_distance_pct) * self.leverage
        profit_pos_tp2_pct = abs(tp2_distance_pct) * self.leverage
        dep_mult = max(0.0, float(self.position_pct)) / 100.0
        loss_dep_pct = loss_pos_pct * dep_mult
        profit_dep_tp1_pct = profit_pos_tp1_pct * dep_mult
        profit_dep_tp2_pct = profit_pos_tp2_pct * dep_mult

        # Форматируем символ с / (BTCUSDT -> BTC/USDT)
        symbol_formatted = self.symbol.replace("USDT", "/USDT")
        
        # Форматируем цены с правильным количеством знаков
        entry_fmt = self._format_price(self.entry_price)
        tp1_fmt = self._format_price(self.take_profit)
        sl_fmt = self._format_price(self.stop_loss)
        
        # ═══════════════════════════════════════════════════════════
        # БЛОК 1: ТОРГОВЫЙ СИГНАЛ (строгий формат)
        # ═══════════════════════════════════════════════════════════
        tp2_enabled_effective = abs(self.take_profit_2 - self.take_profit) > 1e-12
        signal_lines = [
            f"<b>{symbol_formatted}</b>",
            f"<b>{self.direction}</b>",
            f"{self.mode}, x{self.leverage}",
            f"{self.position_pct:.0f}% of deposit",
            f"{self.order_type} order",
            f"",
            f"🎯 TP1: <code>{tp1_fmt}</code> (+{abs(tp1_distance_pct):.2f}% | +{profit_pos_tp1_pct:.0f}% pos | +{profit_dep_tp1_pct:.1f}% dep)",
        ]
        if tp2_enabled_effective:
            tp2_fmt = self._format_price(self.take_profit_2)
            signal_lines.append(
                f"🎯 TP2: <code>{tp2_fmt}</code> (+{abs(tp2_distance_pct):.2f}% | +{profit_pos_tp2_pct:.0f}% pos | +{profit_dep_tp2_pct:.1f}% dep)"
            )
        signal_lines.append(
            f"🛑 SL: <code>{sl_fmt}</code> (-{abs(sl_distance_pct):.2f}% | -{loss_pos_pct:.0f}% pos | -{loss_dep_pct:.1f}% dep)"
        )
        
        # ═══════════════════════════════════════════════════════════
        # БЛОК 2: АНАЛИТИКА
        # ═══════════════════════════════════════════════════════════
        analytics_lines = [
            f"📊 <b>Аналитика:</b>",
            f"• Entry: {entry_fmt}",
            f"• R:R = {rr1:.2f}",
        ]
        
        if self.reasoning:
            analytics_lines.append("")
            analytics_lines.append("📝 <b>Причины входа:</b>")
            for reason in self.reasoning[:6]:  # Компактно
                analytics_lines.append(f"• {reason}")
        
        # Соединяем блоки с двойным переносом
        return "\n".join(signal_lines) + "\n\n" + "\n".join(analytics_lines)


