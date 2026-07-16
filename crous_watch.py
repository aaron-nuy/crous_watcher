#!/usr/bin/env python3

from __future__ import annotations

import json
import logging
import os
import random
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests
from dotenv import load_dotenv
from urllib3.util.retry import Retry

load_dotenv()

from notifiers import notify_all

BASE = "https://trouverunlogement.lescrous.fr"
TOOL_ID = int(os.getenv("TOOL_ID", "47"))
API_URL = f"{BASE}/api/fr/search/{TOOL_ID}"
PHOTON_URL = f"{BASE}/photon/api"
DEFAULT_REFERER = f"{BASE}/tools/{TOOL_ID}/search"

STATE_FILE = Path(os.getenv("STATE_FILE", "crous_watch_state.json"))

PRICE_MAX = int(os.getenv("PRICE_MAX", "10000000"))
AREA_MIN = int(os.getenv("AREA_MIN", "0"))

MAX_BACKOFF = int(os.getenv("MAX_BACKOFF", "600"))
SESSION_REFRESH_EVERY = int(os.getenv("SESSION_REFRESH_EVERY", "200"))

HEADERS_COMMON = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
    "DNT": "1",
    "Sec-GPC": "1",
    "sec-ch-ua": '"Not)A;Brand";v="8", "Chromium";v="138"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
}

