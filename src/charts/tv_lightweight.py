from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from typing import List, Optional, Tuple

import pandas as pd
from src.indicators.structures import detect_range, detect_sweeps, detect_bos, detect_fvg
from playwright.sync_api import sync_playwright
from playwright.async_api import async_playwright


def _df_to_lw_data(df: pd.DataFrame) -> dict:
    candles = []
    for _, row in df.iterrows():
        t = int(pd.Timestamp(row["time"]).tz_convert("UTC").timestamp()) if pd.api.types.is_datetime64_any_dtype(df["time"]) else int(row["time"]) // 1000
        candles.append({
            "time": t,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        })

    def line_series(name: str) -> Optional[List[dict]]:
        if name not in df.columns:
            return None
        points: List[dict] = []
        for _, row in df.iterrows():
            val = row[name]
            if pd.isna(val):
                continue
            t = int(pd.Timestamp(row["time"]).tz_convert("UTC").timestamp()) if pd.api.types.is_datetime64_any_dtype(df["time"]) else int(row["time"]) // 1000
            points.append({"time": t, "value": float(val)})
        return points if points else None

    # --- Auto trendlines & channel ---
    def _find_swings(window: int = 5) -> Tuple[List[int], List[int]]:
        lows_idx: List[int] = []
        highs_idx: List[int] = []
        size = len(df)
        if size < window * 2 + 3:
            return lows_idx, highs_idx
        low_values = df["low"].values
        high_values = df["high"].values
        for i in range(window, size - window):
            l = low_values[i]
            h = high_values[i]
            if l == min(low_values[i - window : i + window + 1]):
                lows_idx.append(i)
            if h == max(high_values[i - window : i + window + 1]):
                highs_idx.append(i)
        return lows_idx, highs_idx

    def _time_at(i: int) -> int:
        t = df.iloc[i]["time"]
        return int(pd.Timestamp(t).tz_convert("UTC").timestamp()) if pd.api.types.is_datetime64_any_dtype(df["time"]) else int(t) // 1000

    def _build_trend(window: int = 5) -> Optional[dict]:
        lows_idx, highs_idx = _find_swings(window)
        # use latest two swings for main line
        i1 = i2 = -1
        j1 = j2 = -1
        if len(lows_idx) >= 2:
            i1, i2 = lows_idx[-2], lows_idx[-1]
            t1, t2 = _time_at(i1), _time_at(i2)
            p1, p2 = float(df.iloc[i1]["low"]), float(df.iloc[i2]["low"])
        else:
            t1 = t2 = 0
            p1 = p2 = 0.0
        if len(highs_idx) >= 2:
            j1, j2 = highs_idx[-2], highs_idx[-1]
            th1, th2 = _time_at(j1), _time_at(j2)
            ph1, ph2 = float(df.iloc[j1]["high"]), float(df.iloc[j2]["high"])
        else:
            th1 = th2 = 0
            ph1 = ph2 = 0.0

        lines: List[dict] = []
        parallel: Optional[List[dict]] = None

        # determine median bar step for forward projection
        times = [
            int(pd.Timestamp(x).tz_convert("UTC").timestamp()) if pd.api.types.is_datetime64_any_dtype(df["time"]) else int(x) // 1000
            for x in df["time"].tolist()
        ]
        if len(times) >= 3:
            steps = [times[k] - times[k - 1] for k in range(1, len(times))]
            steps_sorted = sorted(s for s in steps if s > 0)
            step = steps_sorted[len(steps_sorted) // 2] if steps_sorted else 3600
        else:
            step = 3600
        t_future = times[-1] + step * 30

        # main line from lows, else from highs
        if i1 >= 0 and i2 >= 0 and t2 > t1:
            slope = (p2 - p1) / (t2 - t1)
            p_future = p2 + slope * (t_future - t2)
            lines.append({
                "color": "#2e7d32",
                "width": 2,
                "style": "solid",
                "points": [{"time": t1, "value": p1}, {"time": t_future, "value": p_future}],
            })
            if len(highs_idx) >= 1:
                j = highs_idx[-1]
                tj = _time_at(j)
                pj_on_base = p1 + slope * (tj - t1)
                offset = float(df.iloc[j]["high"]) - pj_on_base
                p1_par = p1 + offset
                p_future_par = p_future + offset
                parallel = [{"time": t1, "value": p1_par}, {"time": t_future, "value": p_future_par}]
        elif j1 >= 0 and j2 >= 0 and th2 > th1:
            slope = (ph2 - ph1) / (th2 - th1)
            p_future = ph2 + slope * (t_future - th2)
            lines.append({
                "color": "#c62828",
                "width": 2,
                "style": "solid",
                "points": [{"time": th1, "value": ph1}, {"time": t_future, "value": p_future}],
            })

        return {"lines": lines, "parallel": parallel} if lines else None

    trend = _build_trend(window=5)

    # --- SMC overlays ---
    overlays: dict = {}
    try:
        r = detect_range(df)
        if r:
            overlays["range"] = {"low": r.low, "high": r.high, "start_idx": r.start_idx, "end_idx": r.end_idx}
    except Exception:
        pass
    try:
        sw = detect_sweeps(df)
        overlays["sweeps"] = [{"kind": s.kind, "price": s.price, "idx": s.idx} for s in sw][-6:]
    except Exception:
        overlays["sweeps"] = []
    try:
        b = detect_bos(df)
        if b:
            overlays["bos"] = {"kind": b.kind, "price": b.price, "idx": b.idx}
    except Exception:
        pass
    try:
        f = detect_fvg(df)
        overlays["fvgs"] = [{"kind": x.kind, "top": x.top, "bottom": x.bottom, "idx": x.idx} for x in f][-8:]
    except Exception:
        overlays["fvgs"] = []

    return {
        "candles": candles,
        "ema20": line_series("ema20"),
        "ema50": line_series("ema50"),
        "ema200": line_series("ema200"),
        "trend": trend,
        "overlays": overlays,
    }


def _build_html(data_json: str, title: str, width: int, height: int, sr_levels: Optional[List[float]]) -> str:
    sr_levels_js = json.dumps(sr_levels or [])
    return f"""
<!DOCTYPE html>
<html>
<head>
  <meta charset=\"UTF-8\" />
  <style>
    html, body {{ margin: 0; padding: 0; background: #0e1114; }}
    #wrap {{ width: {width}px; height: {height}px; position: relative; }}
    #chart {{ width: 100%; height: 100%; }}
    #title {{ position: absolute; top: 10px; left: 12px; color: #d1d4dc; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Ubuntu, 'Helvetica Neue', Arial; font-size: 14px; font-weight: 700; opacity: 0.95; letter-spacing: .2px; z-index: 10; }}
    #ohlc {{ position: absolute; top: 35px; left: 12px; color: #d1d4dc; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Ubuntu, 'Helvetica Neue', Arial; font-size: 12px; opacity: 0.9; z-index: 10; line-height: 18px; }}
    .ohlc-row {{ display: flex; gap: 12px; }}
    .ohlc-label {{ color: #787b86; }}
    .ohlc-value {{ font-weight: 500; }}
    .positive {{ color: #089981; }}
    .negative {{ color: #f23645; }}
  </style>
  <script src=\"https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js\"></script>
  <script id=\"data\" type=\"application/json\">{data_json}</script>
  <script id=\"sr\" type=\"application/json\">{sr_levels_js}</script>
  <title>{title}</title>
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  </head>
<body>
  <div id=\"wrap\">
    <div id=\"chart\"></div>
    <div id=\"title\">{title}</div>
    <div id=\"ohlc\"></div>
  </div>
  <script>
    const data = JSON.parse(document.getElementById('data').textContent);
    const sr = JSON.parse(document.getElementById('sr').textContent);
    
    // Проверка данных
    if (!data || !data.candles || data.candles.length === 0) {{
      console.error('No candle data available!');
      window.CHART_READY = true;
      throw new Error('No data');
    }}
    
    // Устанавливаем английскую локаль для дат
    const originalLocale = Intl.DateTimeFormat().resolvedOptions().locale;
    const dateFormatter = new Intl.DateTimeFormat('en-US', {{
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false
    }});
    
    const chart = LightweightCharts.createChart(document.getElementById('chart'), {{
      layout: {{ background: {{ color: '#0e1114' }}, textColor: '#d1d4dc' }},
      grid: {{ vertLines: {{ color: '#1f2429' }}, horzLines: {{ color: '#1f2429' }} }},
      timeScale: {{ 
        timeVisible: true, 
        secondsVisible: false,
        locale: 'en-US',
        tickMarkFormatter: (time, tickMarkType, locale) => {{
          const date = new Date(time * 1000);
          return dateFormatter.format(date);
        }}
      }},
      rightPriceScale: {{ borderVisible: false }},
      watermark: {{ visible: false }},
    }});

    const candleSeries = chart.addCandlestickSeries({{
      upColor: '#089981', downColor: '#f23645',
      borderVisible: false,
      wickUpColor: '#089981', wickDownColor: '#f23645',
      priceLineVisible: true,
    }});
    candleSeries.setData(data.candles);
    
    // Принудительное масштабирование - убираем setVisibleRange, он мешает
    // Используем только fitContent() который вызывается позже

    function addLine(series, color, opts={{}}) {{
      if (!series) return;
      const s = chart.addLineSeries({{ color, lineWidth: opts.lineWidth ?? 1.4, lineStyle: opts.lineStyle ?? 0 }});
      s.setData(series);
    }}
    addLine(data.ema20, '#2962ff');
    addLine(data.ema50, '#ff6d00');
    addLine(data.ema200, '#f23645');

    // Auto trendlines + parallel channel
    if (data.trend && Array.isArray(data.trend.lines)) {{
      for (const ln of data.trend.lines) {{
        const pts = ln.points;
        if (Array.isArray(pts) && pts.length >= 2) {{
          addLine(pts, ln.color || '#7e57c2', {{ lineWidth: ln.width || 2, lineStyle: 0 }});
        }}
      }}
      if (data.trend.parallel) {{
        addLine(data.trend.parallel, '#7e57c2', {{ lineWidth: 1.5, lineStyle: 2 }});
      }}
    }}

    // Support/Resistance as price lines
    if (Array.isArray(sr)) {{
      sr.forEach(level => {{
        if (typeof level === 'number') {{
          candleSeries.createPriceLine({{
            price: level,
            color: '#9598a1',
            lineStyle: 2,
            lineWidth: 1,
            axisLabelVisible: true,
            title: 'SR',
          }});
        }}
      }});
    }}

    // S/D zones (simple bands around SR levels) and Scenario path
    try {{
      const times = (data.candles || []).map(c => c.time);
      const step = times.length > 1 ? (times[times.length - 1] - times[times.length - 2]) : 3600;
      const endT = (times.length ? times[times.length - 1] : Math.floor(Date.now()/1000)) + step * 20;
      const lastClose = (data.candles && data.candles.length) ? data.candles[data.candles.length - 1].close : null;

      // Bands for SR levels
      if (Array.isArray(sr) && lastClose) {{
        const bandPct = 0.003; // 0.3%
        sr.forEach(level => {{
          if (typeof level !== 'number') return;
          const half = Math.max(1e-9, lastClose) * bandPct;
          const isDemand = level < lastClose;
          const top = isDemand ? (level + half) : (level + half);
          const bot = isDemand ? (level - half) : (level - half);
          const color = isDemand ? 'rgba(76,175,80,0.18)' : 'rgba(244,67,54,0.18)';
          const topS = chart.addLineSeries({{ color: color, lineWidth: 1 }});
          topS.setData([{{ time: times[0] || endT - step*20, value: top }}, {{ time: endT, value: top }}]);
          const botS = chart.addLineSeries({{ color: color, lineWidth: 1 }});
          botS.setData([{{ time: times[0] || endT - step*20, value: bot }}, {{ time: endT, value: bot }}]);
        }});
      }}

      // Scenario path (dashed)
      if (lastClose) {{
        let dir = 0;
        if (data.overlays && data.overlays.bos) {{
          dir = data.overlays.bos.kind === 'bull' ? 1 : (data.overlays.bos.kind === 'bear' ? -1 : 0);
        }}
        if (!dir && Array.isArray(data.ema20) && data.ema20.length >= 2) {{
          const a = data.ema20[data.ema20.length - 2].value;
          const b = data.ema20[data.ema20.length - 1].value;
          dir = (b - a) >= 0 ? 1 : -1;
        }}
        const scen = [];
        let v = lastClose;
        for (let i = 1; i <= 18; i++) {{
          v += dir * lastClose * 0.0018 * (i / 6);
          scen.push({{ time: (times.length ? times[times.length - 1] : Math.floor(Date.now()/1000)) + step * i, value: v }});
        }}
        addLine(scen, '#9fa8da', {{ lineWidth: 1.6, lineStyle: 2 }});
      }}
    }} catch(e) {{}}

    // Overlays: RANGE (band), FVG (rectangles), BOS (label), SWEEPS (markers)
    if (data.overlays) {{
      try {{
      const times = data.candles.map(c => c.time);
      const tAt = (idx) => times[Math.min(Math.max(idx, 0), times.length - 1)];
      const px = (price) => price;

      // RANGE band
      if (data.overlays.range) {{
        const r = data.overlays.range;
        const startT = tAt(r.start_idx);
        const endT = tAt(Math.max(r.end_idx, times.length - 1)) + (times[times.length - 1] - times[Math.max(times.length - 2, 0)]) * 15;
        const bandTop = chart.addLineSeries({{ color: '#7e57c2', lineWidth: 1, lineStyle: 2 }});
        bandTop.setData([{{ time: startT, value: px(r.high) }}, {{ time: endT, value: px(r.high) }}]);
        const bandLow = chart.addLineSeries({{ color: '#7e57c2', lineWidth: 1, lineStyle: 2 }});
        bandLow.setData([{{ time: startT, value: px(r.low) }}, {{ time: endT, value: px(r.low) }}]);
      }}

      // FVG rectangles (approximate using two lines and semi-transparent area)
      if (Array.isArray(data.overlays.fvgs)) {{
        data.overlays.fvgs.forEach(fvg => {{
          const left = tAt(Math.max(fvg.idx - 1, 0));
          const right = tAt(Math.min(fvg.idx + 1, times.length - 1)) + (times[times.length - 1] - times[Math.max(times.length - 2, 0)]) * 3;
          const color = fvg.kind === 'up' ? 'rgba(79,195,247,0.18)' : 'rgba(239,154,154,0.20)';
          const top = chart.addLineSeries({{ color: color, lineWidth: 1 }});
          top.setData([{{ time: left, value: px(fvg.top) }}, {{ time: right, value: px(fvg.top) }}]);
          const bottom = chart.addLineSeries({{ color: color, lineWidth: 1 }});
          bottom.setData([{{ time: left, value: px(fvg.bottom) }}, {{ time: right, value: px(fvg.bottom) }}]);
        }});
      }}

      // BOS label
      if (data.overlays.bos) {{
        const b = data.overlays.bos;
        const bosSeries = chart.addLineSeries({{ color: '#ff9800', lineWidth: 0 }});
        bosSeries.setData([{{ time: tAt(b.idx), value: px(b.price) }}]);
      }}

      // SWEEPS markers
      if (Array.isArray(data.overlays.sweeps)) {{
        const s = chart.addLineSeries({{ color: '#ff5722', lineWidth: 0 }});
        s.setData(data.overlays.sweeps.map(sw => ({{ time: tAt(sw.idx), value: px(sw.price) }})));
      }}
      }} catch(e) {{}}
    }}

    // Update OHLC display with last candle data
    function updateOHLC() {{
      if (!data.candles || data.candles.length === 0) return;
      const last = data.candles[data.candles.length - 1];
      const prev = data.candles.length > 1 ? data.candles[data.candles.length - 2] : last;
      const change = last.close - prev.close;
      const changePct = prev.close > 0 ? (change / prev.close * 100) : 0;
      const changeClass = change >= 0 ? 'positive' : 'negative';
      const changeSign = change >= 0 ? '+' : '';
      
      const ohlcHTML = `
        <div class="ohlc-row">
          <span><span class="ohlc-label">O</span> <span class="ohlc-value">${{last.open.toFixed(2)}}</span></span>
          <span><span class="ohlc-label">H</span> <span class="ohlc-value">${{last.high.toFixed(2)}}</span></span>
          <span><span class="ohlc-label">L</span> <span class="ohlc-value">${{last.low.toFixed(2)}}</span></span>
          <span><span class="ohlc-label">C</span> <span class="ohlc-value ${{changeClass}}">${{last.close.toFixed(2)}}</span></span>
          <span class="${{changeClass}}">${{changeSign}}${{change.toFixed(2)}} (${{changeSign}}${{changePct.toFixed(2)}}%)</span>
        </div>
      `;
      document.getElementById('ohlc').innerHTML = ohlcHTML;
    }}
    
    // Многоэтапное ожидание для гарантированной отрисовки
    window.CHART_READY = false;
    
    // Принудительный resize для гарантии отрисовки canvas
    window.dispatchEvent(new Event('resize'));
    
    // Шаг 1: Первое масштабирование (сразу)
    setTimeout(() => {{
      try {{
        console.log('Step 1: fitContent');
        chart.timeScale().fitContent();
        chart.timeScale().applyOptions({{ rightOffset: 10 }});
        updateOHLC();
        window.dispatchEvent(new Event('resize'));
      }} catch(e) {{ console.error('Step 1 failed:', e); }}
      
      // Шаг 2: Повторное масштабирование через 1.5 секунды
      setTimeout(() => {{
        try {{
          console.log('Step 2: fitContent + resize');
          chart.timeScale().fitContent();
          chart.resize({width}, {height});
          updateOHLC();
        }} catch(e) {{ console.error('Step 2 failed:', e); }}
        
        // Шаг 3: Финальное масштабирование через 1.5 секунды
        setTimeout(() => {{
          try {{
            console.log('Step 3: final fitContent');
            chart.timeScale().fitContent();
            updateOHLC();
          }} catch(e) {{ console.error('Step 3 failed:', e); }}
          
          // Шаг 4: Подтверждение готовности через 1.5 секунды
          setTimeout(() => {{
            try {{
              chart.timeScale().fitContent();
              const canvasCount = document.querySelectorAll('canvas').length;
              console.log('Chart rendering completed! Candles:', data.candles.length, 'Canvas elements:', canvasCount);
              window.CHART_READY = true;
            }} catch(e) {{ 
              console.error('Step 4 failed:', e);
              window.CHART_READY = true;
            }}
          }}, 1500);
        }}, 1500);
      }}, 1500);
    }}, 800);
  </script>
</body>
</html>
"""


def render_tv_png(
    df: pd.DataFrame,
    title: str,
    width: int,
    height: int,
    out_path: str,
    sr_levels: Optional[List[float]] = None,
) -> str:
    data = _df_to_lw_data(df)
    # Serialize without NaN
    data_clean = {
        k: v for k, v in data.items()
    }
    data_json = json.dumps(data_clean, ensure_ascii=False)

    tmp_dir = Path("out") / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    html_path = tmp_dir / (Path(out_path).stem + ".html")
    html_path.write_text(_build_html(data_json, title, width, height, sr_levels), encoding="utf-8")

    file_url = Path(html_path).resolve().as_uri()

    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # Настройка прокси для Playwright при наличии переменных окружения
    proxy_url = os.getenv("PLAYWRIGHT_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
    launch_kwargs = {}
    if proxy_url:
        try:
            u = urlsplit(proxy_url)
            server = f"{u.scheme}://{u.hostname}:{u.port}" if u.hostname and u.port else proxy_url
            proxy_cfg = {"server": server}
            if u.username:
                proxy_cfg["username"] = u.username
            if u.password:
                proxy_cfg["password"] = u.password
            launch_kwargs["proxy"] = proxy_cfg
        except Exception:
            launch_kwargs["proxy"] = {"server": proxy_url}

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            viewport={"width": width, "height": height}, 
            device_scale_factor=1,
            locale="en-US"
        )
        page = context.new_page()
        page.goto(file_url, wait_until="networkidle")
        # Увеличиваем timeout до 30 секунд и даём фолбэк на случай неудачи
        try:
            page.wait_for_function("() => window.CHART_READY === true", timeout=30000)
        except Exception:
            # Если по какой-то причине библиотека не подгрузилась (CDN/прокси), попробуем всё равно сделать скриншот контейнера
            page.wait_for_timeout(2000)
        # Критическая доп. задержка для гарантии отрисовки
        page.wait_for_timeout(1500)
        chart_el = page.locator("#wrap")
        chart_el.screenshot(path=out_path)
        context.close()
        browser.close()

    return out_path


async def render_tv_png_async(
    df: pd.DataFrame,
    title: str,
    width: int,
    height: int,
    out_path: str,
    sr_levels: Optional[List[float]] = None,
) -> str:
    import logging
    import time
    
    start_time = time.time()
    logging.debug(f"render_tv_png_async: начало рендеринга {title}, данных: {len(df)} строк")
    
    # Определяем таймфрейм
    is_4h = "4H" in title or "4h" in title
    is_1h = "1H" in title or "1h" in title
    is_15m = "15m" in title or "15M" in title
    
    data = _df_to_lw_data(df)
    if not data.get("candles"):
        logging.error(f"render_tv_png_async: нет данных свечей для {title}!")
        raise ValueError("No candle data")
    
    candles_count = len(data['candles'])
    logging.debug(f"render_tv_png_async: преобразовано {candles_count} свечей")
    
    # УНИВЕРСАЛЬНАЯ оптимизация: убираем ТЯЖЕЛЫЕ overlay для ВСЕХ таймфреймов
    # Оставляем только trend и BOS (они легкие), убираем FVG и sweeps (они тяжелые)
    if data.get('overlays'):
        original_overlays = len(str(data['overlays']))
        # Убираем FVG (прямоугольники) и sweeps (маркеры) - они перегружают
        if 'fvgs' in data['overlays']:
            del data['overlays']['fvgs']
        if 'sweeps' in data['overlays']:
            del data['overlays']['sweeps']
        if 'range' in data['overlays']:
            del data['overlays']['range']
        
        new_overlays = len(str(data['overlays']))
        logging.warning(f"⚠️ Облегчено overlay: было {original_overlays} байт, стало {new_overlays} байт")
    
    # Для 4H дополнительно убираем ВСЁ (самый проблемный)
    if is_4h:
        data['trend'] = None
        data['overlays'] = {}
        logging.warning(f"⚠️ 4H: полная очистка overlay")
    
    data_json = json.dumps(data, ensure_ascii=False)

    tmp_dir = Path("out") / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    html_path = tmp_dir / (Path(out_path).stem + ".html")
    html_path.write_text(_build_html(data_json, title, width, height, sr_levels), encoding="utf-8")
    logging.debug(f"render_tv_png_async: HTML сохранён в {html_path}")

    file_url = Path(html_path).resolve().as_uri()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    logging.debug(f"render_tv_png_async: запуск Playwright для {title}")
    
    # Увеличенные задержки для ВСЕХ таймфреймов (универсальное решение)
    if is_4h:
        timeout_ms = 30000
        extra_delay = 5000
        logging.warning(f"⚠️ 4H: максимальные задержки - ожидание ~12 сек")
    elif is_15m or candles_count > 120:
        timeout_ms = 25000
        extra_delay = 4500
        logging.warning(f"⚠️ {title}: увеличенные задержки (много данных) - ожидание ~10 сек")
    elif is_1h:
        timeout_ms = 22000
        extra_delay = 4000
        logging.warning(f"⚠️ 1H: стандартные задержки - ожидание ~9 сек")
    else:
        timeout_ms = 20000
        extra_delay = 3500
    
    # Настройка прокси для Playwright (async) при наличии переменных окружения
    proxy_url = os.getenv("PLAYWRIGHT_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
    launch_kwargs = {}
    if proxy_url:
        try:
            u = urlsplit(proxy_url)
            server = f"{u.scheme}://{u.hostname}:{u.port}" if u.hostname and u.port else proxy_url
            proxy_cfg = {"server": server}
            if u.username:
                proxy_cfg["username"] = u.username
            if u.password:
                proxy_cfg["password"] = u.password
            launch_kwargs["proxy"] = proxy_cfg
        except Exception:
            launch_kwargs["proxy"] = {"server": proxy_url}

    async with async_playwright() as p:
        browser = await p.chromium.launch(**launch_kwargs)
        context = await browser.new_context(
            viewport={"width": width, "height": height}, 
            device_scale_factor=1,
            locale="en-US"
        )
        page = await context.new_page()
        logging.debug(f"render_tv_png_async: загрузка страницы {file_url}")
        
        # Включаем консольные сообщения для отладки
        page.on("console", lambda msg: logging.debug(f"Browser console: {msg.text}"))
        
        await page.goto(file_url, wait_until="networkidle")
        logging.debug(f"render_tv_png_async: страница загружена, ожидание готовности графика...")
        
        try:
            await page.wait_for_function("() => window.CHART_READY === true", timeout=timeout_ms)
            logging.debug(f"render_tv_png_async: график готов, дополнительная задержка {extra_delay/1000} сек...")
        except Exception as e:
            logging.warning(f"⚠️ CHART_READY timeout ({timeout_ms} ms): {e}. Пытаюсь сделать скриншот контейнера как есть.")
            extra_delay = max(extra_delay, 2000)
        
        # КРИТИЧЕСКАЯ доп. задержка
        await page.wait_for_timeout(extra_delay)
        
        # Принудительный ресайз перед скриншотом
        await page.evaluate("() => window.dispatchEvent(new Event('resize'))")
        await page.wait_for_timeout(500)
        
        logging.debug(f"render_tv_png_async: создание скриншота в {out_path}")
        
        # Пробуем разные способы скриншота
        try:
            chart_el = page.locator("#wrap")
            await chart_el.screenshot(path=out_path)
        except Exception as e:
            logging.warning(f"Скриншот #wrap failed: {e}, пробуем body")
            await page.screenshot(path=out_path, full_page=False)
        await context.close()
        await browser.close()
    
    elapsed = time.time() - start_time
    logging.info(f"⏱️ render_tv_png_async: готово за {elapsed:.2f} сек! Файл: {out_path}")
    return out_path


