import csv
import io
import json
import os
import urllib.request

HEARHAM_API_URL = "https://hearham.com/api/repeaters/v1"
LOCAL_ARD_FILES = ["ard_repeaters.json", "ard_repeaters.csv"]
OUTPUT_DIR = "grids"

# Rough bounding box for North America (US, Canada, Mexico, Caribbean)
NA_LAT_MIN, NA_LAT_MAX = 7.0, 84.0
NA_LON_MIN, NA_LON_MAX = -172.0, -52.0


def latlon_to_maidenhead(lat: float, lon: float, precision: int = 6) -> str:
    """Convert decimal lat/lon to a 4- or 6-character Maidenhead grid square."""
    adj_lon = lon + 180.0
    adj_lat = lat + 90.0

    field_lon = chr(ord("A") + int(adj_lon // 20))
    field_lat = chr(ord("A") + int(adj_lat // 10))

    sq_lon = str(int((adj_lon % 20) // 2))
    sq_lat = str(int(adj_lat % 10))

    grid = f"{field_lon}{field_lat}{sq_lon}{sq_lat}"

    if precision >= 6:
        sub_lon = chr(ord("a") + int(((adj_lon % 2) / 2.0) * 24))
        sub_lat = chr(ord("a") + int((adj_lat % 1.0) * 24))
        grid += f"{sub_lon}{sub_lat}"

    return grid


def http_get_text(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; GarminHamRepeaterBuilder/1.0)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace").strip()


def normalize_record(r: dict) -> dict | None:
    """Normalize a raw repeater dict into our compact schema."""
    try:
        lat = float(r.get("latitude") or r.get("lat") or 0)
        lon = float(r.get("longitude") or r.get("lon") or r.get("lng") or 0)
        freq = float(
            r.get("frequency")
            or r.get("freq")
            or r.get("output")
            or r.get("outputFrequency")
            or 0
        )
    except (TypeError, ValueError):
        return None

    if not (NA_LAT_MIN <= lat <= NA_LAT_MAX and NA_LON_MIN <= lon <= NA_LON_MAX):
        return None
    if freq <= 0:
        return None

    if freq > 10000:
        freq = round(freq / 1_000_000.0, 5)
    else:
        freq = round(freq, 5)

    offset = r.get("offset")
    if offset is None and ("input" in r or "inputFrequency" in r):
        try:
            inp = float(r.get("input") or r.get("inputFrequency") or 0)
            if inp > 10000:
                inp = inp / 1_000_000.0
            offset = round(inp - freq, 4) if inp > 0 else 0.0
        except (TypeError, ValueError):
            offset = 0.0
    else:
        try:
            offset = float(offset or 0)
            if abs(offset) > 1000:
                offset = round(offset / 1_000_000.0, 4)
            else:
                offset = round(offset, 4)
        except (TypeError, ValueError):
            offset = 0.0

    callsign = str(r.get("callsign") or r.get("call_sign") or r.get("call") or "").strip().upper()
    if not callsign:
        return None

    tone = (
        r.get("encode")
        or r.get("tone")
        or r.get("ctcssTx")
        or r.get("tone_in")
        or r.get("ctcss")
        or ""
    )

    city = str(r.get("city") or r.get("location") or r.get("nearest_city") or "").strip()
    state = str(r.get("state") or r.get("region") or "").strip()
    if city and state and state.lower() not in city.lower():
        city = f"{city}, {state}"

    return {
        "c": callsign,
        "f": freq,
        "o": offset,
        "t": str(tone).strip(),
        "m": str(r.get("mode") or "FM").strip(),
        "g": latlon_to_maidenhead(lat, lon, precision=6),
        "lat": round(lat, 5),
        "lon": round(lon, 5),
        "city": city,
    }


def fetch_hearham() -> list[dict]:
    raw_text = http_get_text(HEARHAM_API_URL)
    data = json.loads(raw_text)
    items = data["repeaters"] if isinstance(data, dict) and "repeaters" in data else data
    return [norm for r in items if (norm := normalize_record(r))]


def load_local_ard() -> list[dict]:
    """Optional: merge local ard_repeaters.json or ard_repeaters.csv if placed in this folder."""
    raw_records = []
    for fname in LOCAL_ARD_FILES:
        if os.path.exists(fname):
            print(f"Found local ARD file: {fname}")
            with open(fname, "r", encoding="utf-8") as f:
                content = f.read()
            if fname.endswith(".json"):
                parsed = json.loads(content)
                raw_records = parsed.get("repeaters", parsed) if isinstance(parsed, dict) else parsed
            elif fname.endswith(".csv"):
                raw_records = list(csv.DictReader(io.StringIO(content)))
            break
    return [norm for r in raw_records if (norm := normalize_record(r))]


def build_grid_files(repeaters: list[dict]):
    buckets: dict[str, dict[tuple, dict]] = {}

    for rep in repeaters:
        grid4 = rep["g"][:4]
        dedup_key = (rep["c"], round(rep["f"], 3))
        existing = buckets.setdefault(grid4, {}).get(dedup_key)
        if not existing or (not existing["t"] and rep["t"]):
            buckets[grid4][dedup_key] = rep

    for grid4, items_map in sorted(buckets.items()):
        field_folder = grid4[:2]
        target_dir = os.path.join(OUTPUT_DIR, field_folder)
        os.makedirs(target_dir, exist_ok=True)

        # Sort alphabetically by callsign, then by frequency
        sorted_items = sorted(items_map.values(), key=lambda x: (x["c"], x["f"]))
        out_path = os.path.join(target_dir, f"{grid4}.json")

        with open(out_path, "w", encoding="utf-8") as f:
            lines = [json.dumps(item, separators=(",", ":")) for item in sorted_items]
            f.write("[\n" + ",\n".join(lines) + "\n]\n")

    print(f"Done! Created {len(buckets)} grid files inside ./{OUTPUT_DIR}/XX/XXNN.json")


if __name__ == "__main__":
    print("Fetching HearHam repeater database...")
    hh_list = fetch_hearham()
    print(f"  -> {len(hh_list)} North American repeaters from HearHam")

    ard_list = load_local_ard()
    if ard_list:
        print(f"  -> {len(ard_list)} North American repeaters from local ARD file")

    build_grid_files(hh_list + ard_list)
