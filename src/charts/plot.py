from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Optional, List
import logging
import threading

import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio


def ohlcv_to_dataframe(ohlcv: list[list[float]], tz: Optional[str] = None) -> pd.DataFrame:
    df = pd.DataFrame(ohlcv, columns=["time", "open", "high", "low", "close", "volume"])  # type: ignore
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    if tz:
        df["time"] = df["time"].dt.tz_convert(tz)
    return df


def _render_with_plotly(df: pd.DataFrame, title: str, width: int, height: int, out_path: str) -> str:
    fig = go.Figure()
    fig.add_trace(
        go.Candlestick(
            x=df["time"], open=df["open"], high=df["high"], low=df["low"], close=df["close"], name="OHLC"
        )
    )
    # EMA overlays if columns present
    for col, color in [("ema20", "#3FA7F5"), ("ema50", "#F5A43F"), ("ema200", "#E84D5B")]:
        if col in df.columns:
            fig.add_trace(go.Scatter(x=df["time"], y=df[col], mode="lines", name=col.upper(), line=dict(color=color, width=1.2)))
    # Bollinger band shading
    if "bb_high" in df.columns and "bb_low" in df.columns:
        fig.add_trace(go.Scatter(x=df["time"], y=df["bb_high"], mode="lines", name="BB High", line=dict(color="#888", width=1), opacity=0.4))
        fig.add_trace(go.Scatter(x=df["time"], y=df["bb_low"], mode="lines", name="BB Low", line=dict(color="#888", width=1), opacity=0.4, fill='tonexty', fillcolor='rgba(136,136,136,0.1)'))
    fig.update_layout(
        title=title,
        template="plotly_dark",
        width=width,
        height=height,
        margin=dict(l=40, r=20, t=60, b=40),
        xaxis_title="Time",
        yaxis_title="Price",
    )
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    # Ensure Kaleido has a valid plotly.js source on Windows and limit to 3s
    error: list[Exception] = []

    def _worker():
        try:
            try:
                fig.write_image(out_path, engine="kaleido")
            except Exception:
                pio.kaleido.scope.plotlyjs = "https://cdn.plot.ly/plotly-latest.min.js"
                fig.write_image(out_path, engine="kaleido")
        except Exception as e:  # collect to list visible outside thread
            error.append(e)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=3.0)  # seconds
    if t.is_alive() or error:
        raise RuntimeError("plotly_timeout_or_error")
    return out_path


