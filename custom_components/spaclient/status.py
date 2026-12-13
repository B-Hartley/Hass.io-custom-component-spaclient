"""Decode physical status without reading or changing the client cache."""

STATUS_MESSAGE = b'\xff\xaf\x13'
PUMP_STATES = ("Off", "Low", "High", None)


def valid_status(payload):
    """Reject short payloads and reserved pump values before parsing."""
    return len(payload) >= 23 and all(
        PUMP_STATES[(payload[index] >> shift) & 0x03] is not None
        for index, shifts in ((11, (0, 2, 4, 6)), (12, (0, 2)))
        for shift in shifts
    )


def native_mode(payload):
    """Describe the operating mode reported by the physical status packet."""
    if payload[0] == 0x05 or payload[22] == 0x40:
        return "hold"
    if payload[22] & 0x01:
        return "standby"
    if payload[0] == 0x01 or payload[1] == 0x01:
        return "priming"
    if payload[0] != 0 or payload[22] != 0:
        return "unknown"
    return ("ready", "rest", "ready_in_rest", "ready_in_rest")[payload[5] & 0x03]


def decode_snapshot(payload, low_range, high_range, lights):
    """Decode the existing Celsius snapshot; ranges supplied by the spa are °F."""
    if not valid_status(payload) or not payload[9] & 0x01:
        return None

    high = bool(payload[10] & 0x04)
    minimum, maximum = high_range if high else low_range
    if not 32 <= minimum <= maximum <= 104:
        return None
    minimum = round((minimum - 32) * 5 / 9 * 2) / 2
    maximum = round((maximum - 32) * 5 / 9 * 2) / 2
    target = payload[20] / 2
    if not minimum <= target <= maximum:
        return None

    return {
        "target": target,
        "minimum": minimum,
        "maximum": maximum,
        "scale": "Celsius",
        "range_name": "High" if high else "Low",
        "pump1": PUMP_STATES[payload[11] & 0x03],
        "pump2": PUMP_STATES[(payload[11] >> 2) & 0x03],
        "water": payload[2] / 2 if 40 <= payload[2] <= 84 else None,
        "heating": {0: False, 1: True, 2: False}.get((payload[10] >> 4) & 0x03),
        "native_mode": native_mode(payload),
        "circulation": bool(payload[13] & 0x02),
        "light1": {0: False, 3: True}.get(payload[14] & 0x03) if lights[0] else None,
        "light2": {0: False, 3: True}.get((payload[14] >> 2) & 0x03) if lights[1] else None,
    }
