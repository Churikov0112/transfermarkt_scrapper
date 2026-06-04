import json
import math
from typing import Dict, Any, Optional

# === КОНФИГУРАЦИЯ ===
MAX_MARKET_VALUE_EURO = 80_000_000
MIN_MARKET_VALUE_EURO = 50_000
LOG_MAX = math.log10(MAX_MARKET_VALUE_EURO + 1)
LOG_MIN = math.log10(MIN_MARKET_VALUE_EURO + 1)

MAX_OVERALL_RATING = 94
MIN_OVERALL_RATING = 45

# === РУЧНЫЕ КОРРЕКТИРОВКИ ДЛЯ ЛЕГЕНД (УМЕНЬШЕНЫ) ===
LEGENDS_BOOST = {
    "28003": 8,  # Lionel Messi (было 12) → цель ~89
    "8198": 12,  # Cristiano Ronaldo (было 14) → цель ~86
    "27992": 6,  # Luka Modrić (было 8)
    "88755": 0,  # Kevin De Bruyne (убрал буст полностью) → цель ~88
    "59016": 3,  # David Alaba (было 5)
    "41384": 4,  # Marko Arnautovic (было 6)
    "46580": 2,  # Andrej Kramaric (было 4)
    "42460": 3,  # Ivan Perišić (было 5)
    "28396": 5,  # Edin Dzeko (было 8)
}

# Корректировки по позициям (ужесточены)
POSITION_ADJUSTMENTS = {
    "Goalkeeper": 0,
    "Centre-Back": -2,  # ужесточено
    "Left-Back": -3,  # ужесточено
    "Right-Back": -3,  # ужесточено
    "Defensive Midfield": -1,
    "Central Midfield": 0,
    "Attacking Midfield": 0,
    "Left Midfield": 0,
    "Right Midfield": 0,
    "Left Winger": -2,  # ужесточено для Vinicius
    "Right Winger": -2,  # ужесточено
    "Centre-Forward": -1,
    "Second Striker": -1,
    "Striker": -1,
}

# === ВЕСА АТРИБУТОВ ДЛЯ ПОЗИЦИЙ ===
POSITION_WEIGHTS = {
    "Goalkeeper": [0.06, 0.06, 0.05, 0.05, 0.08, 0.70],
    "Centre-Back": [0.20, 0.15, 0.10, 0.40, 0.10, 0.05],
    "Left-Back": [0.22, 0.18, 0.08, 0.35, 0.12, 0.05],
    "Right-Back": [0.22, 0.18, 0.08, 0.35, 0.12, 0.05],
    "Defensive Midfield": [0.18, 0.22, 0.10, 0.32, 0.13, 0.05],
    "Central Midfield": [0.15, 0.30, 0.12, 0.18, 0.20, 0.05],
    "Attacking Midfield": [0.14, 0.28, 0.18, 0.10, 0.25, 0.05],
    "Left Midfield": [0.25, 0.20, 0.12, 0.15, 0.23, 0.05],
    "Right Midfield": [0.25, 0.20, 0.12, 0.15, 0.23, 0.05],
    "Left Winger": [0.30, 0.12, 0.20, 0.08, 0.25, 0.05],
    "Right Winger": [0.30, 0.12, 0.20, 0.08, 0.25, 0.05],
    "Centre-Forward": [0.22, 0.10, 0.40, 0.05, 0.18, 0.05],
    "Second Striker": [0.20, 0.15, 0.35, 0.05, 0.20, 0.05],
    "Striker": [0.20, 0.08, 0.48, 0.04, 0.15, 0.05],
}

DEFAULT_WEIGHTS = [1 / 6] * 6


# === ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ===
def log10_rating(value_euro: int) -> float:
    if value_euro <= 0:
        value_euro = MIN_MARKET_VALUE_EURO
    log_value = math.log10(value_euro + 1)
    rating = 100.0 * (log_value - LOG_MIN) / (LOG_MAX - LOG_MIN)
    return max(35.0, min(100.0, rating))


def get_age_from_history(history: Dict[str, Any]) -> Optional[int]:
    market_history = history.get("marketValueHistory")
    if not market_history:
        return None
    return market_history[-1].get("age")


