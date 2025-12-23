from __future__ import annotations

import random
from typing import List, Dict, Optional
import pandas as pd


class NarrativeModule:
    """Базовый класс для модулей текста."""
    
    def generate(self, context: dict) -> str:
        raise NotImplementedError


class PriceActionModule(NarrativeModule):
    """Модуль описания ценового движения."""
    
    def generate(self, context: dict) -> str:
        current = context["current"]
        change_pct = context["change_pct"]
        high_6h = context["high_6h"]
        low_6h = context["low_6h"]
        range_pct = context.get("range_pct", 0)
        
        templates = []
        
        if abs(change_pct) > 2:
            templates = [
                f"<b>Резкое движение</b>: {'пробили' if change_pct > 0 else 'снесли'} {abs(change_pct):.1f}% за последние часы. Цена достигла {current:.0f}$, что {'выше' if change_pct > 0 else 'ниже'} открытия дня на {abs(change_pct):.1f}%. Внутридневной размах составил {range_pct:.1f}% ({low_6h:.0f}$-{high_6h:.0f}$), что говорит о {'повышенной волатильности' if range_pct > 2 else 'умеренной активности'}.",
                f"{'Быки разогнались' if change_pct > 0 else 'Медведи атакуют'}: {change_pct:+.1f}% от начала дня. Сейчас торгуемся на отметке {current:.0f}$. За последние 6 часов цена прошла от {low_6h:.0f}$ до {high_6h:.0f}$, показав {'импульсное движение' if abs(change_pct) > 3 else 'уверенный тренд'}. {'Покупатели контролируют ситуацию' if change_pct > 0 else 'Продавцы доминируют на рынке'}.",
                f"<b>{current:.0f}$</b> - {'взлетели' if change_pct > 0 else 'обвалились'} на {abs(change_pct):.1f}%. Диапазон последних часов: {low_6h:.0f}$-{high_6h:.0f}$ (размах {range_pct:.1f}%). {'Momentum сильный, движение может продолжиться' if abs(change_pct) > 3 else 'Скорость движения умеренная, возможна передышка'}."
            ]
        elif abs(change_pct) > 0.5:
            templates = [
                f"Умеренное {'укрепление' if change_pct > 0 else 'снижение'}: {change_pct:+.1f}% к отметке {current:.0f}$. Торговый диапазон дня составил {low_6h:.0f}$-{high_6h:.0f}$. Объёмы {'повышенные, что подтверждает движение' if context.get('volume_spike') else 'средние, рынок не спешит'}. Текущая динамика указывает на {'продолжение роста' if change_pct > 0 else 'дальнейшее снижение'} при пробое {'верхней границы диапазона' if change_pct > 0 else 'нижней границы'}.",
                f"Цена {'подросла' if change_pct > 0 else 'просела'} до {current:.0f}$ ({change_pct:+.1f}% за день). Сессионный коридор: {low_6h:.0f}$-{high_6h:.0f}$. Волатильность {context.get('volatility', 'умеренная')}, что {'типично для текущей фазы рынка' if context.get('volatility') == 'умеренная' else 'может предвещать усиление движения'}.",
                f"<b>{current:.0f}$</b> после {'подъёма' if change_pct > 0 else 'коррекции'} на {abs(change_pct):.1f}%. Внутридневная амплитуда {range_pct:.1f}% говорит о {'накоплении позиций' if range_pct < 1.5 else 'активной торговле'}. {'Быки пытаются закрепиться выше' if change_pct > 0 else 'Медведи давят цену ниже'}."
            ]
        else:
            templates = [
                f"Флэт в районе {current:.0f}$. Диапазон сжался до {low_6h:.0f}$-{high_6h:.0f}$ (всего {range_pct:.1f}%). Такое сжатие волатильности часто предшествует резкому движению. Участники рынка выжидают, накапливая позиции перед следующим импульсом.",
                f"Консолидация продолжается. Цена {current:.0f}$, изменение минимальное ({change_pct:+.1f}%). Узкий коридор {low_6h:.0f}$-{high_6h:.0f}$ формирует базу для будущего движения. При таком накоплении стоит ожидать пробоя с хорошим импульсом.",
                f"Боковик {low_6h:.0f}$-{high_6h:.0f}$. Текущая цена {current:.0f}$, рынок в равновесии. Объёмы {'снижаются' if not context.get('volume_spike') else 'остаются повышенными'}, что характерно для фазы неопределённости. Ждём катализатор для выхода из диапазона."
            ]
        
        return random.choice(templates)


