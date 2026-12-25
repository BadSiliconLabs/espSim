"""A rough power budget: typical currents of the chip and each part, from what they are doing now (the live state),
and how long a battery would last. Datasheet-typical values at 3.3 V, so a guide for choosing a battery, not a
measurement."""
from __future__ import annotations

# the chip, by what it is doing (mA)
CHIP = {"s3": {"active": 45.0, "wifi": 110.0, "ble": 70.0, "light_sleep": 2.0, "deep_sleep": 0.012},
        "esp32": {"active": 50.0, "wifi": 120.0, "ble": 80.0, "light_sleep": 1.0, "deep_sleep": 0.010},
        "c3": {"active": 25.0, "wifi": 90.0, "ble": 50.0, "light_sleep": 0.2, "deep_sleep": 0.005}}

# part type -> (mA when idle, mA when busy, what "busy" means)
PARTS = {
    "led": (0.0, 10.0, "lit"), "rgb_led": (0.0, 20.0, "lit"), "ws2812": (0.6, 20.0, "per lit pixel at full white /3"),
    "ili9341": (5.0, 75.0, "backlight on"), "st7789": (4.0, 40.0, "backlight on"), "st7789_par8": (4.0, 40.0, "backlight on"), "st7735": (3.0, 30.0, "backlight on"),
    "ili9488": (6.0, 110.0, "backlight on"), "st7796": (6.0, 110.0, "backlight on"), "gc9a01": (3.0, 25.0, "backlight on"),
    "ssd1306": (0.01, 15.0, "display on"), "sh1106": (0.01, 15.0, "display on"),
    "lcd1602": (1.5, 25.0, "backlight"), "lcd2004": (1.5, 30.0, "backlight"),
    "sd_card": (0.2, 50.0, "reading/writing"), "max98357a": (2.4, 120.0, "playing"),
    "gps": (25.0, 30.0, "tracking"), "meshtastic": (40.0, 120.0, "the companion runs on its own battery"),
    "bme280": (0.001, 0.7, "measuring"), "bmp280": (0.001, 0.7, "measuring"), "mpu6050": (3.8, 3.8, ""),
    "dht22": (0.05, 1.5, ""), "dht11": (0.05, 1.5, ""), "ds18b20": (0.001, 1.0, ""), "hcsr04": (2.0, 15.0, ""),
    "servo": (5.0, 250.0, "moving"), "buzzer": (0.0, 25.0, "sounding"), "relay": (0.0, 70.0, "on"),
    "max7219": (8.0, 150.0, "lit"), "tm1637": (2.0, 40.0, "lit"), "a4988": (5.0, 1000.0, "the motor supply"),
    "uln2003": (0.0, 240.0, "a coil on"), "tca8418": (0.05, 0.3, ""), "max17048": (0.023, 0.023, ""),
    "xpt2046": (0.2, 0.3, ""), "ft6206": (0.5, 3.0, ""), "gt911": (0.5, 8.0, ""), "cst816": (0.005, 2.5, ""), "bh1750": (0.12, 0.12, ""), "sht31": (0.002, 0.8, ""),
    "aht20": (0.001, 0.98, ""), "ds3231": (0.11, 0.2, ""), "ina219": (1.0, 1.0, ""), "ads1115": (0.15, 0.15, ""),
    "mcp4725": (0.2, 0.4, ""), "pcf8574": (0.01, 0.1, ""), "at24c32": (0.001, 1.0, ""), "rotary_encoder": (0.0, 0.0, ""),
    "keypad": (0.0, 0.0, ""), "button": (0.0, 0.0, ""), "switch": (0.0, 0.0, ""), "potentiometer": (0.3, 0.3, ""),
    "tdeck_keyboard": (5.0, 8.0, ""), "cardputer_keyboard": (0.0, 0.0, ""),
}
OWN_SUPPLY = {"meshtastic", "a4988", "uln2003"}     # not from the board's 3.3 V


def _busy(ty: str, st: dict) -> float:
    """0..1: how busy a part is from its live state."""
    if not st:
        return 0.0
    if ty in ("led",):
        return float(st.get("brightness", 1.0 if st.get("on") else 0.0))
    if ty == "rgb_led":
        return sum(float(x) for x in st.get("rgb", [0, 0, 0])) / 3
    if ty == "ws2812":
        leds = st.get("leds") or []
        return sum(sum(c) for c in leds) / (765 * max(1, len(leds)))
    if ty in ("ili9341", "st7789", "st7735", "st7789_par8", "ili9488", "st7796", "gc9a01"):
        if st.get("backlight") is False or st.get("on") is False:
            return 0.0
        return float(st.get("brightness", 1.0) or 1.0)
    if ty in ("ssd1306", "sh1106"):
        return 1.0 if st.get("on", True) else 0.0
    if ty == "buzzer":
        return 1.0 if st.get("tone_hz") else 0.0
    if ty == "relay":
        return 1.0 if st.get("level") == 1 else 0.0
    if ty == "max98357a":
        return 1.0 if st.get("playing") else 0.0
    if ty == "tm1637" or ty == "max7219":
        return 1.0 if st.get("on") or any(d.get("on") for d in st.get("devices", [])) else 0.0
    return 0.0


def estimate(project, live: dict | None, chip_state: str = "active", wifi: bool = False, ble: bool = False) -> dict:
    """{"total_ma", "chip_ma", "parts": [{"id", "type", "ma", "note"}], "battery": {...} or None}."""
    chip = CHIP.get(project.board.chip, CHIP["s3"])
    state = "wifi" if wifi and chip_state == "active" else "ble" if ble and chip_state == "active" else chip_state
    chip_ma = chip.get(state, chip["active"])
    rows, total = [], chip_ma
    live = live or {}
    for p in project.parts:
        ty = p.get("type")
        if ty not in PARTS:
            continue
        idle, busy, what = PARTS[ty]
        b = _busy(ty, live.get(p["id"], {}))
        if ty == "ws2812":
            n = int(p.get("width", 0) or 0) * int(p.get("height", 0) or 0) or int(p.get("count", 8) or 8)
            ma = idle * n + busy * 3 * n * b
        else:
            ma = idle + (busy - idle) * b
        if chip_state == "deep_sleep" and ty not in OWN_SUPPLY:
            ma = idle if idle < 1 else idle * 0.1     # most parts are left idle (or powered down) in deep sleep
        own = ty in OWN_SUPPLY
        rows.append({"id": p["id"], "type": ty, "ma": round(ma, 3), "note": ("own supply; " if own else "") + (what if b else "")})
        if not own:
            total += ma
    cell = next((p for p in project.parts if p.get("type") in ("lipo", "battery")), None)
    batt = None
    if cell:
        cap = float(cell.get("capacity_mah", 2000))
        soc = float((live.get(cell["id"]) or {}).get("soc", cell.get("soc", 80)))
        hours = cap * soc / 100 * 0.9 / max(0.001, total)
        batt = {"part": cell["id"], "capacity_mah": cap, "soc": soc, "hours": round(hours, 1)}
    return {"chip_state": state, "chip_ma": chip_ma, "total_ma": round(total, 2), "parts": rows, "battery": batt}