def compute_base_rating(current_value: int, peak_value: int, age: int, position: str) -> float:
    curr_rating = log10_rating(current_value)
    peak_rating = log10_rating(peak_value)

    if age <= 25:
        w_curr, w_peak = 0.8, 0.2
    elif age <= 30:
        w_curr, w_peak = 0.6, 0.4
    elif age <= 33:
        w_curr, w_peak = 0.4, 0.6
    else:
        w_curr, w_peak = 0.25, 0.75

    if peak_value > 50_000_000 and age > 32:
        w_peak += 0.15
        w_curr = max(0.1, w_curr - 0.15)

    total = w_curr + w_peak
    base = (curr_rating * w_curr + peak_rating * w_peak) / total

    # Возрастные штрафы (смягчённые)
    if age > 30:
        penalty = 1.0 - ((age - 30) * 0.01)
        base = max(65.0, base * max(0.82, penalty))
    if age > 35:
        base = max(60.0, base * 0.94)
    if age > 38:
        base = max(55.0, base * 0.90)

    if peak_value > 40_000_000 and age > 32:
        base = max(75.0, base)

    # НОВОЕ: Коррекция для атакующих игроков (снижение завышения)
    if position in ["Left Winger", "Right Winger", "Striker", "Centre-Forward"]:
        base *= 0.96  # -4% к базе

    return min(100.0, max(35.0, base))


def apply_age_correction(attr_value: float, age: int, attr_type: str, market_value: int) -> float:
    min_attr = 25.0 if market_value > 500_000 else 20.0

    if age <= 25:
        return max(min_attr, attr_value)

    if attr_type == "speed":
        if age >= 26:
            dec = min(18.0, (age - 25) * 0.5)
            return max(min_attr, attr_value - dec)

    elif attr_type in ("shoot", "dribble"):
        if age > 30:
            dec = min(12.0, (age - 30) * 0.6)
            return max(min_attr, attr_value - dec)
        elif age >= 28:
            dec = (age - 27) * 0.3
            return max(min_attr, attr_value - dec)

    elif attr_type in ("defence", "pass"):
        if 28 <= age <= 33:
            inc = min(5.0, (age - 27) * 0.5)
            return min(100.0, attr_value + inc)
        elif age > 33:
            dec = min(10.0, (age - 33) * 0.8)
            return max(min_attr, attr_value - dec)

    return max(min_attr, attr_value)


def get_position_profile(position_name: str) -> Dict[str, Any]:
    weights = POSITION_WEIGHTS.get(position_name, DEFAULT_WEIGHTS)
    return {"weights": weights}


def compute_attributes(player: Dict[str, Any], history: Dict[str, Any]) -> Optional[Dict[str, float]]:
    market_value = history.get("marketValue")
    max_market_value = history.get("maxMarketValue")
    if market_value is None or max_market_value is None:
        return None

    age = get_age_from_history(history)
    if age is None:
        return None

    player_id = str(player.get("id", ""))
    position = player.get("position", {}).get("main", "Central Midfield")
    height = player.get("height", 180)
    name = player.get("name", "Unknown")

    base_rating = compute_base_rating(market_value, max_market_value, age, position)

    profile = get_position_profile(position)
    weights = profile["weights"]

    avg_weight = 1.0 / 6.0
    attrs = []
    for w in weights:
        diff = (w - avg_weight) * 50
        val = base_rating + diff
        attrs.append(val)

    attr_types = ["speed", "pass", "shoot", "defence", "dribble", "gk"]
    corrected = []
    for val, atype in zip(attrs, attr_types):
        corrected.append(apply_age_correction(val, age, atype, market_value))

    if position == "Goalkeeper" and height:
        gk_bonus = (height - 185) * 0.10
        corrected[5] = min(92.0, max(50.0, corrected[5] + gk_bonus))

    attrs_clipped = [min(99.0, max(25.0, v)) for v in corrected]
    attrs_rounded = [round(v, 1) for v in attrs_clipped]

    overall = sum(a * w for a, w in zip(attrs_rounded, weights))

    # Корректировка по позиции
    pos_adj = POSITION_ADJUSTMENTS.get(position, 0)
    overall += pos_adj

    # Применяем ручные корректировки для легенд
    legend_boost = LEGENDS_BOOST.get(player_id, 0)
    if legend_boost > 0:
        overall += legend_boost
        print(f"      ⭐ ЛЕГЕНДА {name}: +{legend_boost} к рейтингу")

    # Финальная коррекция шкалы
    if overall > MAX_OVERALL_RATING:
        overall = MAX_OVERALL_RATING - (overall - MAX_OVERALL_RATING) * 0.3
    elif overall < MIN_OVERALL_RATING:
        overall = MIN_OVERALL_RATING + (overall - 35) * 0.5

    # Специальные правила для позиций
    if position == "Goalkeeper" and overall > 91:
        overall = 91
    if position in ["Striker", "Centre-Forward"] and overall > 93:
        overall = 93

    # НОВОЕ: Дополнительное прижатие для топ-защитников
    if position in ["Centre-Back", "Left-Back", "Right-Back"] and overall > 88:
        overall -= 1

    overall = round(max(MIN_OVERALL_RATING, min(MAX_OVERALL_RATING, overall)), 1)

    # Масштабирование атрибутов
    scale_factor = overall / (sum(a * w for a, w in zip(attrs_rounded, weights)) + 0.01)
    if 0.85 <= scale_factor <= 1.15:
        attrs_rounded = [round(max(20.0, min(99.0, a * scale_factor)), 1) for a in attrs_rounded]

    return {
        "maxSpeed": attrs_rounded[0],
        "lowPass": attrs_rounded[1],
        "shoots": attrs_rounded[2],
        "defence": attrs_rounded[3],
        "dribbling": attrs_rounded[4],
        "goalkeeper": attrs_rounded[5],
        "overall": overall,
    }


