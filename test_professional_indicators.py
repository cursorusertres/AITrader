"""
Тестовый скрипт для проверки профессиональных индикаторов
"""
import pandas as pd
import numpy as np
from src.indicators.professional import (
    calculate_volume_profile,
    find_psychological_levels,
    find_strong_support_resistance
)

# Создаем тестовые данные
np.random.seed(42)
dates = pd.date_range('2024-01-01', periods=200, freq='1H')
prices = 95000 + np.cumsum(np.random.randn(200) * 100)

df = pd.DataFrame({
    'time': dates,
    'open': prices + np.random.randn(200) * 50,
    'high': prices + np.abs(np.random.randn(200) * 100),
    'low': prices - np.abs(np.random.randn(200) * 100),
    'close': prices,
    'volume': np.random.uniform(1000000, 5000000, 200)
})

print("=" * 60)
print("ТЕСТ ПРОФЕССИОНАЛЬНЫХ ИНДИКАТОРОВ")
print("=" * 60)

# Тест 1: Volume Profile
print("\n1. Volume Profile:")
vp = calculate_volume_profile(df, num_bins=50, lookback=100)
if vp:
    print(f"   ✅ POC: {vp.poc:.2f}")
    print(f"   ✅ Value Area High: {vp.value_area_high:.2f}")
    print(f"   ✅ Value Area Low: {vp.value_area_low:.2f}")
    print(f"   ✅ Total Volume: {vp.total_volume:.0f}")
else:
    print("   ❌ Volume Profile вернул None")

# Тест 2: Психологические уровни
print("\n2. Психологические уровни:")
current_price = df['close'].iloc[-1]
price_range = (df['low'].min(), df['high'].max())
psych = find_psychological_levels(current_price, price_range)
if psych:
    print(f"   ✅ Найдено уровней: {len(psych.levels)}")
    print(f"   ✅ Ближайший выше: {psych.nearest_above}")
    print(f"   ✅ Ближайший ниже: {psych.nearest_below}")
    print(f"   ✅ Примеры уровней: {psych.levels[:5]}")
else:
    print("   ❌ Психологические уровни вернули None")

# Тест 3: Сильные уровни S/R
print("\n3. Сильные уровни S/R:")
strong_levels = find_strong_support_resistance(
    df,
    volume_profile=vp,
    psychological_levels=psych,
    window=10,
    num_levels=5
)
if strong_levels:
    print(f"   ✅ Найдено сильных уровней: {len(strong_levels)}")
    for level, strength in strong_levels[:5]:
        print(f"      Уровень: {level:.2f}, Сила: {strength:.1f}")
else:
    print("   ❌ Сильные уровни вернули пустой список")

print("\n" + "=" * 60)
print("ТЕСТ ЗАВЕРШЕН")
print("=" * 60)