class LevelsModule(NarrativeModule):
    """Модуль описания уровней."""
    
    def generate(self, context: dict) -> str:
        nearest_r = context.get("nearest_resistance")
        nearest_s = context.get("nearest_support")
        tested = context.get("recently_tested")
        
        templates = []
        
        if tested:
            templates.append(f"Уровень {tested:.0f}$ {'пробит' if context.get('broken') else 'отработал'}. Следующая цель: {nearest_r:.0f}$ или откат к {nearest_s:.0f}$.")
            templates.append(f"После {'пробоя' if context.get('broken') else 'отскока от'} {tested:.0f}$ смотрим на {nearest_r:.0f}$ сверху, {nearest_s:.0f}$ снизу.")
        
        if nearest_r and nearest_s:
            gap = ((nearest_r - nearest_s) / nearest_s) * 100
            if gap > 5:
                templates.append(f"Широкий коридор {nearest_s:.0f}$-{nearest_r:.0f}$ (размах {gap:.1f}%). Есть пространство для манёвра.")
            else:
                templates.append(f"Зажаты между {nearest_s:.0f}$ и {nearest_r:.0f}$. Скоро выберем направление.")
            
            templates.append(f"Ключевые уровни: поддержка {nearest_s:.0f}$, сопротивление {nearest_r:.0f}$.")
        
        return random.choice(templates) if templates else ""


class IndicatorModule(NarrativeModule):
    """Модуль технических индикаторов."""
    
    def generate(self, context: dict) -> str:
        rsi = context.get("rsi")
        ema_position = context.get("ema_position")  # above/below/mixed
        
        templates = []
        
        if rsi:
            if rsi > 70:
                templates.append(f"RSI перегрет ({rsi:.0f}), возможна коррекция.")
                templates.append(f"Осторожно: RSI={rsi:.0f}, зона перекупленности.")
            elif rsi < 30:
                templates.append(f"RSI в зоне перепроданности ({rsi:.0f}), потенциал для отскока.")
                templates.append(f"RSI={rsi:.0f} - экстремально низкие значения, ищем разворот.")
            else:
                templates.append(f"RSI нейтрален ({rsi:.0f}), тренд может продолжиться.")
        
        if ema_position == "above":
            templates.append("Цена выше всех EMA - бычий расклад.")
            templates.append("Торгуемся над скользящими, структура позитивная.")
        elif ema_position == "below":
            templates.append("Под давлением EMA, медвежий контекст.")
            templates.append("Цена под всеми скользящими - слабость.")
        
        return random.choice(templates) if templates else ""


