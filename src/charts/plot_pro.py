from __future__ import annotations

import os
import locale
from typing import List, Optional

import numpy as np
import pandas as pd
import mplfinance as mpf
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from src.indicators.structures import detect_range, detect_sweeps, detect_bos, detect_fvg


def render_pro_chart(df: pd.DataFrame, title: str, out_path: str, sr_levels: Optional[List[float]] = None) -> str:
    """Рендерит график в стиле TradingView с аннотациями."""
    import matplotlib
    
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
    
    # Берем последние 200 свечей для отображения
    df_plot = df.tail(200).copy().reset_index(drop=True)
    
    # Подготавливаем данные для mplfinance
    df_mpf = df_plot.set_index("time")[['open', 'high', 'low', 'close', 'volume']]
    
    # Настройка цветов и стиля
    mc = mpf.make_marketcolors(
        up='#089981', down='#f23645',
        edge={'up':'#089981','down':'#f23645'},
        wick={'up':'#089981','down':'#f23645'},
        volume={'up':'#089981', 'down':'#f23645'},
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
        rc={'font.family': 'sans-serif', 'font.size': 9}
    )
    
    # Добавляем EMA линии если есть
    addplots = []
    for col, color, w in [("ema20", "#2962ff", 1.2), ("ema50", "#ff6d00", 1.2), ("ema200", "#f23645", 1.2)]:
        if col in df_plot.columns and not df_plot[col].isna().all():
            ema_series = df_plot[col]
            addplots.append(mpf.make_addplot(ema_series, color=color, width=w, panel=0))
    
    # Создаем график
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    
    fig, axes = mpf.plot(
        df_mpf, 
        type='candle', 
        volume=True, 
        style=style, 
        title=title,
        addplot=addplots if addplots else None, 
        panel_ratios=(4,1), 
        figsize=(14, 8), 
        returnfig=True,
        tight_layout=True
    )
    
    ax = axes[0]  # Основной график
    
    # Принудительно устанавливаем английский формат дат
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
    ax.xaxis.set_major_formatter(EnglishDateFormatter('%b %d, %H:%M', tz=None))
    
    # Получаем границы графика
    y_min, y_max = ax.get_ylim()
    
    # S/R уровни
    if sr_levels:
        for level in sr_levels:
            if y_min <= level <= y_max:
                ax.axhline(y=level, color='#9598a1', linestyle=':', linewidth=1.0, alpha=0.5)
                # Подпись уровня справа
                ax.text(1.01, level, f'{level:,.0f}', 
                       transform=ax.get_yaxis_transform(), 
                       fontsize=8, color='#787b86',
                       verticalalignment='center', 
                       horizontalalignment='left')
    
    # Текущая цена
    current_price = df_plot['close'].iloc[-1]
    prev_close = df_plot['close'].iloc[-2]
    price_color = '#089981' if current_price >= prev_close else '#f23645'
    
    # Линия текущей цены
    ax.axhline(y=current_price, color=price_color, linestyle='--', linewidth=1.0, alpha=0.7)
    
    # Лейбл текущей цены справа
    ax.text(1.01, current_price, f' {current_price:,.2f} ', 
           transform=ax.get_yaxis_transform(), 
           fontsize=10, color='white', weight='bold',
           verticalalignment='center',
           bbox=dict(boxstyle='round,pad=0.3', facecolor=price_color, edgecolor='none'))
    
    # Зоны интереса
    if sr_levels:
        # Buy zone - ближайший уровень поддержки
        support_levels = [l for l in sr_levels if l < current_price]
        if support_levels:
            buy_level = max(support_levels)
            zone_height = current_price * 0.003  # 0.3% высота зоны
            
            # Рисуем зону
            rect = Rectangle((ax.get_xlim()[0], buy_level - zone_height), 
                           ax.get_xlim()[1] - ax.get_xlim()[0], 
                           zone_height * 2,
                           facecolor='#4caf50', alpha=0.1)
            ax.add_patch(rect)
            
            # Подпись зоны
            ax.text(0.02, buy_level, ' BUY ZONE ', 
                   transform=ax.get_yaxis_transform(),
                   fontsize=8, color='#2e7d32', weight='bold',
                   bbox=dict(boxstyle='round,pad=0.3', facecolor='#e8f5e9', edgecolor='#4caf50'))
        
        # Sell zone - ближайший уровень сопротивления
        resistance_levels = [l for l in sr_levels if l > current_price]
        if resistance_levels:
            sell_level = min(resistance_levels)
            zone_height = current_price * 0.003
            
            # Рисуем зону
            rect = Rectangle((ax.get_xlim()[0], sell_level - zone_height), 
                           ax.get_xlim()[1] - ax.get_xlim()[0], 
                           zone_height * 2,
                           facecolor='#f44336', alpha=0.1)
            ax.add_patch(rect)
            
            # Подпись зоны
            ax.text(0.02, sell_level, ' SELL ZONE ', 
                   transform=ax.get_yaxis_transform(),
                   fontsize=8, color='#c62828', weight='bold',
                   bbox=dict(boxstyle='round,pad=0.3', facecolor='#ffebee', edgecolor='#f44336'))
    
    # Диапазон консолидации
    try:
        range_box = detect_range(df_plot)
        if range_box:
            # Рисуем границы диапазона
            ax.axhline(y=range_box.low, color='#7e57c2', linestyle='--', linewidth=1.2, alpha=0.6)
            ax.axhline(y=range_box.high, color='#7e57c2', linestyle='--', linewidth=1.2, alpha=0.6)
            
            # Закрашиваем диапазон
            rect = Rectangle((ax.get_xlim()[0], range_box.low), 
                           ax.get_xlim()[1] - ax.get_xlim()[0], 
                           range_box.high - range_box.low,
                           facecolor='#7e57c2', alpha=0.05)
            ax.add_patch(rect)
            
            # Подпись
            mid_price = (range_box.low + range_box.high) / 2
            ax.text(0.5, mid_price, 'RANGE', 
                   transform=ax.get_yaxis_transform(),
                   fontsize=9, color='#7e57c2', weight='bold',
                   horizontalalignment='center', alpha=0.7)
    except:
        pass
    
    # Liquidity Sweeps
    try:
        sweeps = detect_sweeps(df_plot)
        for sweep in sweeps[-3:]:  # Последние 3 свипа
            if 0 <= sweep.idx < len(df_mpf):
                x_pos = sweep.idx
                y_pos = sweep.price
                
                # Маркер свипа
                marker = 'v' if sweep.kind == 'high' else '^'
                color = '#ff5722'
                ax.scatter(x_pos, y_pos, marker=marker, s=100, color=color, zorder=5)
                
                # Подпись
                ax.annotate('LQ', xy=(x_pos, y_pos), 
                          xytext=(0, -10 if sweep.kind == 'high' else 10),
                          textcoords='offset points',
                          fontsize=8, color=color, weight='bold',
                          ha='center')
    except:
        pass
    
    # Break of Structure
    try:
        bos = detect_bos(df_plot)
        if bos and 0 <= bos.idx < len(df_mpf):
            x_pos = bos.idx
            y_pos = bos.price
            
            # Маркер BOS
            ax.scatter(x_pos, y_pos, marker='o', s=120, color='#ff9800', zorder=5)
            
            # Подпись
            label = 'BOS ↑' if bos.kind == 'bull' else 'BOS ↓'
            ax.annotate(label, xy=(x_pos, y_pos),
                      xytext=(10, 0), textcoords='offset points',
                      fontsize=9, color='#ff9800', weight='bold',
                      bbox=dict(boxstyle='round,pad=0.3', facecolor='#fff3e0', edgecolor='#ff9800'))
    except:
        pass
    
    # Fair Value Gaps
    try:
        fvgs = detect_fvg(df_plot)
        for fvg in fvgs[-5:]:  # Последние 5 FVG
            if 0 <= fvg.idx < len(df_mpf):
                # Рисуем FVG зону
                color = '#4fc3f7' if fvg.kind == 'up' else '#ef9a9a'
                rect = Rectangle((fvg.idx - 1, fvg.bottom),
                               2, fvg.top - fvg.bottom,
                               facecolor=color, alpha=0.2, edgecolor=color, linewidth=0.5)
                ax.add_patch(rect)
    except:
        pass
    
    # Простая трендовая линия
    try:
        from scipy.signal import argrelextrema
        
        lows = df_plot['low'].values[-80:]
        highs = df_plot['high'].values[-80:]
        
        # Находим локальные минимумы
        local_mins = argrelextrema(lows, np.less, order=5)[0]
        
        if len(local_mins) >= 2:
            # Берем 2 последних минимума
            idx1, idx2 = local_mins[-2], local_mins[-1]
            y1, y2 = lows[idx1], lows[idx2]
            
            # Вычисляем наклон
            slope = (y2 - y1) / (idx2 - idx1)
            
            # Продлеваем линию
            x_start = len(df_plot) - 80 + idx1
            x_end = len(df_plot) - 1
            y_end = y2 + slope * (x_end - (len(df_plot) - 80 + idx2))
            
            # Рисуем линию
            ax.plot([x_start, x_end], [y1, y_end],
                   color='#00897b', linestyle='--', linewidth=1.5, alpha=0.5)
    except:
        pass
    
    # Сохраняем график
    plt.tight_layout()
    fig.savefig(out_path, dpi=100, bbox_inches='tight', facecolor='#ffffff', edgecolor='none')
    plt.close(fig)
    
    return out_path