API_HEADERS = {
    **HEADERS_COMMON,
    "Accept": "application/ld+json, application/json",
    "Content-Type": "application/json",
    "Origin": BASE,
    "Referer": DEFAULT_REFERER,
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

PHOTON_HEADERS = {
    **HEADERS_COMMON,
    "Accept": "*/*",
    "Referer": DEFAULT_REFERER,
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("crous_watch")

@dataclass
class City:
    name: str
    location: list
    matched_label: str = ""

def get_configured_cities() -> list[str]:
    cities_str = os.getenv("CITIES", "")
    if not cities_str:
        log.warning("CITIES env var empty or not set, falling back to Perpignan.")
        return ["Perpignan"]
    return [c.strip() for c in cities_str.split(",") if c.strip()]

def geocode_city(session: requests.Session, name: str) -> tuple[list, str] | None:
    params = {
        "q": name,
        "limit": 5,
        "lang": "fr",
        "osm_tag": ["place:city", "place:town", "place:village"],
    }
    resp = session.get(PHOTON_URL, params=params, headers=PHOTON_HEADERS, timeout=15)
    resp.raise_for_status()
    features = resp.json().get("features", [])

    best = None
    for f in features:
        props = f.get("properties", {})
        if props.get("osm_key") == "place" and props.get("osm_value") in ("city", "town", "village"):
            best = f
            break
            
    best = best or (features[0] if features else None)
    if not best:
        return None

    props = best["properties"]
    extent = props.get("extent")
    if not extent or len(extent) != 4:
        return None

    location = [
        {"lon": extent[0], "lat": extent[1]},
        {"lon": extent[2], "lat": extent[3]},
    ]
    label = f"{props.get('name')}, {props.get('state', '')}".strip(", ")
    return location, label

def resolve_cities(session: requests.Session, city_names: list[str]) -> list[City]:
    cities: list[City] = []
    for entry in city_names:
        parts = entry.split(":")
        name = parts[0]
        
        if len(parts) > 1:
            b = [float(x) for x in parts[1].split("_")]
            cities.append(City(
                name=name,
                location=[{"lon": b[0], "lat": b[1]}, {"lon": b[2], "lat": b[3]}],
                matched_label=f"{name} (manual bounds)",
            ))
            continue

        try:
            result = geocode_city(session, name)
        except requests.RequestException as exc:
            log.error("geocoding failed for %r: %s -- skipping this city", name, exc)
            continue

        if not result:
            log.error("could not resolve %r to a place -- skipping this city", name)
            continue

        location, label = result
        log.info("resolved %r -> %s %s", name, label, location)
        cities.append(City(name=name, location=location, matched_label=label))

    return cities

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("state file unreadable (%s), starting fresh", exc)
    return {"cities": {}, "last_success_ts": None, "poll_count": 0}

def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_FILE)

def new_session() -> requests.Session:
    s = requests.Session()
    adapter = requests.adapters.HTTPAdapter(
        max_retries=Retry(
            total=2,
            backoff_factor=0.5,
            status_forcelist=[502, 503, 504],
            allowed_methods=["GET", "POST"],
        )
    )
    s.mount("https://", adapter)
    s.headers.update(HEADERS_COMMON)
    prime_session(s)
    return s

def prime_session(session: requests.Session) -> None:
    try:
        session.get(DEFAULT_REFERER, timeout=15)
    except requests.RequestException as exc:
        log.warning("session priming failed (continuing anyway): %s", exc)

def fetch_total(session: requests.Session, city: City, _retried: bool = False) -> int:
    body = {
        "idTool": TOOL_ID,
        "need_aggregation": False,
        "page": 1,
        "pageSize": 1,
        "sector": None,
        "occupationModes": [],
        "location": city.location,
        "residence": None,
        "precision": 6,
        "equipment": [],
        "price": {"max": PRICE_MAX},
        "area": {"min": AREA_MIN},
        "adaptedPmr": False,
        "toolMechanism": "residual",
    }
    resp = session.post(API_URL, headers=API_HEADERS, json=body, timeout=15)

    if resp.status_code in (401, 403, 419) and not _retried:
        log.info("got HTTP %s for %s, re-priming session and retrying once", resp.status_code, city.name)
        prime_session(session)
        return fetch_total(session, city, _retried=True)

    resp.raise_for_status()
    total = resp.json().get("results", {}).get("total", {}).get("value")
    if total is None:
        raise ValueError(f"malformed response for {city.name}: no results.total.value")
    return total

def main() -> None:
    poll_interval = int(os.getenv("POLL_INTERVAL", "45"))
    poll_jitter = int(os.getenv("POLL_JITTER", "10"))

    session = new_session()
    city_names = get_configured_cities()
    cities = resolve_cities(session, city_names)
    
    if not cities:
        log.error("no cities resolved, nothing to watch -- check .env")
        return

    log.info("Watching %d cit%s: %s", len(cities), "y" if len(cities) == 1 else "ies", ", ".join(c.name for c in cities))
    log.info("Poll interval: %ss (+/- %ss jitter)", poll_interval, poll_jitter)

    state = load_state()
    state.setdefault("cities", {})
    for c in cities:
        state["cities"].setdefault(c.name, {"last_total": 0, "last_notified_total": 0})

    if os.getenv("NOTIFY_ON_FIRST_RUN", "false").lower() == "true":
        try:
            notify_all(
                title="Watch started", 
                message=f"Watching: {', '.join(c.name for c in cities)}", 
                urgent=False
            )
        except Exception as exc:
            log.error("startup notification failed: %s", exc)

    consecutive_failures = 0
    polls_since_refresh = 0

    while True:
        any_success = False

        for city in cities:
            try:
                total = fetch_total(session, city)
            except (requests.RequestException, ValueError) as exc:
                log.warning("fetch failed for %s: %s", city.name, exc)
                continue

            any_success = True
            city_state = state["cities"][city.name]
            prev_notified = city_state["last_notified_total"]

            if total > 0 and total != prev_notified:
                log.info("%s: %d logement(s) available (was %d)", city.name, total, prev_notified)
                word = "logement" if total == 1 else "logements"
                message = f"{total} {word} disponible{'s' if total > 1 else ''} à {city.name}"
                try:
                    notify_all(
                        title="📍 Logement disponible 📍", 
                        message=message, 
                        url=DEFAULT_REFERER, 
                        urgent=True
                    )
                except Exception as exc:
                    log.error("notify_all failed for %s: %s", city.name, exc)
                city_state["last_notified_total"] = total
            elif total == 0 and prev_notified != 0:
                log.info("%s: back to 0 listings", city.name)
                city_state["last_notified_total"] = 0
            else:
                log.info("%s: no change (%d listing(s))", city.name, total)

            city_state["last_total"] = total

        if any_success:
            consecutive_failures = 0
            state["last_success_ts"] = time.time()
            state["poll_count"] = state.get("poll_count", 0) + 1
            save_state(state)
        else:
            consecutive_failures += 1
            backoff = min(MAX_BACKOFF, poll_interval * (2 ** min(consecutive_failures, 6)))
            log.warning("all cities failed this cycle (%d in a row) -- backing off %ss", consecutive_failures, backoff)
            if consecutive_failures in (5, 15, 30):
                try:
                    notify_all(
                        title="⚠️ CROUS watcher degraded", 
                        message=f"{consecutive_failures} consecutive failed cycles", 
                        urgent=False
                    )
                except Exception:
                    pass
            time.sleep(backoff)
            continue

        polls_since_refresh += 1
        if polls_since_refresh >= SESSION_REFRESH_EVERY:
            log.info("Refreshing session (cookie hygiene)")
            session = new_session()
            polls_since_refresh = 0
            
        sleep_for = poll_interval + random.uniform(-poll_jitter, poll_jitter)
        time.sleep(max(5, sleep_for))

def inspect_city(name: str) -> None:
    session = new_session()
    result = geocode_city(session, name)
    if not result:
        print(f"Could not resolve {name!r}")
        return
        
    location, label = result
    print(f"Resolved: {label}")
    print(f"Location: {location}")
    city = City(name=name, location=location, matched_label=label)
    total = fetch_total(session, city)
    print(f"Current total listings: {total}")

if __name__ == "__main__":
    if "--inspect" in sys.argv:
        idx = sys.argv.index("--inspect")
        city_name = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else "Perpignan"
        inspect_city(city_name)
    else:
        try:
            main()
        except KeyboardInterrupt:
            log.info("Stopped by user")