class MarketContextModule(NarrativeModule):
    """Модуль рыночного контекста."""
    
    def generate(self, context: dict) -> str:
        news_data = context.get("news_data")  # Теперь это dict с title, link, summary
        correlation = context.get("market_correlation")  # с другими активами
        
        templates = []
        
        if news_data and isinstance(news_data, dict):
            title = news_data.get("title", "")
            link = news_data.get("link", "")
            summary = news_data.get("summary", "")
            
            if summary and link:
                # Встраиваем ссылку прямо в ключевые слова выжимки
                if "Polymarket" in summary:
                    summary_linked = summary.replace("Polymarket", f"<a href='{link}'>Polymarket</a>")
                elif "прогнозирует" in summary:
                    summary_linked = summary.replace("прогнозирует", f"<a href='{link}'>прогнозирует</a>")
                elif "финансирования" in summary:
                    summary_linked = summary.replace("финансирования", f"<a href='{link}'>финансирования</a>")
                elif "аналитиков" in summary:
                    summary_linked = summary.replace("аналитиков", f"<a href='{link}'>аналитиков</a>")
                elif "ETF" in summary:
                    summary_linked = summary.replace("ETF", f"<a href='{link}'>ETF</a>")
                elif "Bitcoin" in summary:
                    summary_linked = summary.replace("Bitcoin", f"<a href='{link}'>Bitcoin</a>")
                elif "новостей" in summary:
                    summary_linked = summary.replace("новостей", f"<a href='{link}'>новостей</a>")
                elif "новости" in summary:
                    summary_linked = summary.replace("новости", f"<a href='{link}'>новости</a>")
                else:
                    # Встраиваем в первое значимое слово
                    words = summary.split()
                    if len(words) > 3:
                        summary_linked = f"{words[0]} {words[1]} <a href='{link}'>{words[2]}</a> {' '.join(words[3:])}"
                    else:
                        summary_linked = f"<a href='{link}'>{summary}</a>"
                
                templates.append(f"{summary_linked}")
                templates.append(f"В новостном фоне: {summary_linked}. Рынок {'реагирует позитивно' if context.get('change_pct', 0) > 0 else 'под давлением'}.")
                templates.append(f"На фоне {summary_linked} {'покупатели активизировались' if context.get('change_pct', 0) > 0 else 'продавцы усилили давление'}.")
            elif title:
                # Фолбэк на заголовок если нет summary
                templates.append(f"На фоне новостей о {title.lower()} рынок {'оживился' if context.get('volume_spike') else 'выжидает'}.")
        
        if correlation:
            templates.append(f"Движение {'синхронно с рынком' if correlation > 0.7 else 'против рынка' if correlation < -0.3 else 'независимое'}.")
        
        # Время суток
        hour = pd.Timestamp.now().hour
        if 9 <= hour <= 11:
            templates.append("Утренняя сессия: формируется направление дня.")
        elif 14 <= hour <= 16:
            templates.append("Американская сессия в разгаре, ждём волатильности.")
        elif 20 <= hour <= 23:
            templates.append("Вечерняя активность, возможны резкие движения.")
        
        return random.choice(templates) if templates else ""


class OutlookModule(NarrativeModule):
    """Модуль прогноза/сценариев (БЕЗ рекомендаций buy/sell)."""
    
    def generate(self, context: dict) -> str:
        trend = context.get("trend")  # bull/bear/range
        nearest_r = context.get("nearest_resistance")
        nearest_s = context.get("nearest_support")
        
        templates = []
        
        if trend == "bull":
            templates.append(f"Пока держимся выше {nearest_s:.0f}$ — смотрю на {nearest_r:.0f}$ сверху. Пробой откроет дорогу выше.")
            templates.append(f"Структура бычья. При удержании {nearest_s:.0f}$ вероятно движение к {nearest_r:.0f}$.")
            templates.append(f"Momentum позитивный. Следующая остановка {nearest_r:.0f}$, потеря {nearest_s:.0f}$ изменит картину.")
        elif trend == "bear":
            templates.append(f"Под {nearest_r:.0f}$ — давление сохраняется. Смотрю на {nearest_s:.0f}$ снизу.")
            templates.append(f"Медвежий расклад. Откат максимум к {nearest_r:.0f}$, затем вероятно продолжение вниз.")
            templates.append(f"Слабость очевидна. Любой отскок к {nearest_r:.0f}$ скорее всего будет коррекцией.")
        else:
            templates.append(f"Диапазон {nearest_s:.0f}$-{nearest_r:.0f}$. Жду пробоя для определения направления.")
            templates.append(f"Боковик. Выход из {nearest_s:.0f}$-{nearest_r:.0f}$ покажет куда идём дальше.")
            templates.append(f"Консолидация в {nearest_s:.0f}$-{nearest_r:.0f}$. Пока просто наблюдаю.")
        
        return random.choice(templates) if templates else ""


