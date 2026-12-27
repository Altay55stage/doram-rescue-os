"""Read-only GNSS fixes from local gpsd or an already configured LTE modem.

No IP positioning, radio configuration, or modem identifiers are returned.
"""

import datetime as dt
import json
import math
import shutil
import socket
import subprocess
import time

MAX_FIX_AGE_S = 15.0


def _result(status, source=None, detail=None, **fields):
    result = {"status": status, "source": source, "mode": "REAL",
              "latitude_deg": None, "longitude_deg": None, "altitude_m": None,
              "horizontal_accuracy_m": None, "timestamp_s": None}
    if detail:
        result["detail"] = detail
    result.update(fields)
    return result


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _fix(source, lat, lon, stamp, altitude=None, accuracy=None):
    lat, lon = _number(lat), _number(lon)
    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return _result("NO_FIX", source, "GNSS coordinates missing or invalid")
    if stamp is None:
        return _result("TIME_UNVERIFIED", source, "GNSS date and freshness unavailable")
    if not -2 <= time.time() - stamp <= MAX_FIX_AGE_S:
        return _result("STALE_FIX", source, "GNSS timestamp is stale or in the future")
    accuracy = _number(accuracy)
    return _result("FIX", source, latitude_deg=lat, longitude_deg=lon,
                   timestamp_s=stamp, altitude_m=_number(altitude),
                   horizontal_accuracy_m=accuracy if accuracy is not None and accuracy >= 0 else None)


def _stopped(stop_event):
    return stop_event is not None and stop_event.is_set()


def _gpsd(deadline, stop_event):
    source = "GPSD"
    last = _result("NO_FIX", source)
    try:
        with socket.create_connection(("127.0.0.1", 2947),
                                      timeout=max(.001, min(.2, deadline - time.monotonic()))) as sock:
            sock.settimeout(.1)
            sock.sendall(b'?WATCH={"enable":true,"json":true};\n')
            pending = b""
            total = 0
            while time.monotonic() < deadline:
                if _stopped(stop_event):
                    return _result("STOPPED", source)
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                total += len(chunk)
                pending += chunk
                if total > 262144 or len(pending) > 32768:
                    return _result("INVALID_DATA", source, "gpsd response exceeds limit")
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    try:
                        data = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if not isinstance(data, dict) or data.get("class") != "TPV":
                        continue
                    if data.get("mode") not in (2, 3):
                        last = _result("NO_FIX", source)
                        continue
                    x, y = _number(data.get("epx")), _number(data.get("epy"))
                    accuracy = (math.hypot(x, y) if x is not None and y is not None
                                and x >= 0 and y >= 0 else _number(data.get("eph")))
                    last = _fix(source, data.get("lat"), data.get("lon"),
                                _timestamp(data.get("time")), data.get("altHAE"), accuracy)
                    if last["status"] == "FIX":
                        last["accuracy_semantics"] = ("gpsd receiver error estimate; confidence level depends on receiver"
                                                      if last["horizontal_accuracy_m"] is not None else "unknown")
                        if last["altitude_m"] is not None:
                            last["altitude_reference"] = "WGS84_ELLIPSOID"
                        return last
    except (OSError, ValueError):
        return _result("UNAVAILABLE", source, "Local gpsd is not reachable")
    return last