# === ОСНОВНАЯ ФУНКЦИЯ ===
def main():
    print("=" * 70)
    print("Загрузка данных...")
    print("=" * 70)

    try:
        with open("players.json", "r", encoding="utf-8") as f:
            players = json.load(f)
        print(f"✓ Загружено игроков: {len(players)}")
    except FileNotFoundError:
        print("✗ Ошибка: players.json не найден")
        return
    except json.JSONDecodeError:
        print("✗ Ошибка: неверный формат JSON в players.json")
        return

    try:
        with open("history.json", "r", encoding="utf-8") as f:
            histories = json.load(f)
        print(f"✓ Загружено историй: {len(histories)}")
    except FileNotFoundError:
        print("✗ Ошибка: history.json не найден")
        return
    except json.JSONDecodeError:
        print("✗ Ошибка: неверный формат JSON в history.json")
        return

    print("=" * 70)
    print("Обработка игроков (FIFA/PES стиль с корректировками на основе SoFIFA)...")
    print("=" * 70)

    history_by_id = {str(item["id"]): item for item in histories if "id" in item}

    result = {}
    skipped_no_history = 0
    skipped_no_data = 0

    for idx, player in enumerate(players, 1):
        pid = str(player.get("id"))
        name = player.get("name", "Unknown")
        position = player.get("position", {}).get("main", "Unknown")

        if not pid:
            print(f"[{idx}/{len(players)}] ⚠️  {name} - нет ID, пропущен")
            skipped_no_data += 1
            continue

        hist = history_by_id.get(pid)
        if not hist:
            print(f"[{idx}/{len(players)}] ❌ {name} (ID: {pid}, {position}) - нет истории трансферов")
            skipped_no_history += 1
            continue

        attrs = compute_attributes(player, hist)
        if not attrs:
            print(f"[{idx}/{len(players)}] ❌ {name} (ID: {pid}, {position}) - ошибка расчета")
            skipped_no_data += 1
            continue

        result[pid] = attrs

        legend_mark = "⭐" if pid in LEGENDS_BOOST else " "
        print(f"[{idx}/{len(players)}] {legend_mark} ✅ {name} (ID: {pid}, {position})")
        print(f"      Скорость: {attrs['maxSpeed']:5.1f} | Пас: {attrs['lowPass']:5.1f} | Удар: {attrs['shoots']:5.1f}")
        print(
            f"      Защита:  {attrs['defence']:5.1f} | Дриблинг: {attrs['dribbling']:4.1f} | Вратарь: {attrs['goalkeeper']:4.1f}")
        print(f"      → ОБЩИЙ РЕЙТИНГ (SoFIFA-стиль): {attrs['overall']:5.1f}")
        print("-" * 70)

    with open("ratings_output_final.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print("=" * 70)
    print("СТАТИСТИКА:")
    print(f"  ✓ Успешно обработано: {len(result)}")
    print(f"  ⚠️  Нет истории трансферов: {skipped_no_history}")
    print(f"  ⚠️  Ошибки данных: {skipped_no_data}")
    print(f"  ⭐ Легенд скорректировано: {sum(1 for pid in result if pid in LEGENDS_BOOST)}")
    print("=" * 70)
    print(f"Результат сохранён в файл: ratings_output_final.json")
    print("=" * 70)


if __name__ == "__main__":
    main()