class IronicModule(NarrativeModule):
    """Модуль с иронией/сарказмом."""
    
    def generate(self, context: dict) -> str:
        change_pct = context.get("change_pct", 0)
        rsi = context.get("rsi", 50)
        
        templates = []
        
        if abs(change_pct) < 0.5:
            templates.append("Криптовалюта решила отдохнуть. Даже биткоин иногда устаёт от своих американских горок.")
            templates.append("Флэт настолько идеальный, что можно учебники писать. Скучно, но стабильно.")
            templates.append("Рынок в режиме 'посмотрим что будет'. Классика жанра.")
        
        if rsi > 75:
            templates.append("RSI зашкаливает, но это же крипта - здесь свои законы физики.")
            templates.append("Перекупленность? В крипте это просто вторник.")
        
        if change_pct > 3:
            templates.append("Очередной памп. Те, кто купил вчера, открывают шампанское. Остальные ждут коррекции.")
            templates.append("To the moon! (с) каждый криптоинвестор при росте на 3%")
        elif change_pct < -3:
            templates.append("Дамп по классике. Слабые руки продают, киты скупают. История повторяется.")
            templates.append("Красные свечи, паника в чатах. Обычный день в криптомире.")
        
        return random.choice(templates) if templates else ""


class PersonaGenerator:
    """Генератор с разными персонами."""
    
    PERSONAS = {
        "technical": {
            "modules": [PriceActionModule, LevelsModule, IndicatorModule, OutlookModule],
            "weights": [0.25, 0.35, 0.25, 0.15],
            "style": "precise"
        },
        "trader": {
            "modules": [PriceActionModule, LevelsModule, OutlookModule, MarketContextModule],
            "weights": [0.3, 0.25, 0.3, 0.15],
            "style": "practical"
        },
        "analyst": {
            "modules": [MarketContextModule, PriceActionModule, IndicatorModule, OutlookModule],
            "weights": [0.3, 0.2, 0.2, 0.3],
            "style": "comprehensive"
        },
        "ironic": {
            "modules": [PriceActionModule, IronicModule, LevelsModule, OutlookModule],
            "weights": [0.25, 0.35, 0.2, 0.2],
            "style": "witty"
        }
    }
    
    def __init__(self):
        self.modules = {
            "price": PriceActionModule(),
            "levels": LevelsModule(),
            "indicators": IndicatorModule(),
            "context": MarketContextModule(),
            "outlook": OutlookModule(),
            "ironic": IronicModule()
        }
    
    def generate(self, df: pd.DataFrame, sr_levels: List[float], news_data: Optional[dict] = None, timeframe: str = "1H", is_major: bool = True, symbol: str = "BTC") -> str:
        """Генерирует разнообразный живой текст."""
        
        # Анализируем данные
        context = self._build_context(df, sr_levels, news_data, symbol)
        
        current = context["current"]
        change_pct = context["change_pct"]
        rsi = context.get("rsi", 50)
        nearest_r = context.get("nearest_resistance")
        nearest_s = context.get("nearest_support")
        ema_position = context.get("ema_position")
        trend = context.get("trend")
        high_6h = context["high_6h"]
        low_6h = context["low_6h"]
        
        # Заголовок
        emoji = "⚡" if abs(change_pct) > 3 else "📊"
        text = f"<b>{symbol} {emoji}</b>\n\n"
        
        # ВАРИАТИВНОСТЬ - разные стили для каждого запроса
        style = random.choice(["price_action", "levels_focus", "narrative", "ironic"])
        
        if style == "price_action":
            # Фокус на движении цены
            if abs(change_pct) > 3:
                if change_pct > 0:
                    text += f"Дали жару. +{change_pct:.1f}% за последние часы, цена {current:.2f}$. "
                    text += random.choice([
                        f"После теста {low_6h:.2f}$ развернулись и пошли наверх. ",
                        f"Пробили локальный хай, импульс сильный. ",
                        f"Покупатели активизировались, объёмы растут. "
                    ])
                else:
                    text += f"Слили {abs(change_pct):.1f}%. Цена {current:.2f}$, было {high_6h:.2f}$. "
                    text += random.choice([
                        f"Классический дамп, скинули слабые руки. ",
                        f"Откат резкий, но может это коррекция в тренде. ",
                        f"Продавцы взяли контроль, посмотрим где остановятся. "
                    ])
            else:
                text += f"Боковик. Цена колбасится в диапазоне {low_6h:.2f}$-{high_6h:.2f}$, сейчас {current:.2f}$. "
                text += random.choice([
                    "Объёмы слабые, рынок выжидает. ",
                    "Накопление идёт, скоро пробьём куда-нибудь. ",
                    "Флэт затянулся, интересно будет когда выйдем. "
                ])
            
            # Прогноз
            if nearest_s and nearest_r:
                text += f"Смотрю на уровни: {nearest_s:.2f}$ снизу, {nearest_r:.2f}$ сверху. "
                if trend == "bull":
                    text += "Пока держим структуру бычью, можно искать лонги от поддержки. "
                elif trend == "bear":
                    text += "Структура медвежья, шорты в приоритете пока. "
                else:
                    text += "Непонятно куда идём, жду пробоя границ. "
            
            text += random.choice([
                "Наблюдаю дальше.",
                "Продолжаю смотреть.",
                "Буду пробовать зайти если дадут нормальную точку."
            ])
        
        elif style == "levels_focus":
            # Фокус на уровнях
            text += f"Цена {current:.2f}$, за последнее время {change_pct:+.1f}%. "
            
            if nearest_s and nearest_r:
                dist_to_r = ((nearest_r - current) / current) * 100
                dist_to_s = ((current - nearest_s) / current) * 100
                
                if dist_to_r < 1.5:
                    text += f"Подошли вплотную к сопротивлению {nearest_r:.2f}$ (всего {dist_to_r:.1f}% осталось). "
                    text += random.choice([
                        f"Пробьём — откроется дорога выше. Отобьёмся — откат к {nearest_s:.2f}$. ",
                        f"Сейчас самое интересное. Либо пробой и движение, либо отскок и слив. ",
                        f"Ключевой момент. Смотрю как отреагируем на этом уровне. "
                    ])
                elif dist_to_s < 1.5:
                    text += f"Подошли к поддержке {nearest_s:.2f}$. Тест неизбежен. "
                    text += random.choice([
                        f"Удержим — отскок к {nearest_r:.2f}$, потеряем — дальше вниз. ",
                        f"Поддержка сильная, но если пробьют — больно будет. ",
                        f"Смотрю реакцию. Может быть хорошая точка для входа если отскочим. "
                    ])
                else:
                    text += f"Между уровнями {nearest_s:.2f}$-{nearest_r:.2f}$, никуда не торопимся. "
                    text += "Жду подхода к границам диапазона. "
            
            text += random.choice([
                "Пока наблюдаю.",
                "Продолжаю следить за уровнями.",
                "Терпеливо жду своей точки."
            ])
        
        elif style == "narrative":
            # Повествовательный стиль
            text += random.choice([
                f"Смотрю на {symbol}, интересная картина складывается. ",
                f"По {symbol} вот что вижу. ",
                f"Разберу че тут происходит с {symbol}. "
            ])
            text += f"Цена {current:.2f}$, за последние часы {change_pct:+.1f}%. "
            if abs(change_pct) > 2:
                text += random.choice([
                    f"Движение есть, объёмы {'выросли' if change_pct > 0 else 'на падении'}. ",
                    f"{'Выстрелили' if change_pct > 0 else 'Скатились'} прилично, трейдеры активничают. ",
                    f"Импульс {'бычий' if change_pct > 0 else 'медвежий'}, посмотрим продолжится ли. "
                ])
            if rsi:
                if rsi > 65:
                    text += f"RSI {rsi:.0f}, перегрев есть но это не всегда плохо. "
                elif rsi < 35:
                    text += f"RSI {rsi:.0f}, перепродано, потенциал для отскока. "
            if nearest_s and nearest_r:
                text += f"Ключевые зоны: {nearest_s:.2f}$-{nearest_r:.2f}$. "
                if trend == "bull":
                    text += "Пока бычья структура, смотрю продолжение вверх. "
                elif trend == "bear":
                    text += "Медвежья структура, давление сохраняется. "
                else:
                    text += "Боковик, жду выхода из диапазона. "
            text += random.choice([
                "Буду смотреть дальше, отпишу если че.",
                "Продолжаю наблюдать, есть интерес.",
                "Пока все, следим за развитием."
            ])
        else:  # ironic
            # Ироничный стиль
            if abs(change_pct) > 3:
                if change_pct > 0:
                    text += f"Ну вот, решили что достаточно падали. +{change_pct:.1f}% за последние часы, цена {current:.2f}$. "
                    text += random.choice([
                        "Лонгисты открывают шампанское. Шортисты плачут в подушку. ",
                        "Памп как памп. То the moon, как обычно. ",
                        "Киты подкупили, теперь вверх пойдём видимо. "
                    ])
                else:
                    text += f"Классика жанра — дамп на {abs(change_pct):.1f}%. Цена {current:.2f}$. "
                    text += random.choice([
                        "Шортисты довольны, лонгисты в печали. Обычный день в крипте. ",
                        "Слабые руки продали, сильные скупают. История повторяется. ",
                        "Паника в чатах, скамы везде. Ну вы поняли. "
                    ])
            else:
                text += f"Боковик скучный. Цена {current:.2f}$, движение {change_pct:+.1f}%. "
                text += random.choice([
                    "Даже графики смотреть неинтересно. Флэт как он есть. ",
                    "Рынок спит. Трейдеры скучают. Жизнь боль. ",
                    "Криптовалюта решила отдохнуть. Бывает. "
                ])
            
            if nearest_s and nearest_r:
                text += f"Уровни {nearest_s:.2f}$-{nearest_r:.2f}$ если кому интересно. "
            
            text += random.choice([
                "Ну ладно, буду дальше смотреть.",
                "Посмотрим что будет дальше. Сюрпризы любим.",
                "Продолжаю наблюдение. Авось че интересное будет."
            ])
        
        return text
    
    def _build_context(self, df: pd.DataFrame, sr_levels: List[float], news_data: Optional[dict], symbol: str) -> dict:
        """Собирает контекст для генерации."""
        
        recent = df.tail(12)
        current = df["close"].iloc[-1]
        
        # Ценовое движение
        high_6h = recent["high"].max()
        low_6h = recent["low"].min()
        open_6h = recent["open"].iloc[0]
        change_pct = ((current - open_6h) / open_6h) * 100
        
        # Волатильность
        range_pct = ((high_6h - low_6h) / low_6h) * 100
        volatility = "высокая" if range_pct > 3 else "умеренная" if range_pct > 1.5 else "низкая"
        
        # Объёмы
        avg_volume = df["volume"].mean()
        recent_volume = recent["volume"].mean()
        volume_spike = recent_volume > avg_volume * 1.5
        
        # Уровни
        resistance = [l for l in sr_levels if l > current]
        support = [l for l in sr_levels if l < current]
        nearest_r = min(resistance) if resistance else None
        nearest_s = max(support) if support else None
        
        # RSI
        rsi = df.get("rsi", pd.Series()).iloc[-1] if "rsi" in df.columns else None
        
        # EMA позиция
        ema_position = "neutral"
        if "ema20" in df.columns and "ema50" in df.columns:
            if current > df["ema20"].iloc[-1] and current > df["ema50"].iloc[-1]:
                ema_position = "above"
            elif current < df["ema20"].iloc[-1] and current < df["ema50"].iloc[-1]:
                ema_position = "below"
        
        # Тренд
        trend = "bull" if change_pct > 1 else "bear" if change_pct < -1 else "range"
        
        # Недавно тестированные уровни
        recently_tested = None
        for level in sr_levels:
            if abs(current - level) / level < 0.005:  # в пределах 0.5%
                recently_tested = level
                break
        
        return {
            "symbol": symbol,
            "current": current,
            "high_6h": high_6h,
            "low_6h": low_6h,
            "change_pct": change_pct,
            "range_pct": range_pct,
            "volatility": volatility,
            "volume_spike": volume_spike,
            "nearest_resistance": nearest_r,
            "nearest_support": nearest_s,
            "recently_tested": recently_tested,
            "rsi": rsi,
            "ema_position": ema_position,
            "trend": trend,
            "news_data": news_data
        }


def generate_modular_post(df: pd.DataFrame, sr_levels: List[float], news_data: Optional[dict] = None, timeframe: str = "1H", is_major: bool = True, symbol: str = "BTC") -> str:
    """Главная функция для генерации поста."""
    generator = PersonaGenerator()
    return generator.generate(df, sr_levels, news_data, timeframe, is_major, symbol)