def _field(data, key):
    if key in data:
        return data[key]
    for part in key.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def _rmc_fix(value):
    """Read dated active RMC sentences, rejecting corruption and undated GGA."""
    sentences = value if isinstance(value, list) else str(value or "").splitlines()
    for sentence in sentences:
        if not isinstance(sentence, str) or not sentence.startswith(("$GPRMC,", "$GNRMC,")):
            continue
        try:
            payload, checksum = sentence[1:].strip().split("*")
            actual = 0
            for char in payload:
                actual ^= ord(char)
            if len(checksum) != 2 or actual != int(checksum, 16):
                continue
            parts = payload.split(",")
            if parts[2] != "A" or parts[4] not in ("N", "S") or parts[6] not in ("E", "W"):
                continue
            date, clock = parts[9], parts[1]
            if len(date) != 6 or len(clock.split(".")[0]) != 6:
                continue
            parsed = dt.datetime.strptime(date + clock.split(".")[0], "%d%m%y%H%M%S").replace(tzinfo=dt.timezone.utc)
            def coordinate(raw, hemisphere, digits):
                minutes = float(raw[digits:])
                if not 0 <= minutes < 60:
                    raise ValueError("invalid NMEA minutes")
                return (int(raw[:digits]) + minutes / 60) * (-1 if hemisphere in ("S", "W") else 1)
            fix = _fix("MODEMMANAGER_GNSS", coordinate(parts[3], parts[4], 2),
                       coordinate(parts[5], parts[6], 3), parsed.timestamp())
            if fix["status"] == "FIX":
                return fix
        except (ValueError, IndexError, OverflowError):
            continue
    return None


def _modem_data(data):
    source = "MODEMMANAGER_GNSS"
    if not isinstance(data, dict):
        return _result("INVALID_DATA", source)
    get = lambda name: _field(data, "modem.location." + name)
    fix = _fix(source, get("gps.latitude"), get("gps.longitude"),
               _timestamp(get("gps.utc")), get("gps.altitude"))
    if fix["status"] == "FIX":
        return fix
    rmc = _rmc_fix(get("gps.nmea"))
    if rmc is not None:
        return rmc
    if fix["status"] != "NO_FIX":
        return fix
    if any(get("3gpp." + field) not in (None, "", "--") for field in ("mcc", "mnc", "lac", "tac", "cid")):
        return _result("CELL_IDENTIFIERS_ONLY", source,
                       "Cellular identifiers available; no geographic GNSS fix")
    return fix


def _reap(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.communicate(timeout=.2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate(timeout=.2)


def _modem(deadline, stop_event):
    source = "MODEMMANAGER_GNSS"
    executable = shutil.which("mmcli")
    if not executable:
        return _result("UNAVAILABLE", source, "mmcli is not installed")
    process = None
    try:
        process = subprocess.Popen([executable, "--modem=0", "--location-get", "--output-json"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        while time.monotonic() < deadline:
            if _stopped(stop_event):
                _reap(process)
                return _result("STOPPED", source)
            try:
                output, _ = process.communicate(timeout=min(.1, max(.001, deadline - time.monotonic())))
                if process.returncode:
                    return _result("UNAVAILABLE", source, "Modem GNSS query failed")
                if len(output) > 262144:
                    return _result("INVALID_DATA", source)
                return _modem_data(json.loads(output))
            except subprocess.TimeoutExpired:
                continue
        _reap(process)
        return _result("TIMEOUT", source)
    except (OSError, ValueError, UnicodeDecodeError):
        if process is not None:
            _reap(process)
        return _result("INVALID_DATA", source, "Modem GNSS response unavailable or malformed")


def get_location(timeout_s=3, stop_event=None):
    """Return a timestamp-validated real fix, or a precise non-fix status.

    Total query budget is capped at 30 seconds; subprocess cleanup may add 0.4s.
    GPSD gets at most one second before querying existing modem GNSS state.
    """
    timeout = _number(timeout_s)
    if timeout is None or timeout <= 0:
        return _result("TIMEOUT")
    if _stopped(stop_event):
        return _result("STOPPED")
    start = time.monotonic()
    deadline = start + min(timeout, 30)
    gps = _gpsd(min(deadline, start + min(1, timeout * .4)), stop_event)
    if gps["status"] in ("FIX", "STOPPED"):
        return gps
    if _stopped(stop_event):
        return _result("STOPPED")
    if time.monotonic() >= deadline:
        return gps
    modem = _modem(deadline, stop_event)
    if modem["status"] == "UNAVAILABLE" and gps["status"] != "UNAVAILABLE":
        return gps
    modem["provider_statuses"] = {"GPSD": gps["status"], "MODEMMANAGER_GNSS": modem["status"]}
    return modem