def _render_with_mplfinance(df: pd.DataFrame, title: str, width: int, height: int, out_path: str, sr_levels: List[float] = None) -> str:
    """Точная копия стиля TradingView: белый фон, зелёные/красные свечи, EMA, объёмы, RSI, S/R линии."""
    import mplfinance as mpf
    import matplotlib.pyplot as plt
    import matplotlib
    import locale
    
    # Устанавливаем английскую локаль для дат (чтобы месяцы были на английском)
    # Пробуем разные варианты локали для Windows/Linux
    locale_set = False
    for loc in ['en_US.UTF-8', 'English_United States.1252', 'en_US', 'C', 'English']:
        try:
            locale.setlocale(locale.LC_TIME, loc)
            locale_set = True
            break
        except (locale.Error, ValueError):
            continue
    
    # Также устанавливаем через matplotlib rcParams для гарантии
    if locale_set:
        try:
            matplotlib.rcParams['axes.formatter.use_locale'] = False
            import matplotlib.dates as mdates
            mdates.set_epoch('1970-01-01T00:00:00')
        except Exception:
            pass
    
    # Zoom: показываем только последние 120 свечей для детализации
    df = df.tail(120).copy()
    df_mpf = df.set_index("time")[['open', 'high', 'low', 'close', 'volume']]
    
    # TradingView цвета: зелёные свечи вверх (#089981), красные вниз (#f23645)
    mc = mpf.make_marketcolors(
        up='#089981', down='#f23645',
        edge={'up':'#089981','down':'#f23645'},
        wick={'up':'#089981','down':'#f23645'},
        volume='in',
        alpha=1.0
    )
    
    style = mpf.make_mpf_style(
        marketcolors=mc,
        facecolor='#ffffff',
        figcolor='#ffffff',
        edgecolor='#e0e3eb',
        gridcolor='#e0e3eb',
        gridstyle='--',
        gridaxis='both',
        y_on_right=True,
        rc={'font.family': 'sans-serif', 'font.size': 9, 'axes.labelsize': 9, 'xtick.labelsize': 8, 'ytick.labelsize': 8}
    )

    addplots: List = []
    # EMA: синяя 20, оранжевая 50, красная 200 (как в TradingView)
    for col, color in [("ema20", "#2962ff"), ("ema50", "#ff6d00"), ("ema200", "#f23645")]:
        if col in df.columns:
            addplots.append(mpf.make_addplot(df[col], color=color, width=1.2, panel=0))
    
    # RSI на отдельной панели с уровнями 30/70
    if "rsi" in df.columns:
        addplots.append(mpf.make_addplot(df["rsi"], panel=2, color="#2962ff", width=1.0, ylabel='RSI', secondary_y=False))
        # Уровни 30/70 на RSI
        addplots.append(mpf.make_addplot(pd.Series(30, index=df.index), panel=2, color='#787b86', width=0.8, linestyle='--', secondary_y=False))
        addplots.append(mpf.make_addplot(pd.Series(70, index=df.index), panel=2, color='#787b86', width=0.8, linestyle='--', secondary_y=False))

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    
    fig, axes = mpf.plot(
        df_mpf,
        type='candle',
        volume=True,
        style=style,
        title=title,
        addplot=addplots if addplots else None,
        panel_ratios=(4,1,1) if "rsi" in df.columns else (5,1),
        figsize=(width/100, height/100),
        returnfig=True,
        warn_too_much_data=9999,
        datetime_format='%b %d, %H:%M',
        xrotation=0
    )
    
    # Убираем лишние рамки для чистоты как в TV и форматируем даты на английском
    import matplotlib.dates as mdates
    # Кастомный форматтер дат с английскими месяцами
    ru_to_en_months = {
        'янв': 'Jan', 'фев': 'Feb', 'мар': 'Mar', 'апр': 'Apr', 'май': 'May', 'июн': 'Jun',
        'июл': 'Jul', 'авг': 'Aug', 'сен': 'Sep', 'окт': 'Oct', 'ноя': 'Nov', 'дек': 'Dec',
        'нояб': 'Nov', 'декаб': 'Dec', 'январ': 'Jan', 'феврал': 'Feb', 'март': 'Mar', 
        'апрел': 'Apr', 'август': 'Aug', 'сентяб': 'Sep', 'октяб': 'Oct'
    }
    class EnglishDateFormatter(mdates.DateFormatter):
        def __init__(self, fmt, tz=None):
            super().__init__(fmt, tz=tz)
        def __call__(self, x, pos=None):
            result = super().__call__(x, pos)
            # Заменяем русские названия месяцев на английские
            for ru_month, en_month in ru_to_en_months.items():
                if ru_month.lower() in result.lower():
                    result = result.replace(ru_month, en_month)
                    result = result.replace(ru_month.capitalize(), en_month)
            return result
    
    for ax in axes:
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['left'].set_visible(False)
        ax.spines['bottom'].set_color('#e0e3eb')
        ax.tick_params(colors='#787b86', which='both')
        # Принудительно устанавливаем английский формат дат
        if hasattr(ax, 'get_xaxis') and ax.get_xaxis().get_scale() == 'date':
            ax.xaxis.set_major_formatter(EnglishDateFormatter('%b %d, %H:%M', tz=None))
    
    # Добавляем последнюю цену справа (current price label) как в TradingView
    main_ax = axes[0]
    last_price = df['close'].iloc[-1]
    y_lim = main_ax.get_ylim()
    
    # Линия последней цены через весь график
    main_ax.axhline(y=last_price, color='#787b86', linestyle='--', linewidth=0.8, alpha=0.7, zorder=1)
    
    # Label справа с точным значением (как обведено на скрине)
    bbox_props = dict(boxstyle='round,pad=0.3', facecolor='#f23645' if df['close'].iloc[-1] < df['close'].iloc[-2] else '#089981', 
                      edgecolor='none', alpha=0.9)
    main_ax.text(
        1.002, last_price, f' {last_price:,.2f} ',
        transform=main_ax.get_yaxis_transform(),
        fontsize=9, color='white', weight='bold',
        verticalalignment='center',
        bbox=bbox_props,
        zorder=10
    )
    
    # Рисуем S/R уровни если переданы
    if sr_levels:
        for level in sr_levels:
            if y_lim[0] <= level <= y_lim[1]:
                main_ax.axhline(y=level, color='#9598a1', linestyle=':', linewidth=1.2, alpha=0.6, zorder=2)
                # Подпись уровня
                main_ax.text(
                    0.01, level, f' {level:,.0f} ',
                    transform=main_ax.get_yaxis_transform(),
                    fontsize=8, color='#787b86',
                    verticalalignment='center',
                    bbox=dict(boxstyle='round,pad=0.2', facecolor='white', edgecolor='#e0e3eb', alpha=0.8),
                    zorder=9
                )
    
    fig.savefig(out_path, dpi=100, bbox_inches='tight', facecolor='#ffffff')
    plt.close(fig)
    return out_path


def render_candles_png(df: pd.DataFrame, title: str, width: int, height: int, out_path: str, sr_levels: List[float] = None) -> str:
    try:
        logging.info("Chart renderer: plotly+kaleido")
        return _render_with_plotly(df, title, width, height, out_path)
    except Exception as e:
        logging.warning(f"Plotly renderer failed or timed out, fallback to mplfinance: {e}")
        # Fallback renderer
        logging.info("Chart renderer: mplfinance")
        return _render_with_mplfinance(df, title, width, height, out_path, sr_levels)


