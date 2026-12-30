import os
import re
import json
import time
import html
import asyncio
from pathlib import Path
from urllib.parse import urljoin
from datetime import datetime, timezone, timedelta
import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from google import genai
from google.genai import types

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("KARAMA_TELEGRAM_CHAT_ID")
WATCHLIST_URL = "https://karama-deals-bot.jeenupious111.workers.dev/watchlist"
DEALS_FILE = BASE_DIR / "deals.json"
HISTORY_FILE = BASE_DIR / "price_history.json"

client = genai.Client(api_key=GEMINI_API_KEY)

# Add any future favorite snacks/brands here
FREQUENT_BUYS = [
    "Loacker Wafers",
    "Emirates Pofaki",
    "Mr Krisps Cheez Balls",
]

STORE_URLS = [
    ("LuLu Hypermarket", "https://3orod.net/ae/en/store/lulu-hypermarket/?town=dubai"),
    ("Nesto", "https://3orod.net/ae/en/store/nesto/?town=dubai"),
    ("Al Madina", "https://3orod.net/ae/en/store/al-madina/?town=dubai"),
    ("Day to Day", "https://3orod.net/ae/en/store/day-to-day/?town=dubai"),
    ("VIVA", "https://3orod.net/ae/en/store/viva/?town=dubai"),
    ("West Zone", "https://3orod.net/ae/en/store/west-zone/?town=dubai"),
    ("KM Trading", "https://3orod.net/ae/en/store/km-trading/?town=dubai"),
    ("Carrefour", "https://3orod.net/ae/en/store/carrefour/?town=dubai"),
    ("Al Maya", "https://3orod.net/ae/en/store/al-maya/?town=dubai"),
    ("Union Coop", "https://3orod.net/ae/en/store/union-coop/?town=dubai"),
    ("Sharaf DG", "https://3orod.net/ae/en/store/sharaf-dg/?town=dubai"),
    ("Al Adil", "https://3orod.net/ae/en/store/al-adil/?town=dubai"),
    ("WoWDeals Dubai", "https://www.wowdeals.me/ae/dubai"),
    ("Leaflet Store Dubai", "https://leafletstore.com/location/dubai/"),
    ("UAE Catalogues Dubai", "https://www.uaecatalogues.com/offers/dubai/"),
    ("WowDeals360 UAE", "https://wowdeals360.com/"),
]

AGGREGATOR_LABELS = {
    "WoWDeals Dubai",
    "Leaflet Store Dubai",
    "UAE Catalogues Dubai",
    "WowDeals360 UAE",
}

TARGET_KEYWORDS = [
    "lulu", "nesto", "madina", "day-to-day", "day to day",
    "viva", "west-zone", "west zone", "centro", "km-trading",
    "km trading", "carrefour", "al-maya", "al maya", "union-coop",
    "union coop", "sharaf-dg", "sharaf dg", "al-adil", "al adil", "jumbo"
]

FLYER_PATH_HINTS = ["/offer", "/offers", "/leaflet", "catalogue", "/uae/", "deals"]
SKIP_IMG_WORDS = ("logo", "icon", "avatar", "flag", "sprite", "facebook", "twitter", "whatsapp", "playstore", "appstore")

WATCHLIST_RULES = """
1. Eggs: Steal if <= 14.50 AED for 30 pcs (<= 0.48 AED/egg).
2. Chicken (Whole / Breast / Drumsticks): Steal if <= 10.50 AED/kg (whole) or <= 15.00 AED/kg (breast).
3. Milk (Fresh 2L or Powder 2.25kg): Steal if <= 10.00 AED for 2L fresh, or <= 34.00 AED for 2.25kg powder.
4. Vegetables (Onion, Potato, Tomato, Okra, Eggplant, Gourd, Carrot): Steal if <= 3.50 AED/kg.
5. Fish & Seafood (Prawns, King Fish, Salmon, Tuna, Mackerel, Rohu, Sheri): Steal if Prawns <= 22 AED/kg, King Fish <= 24 AED/kg, Salmon <= 42 AED/kg, other fresh fish <= 13 AED/kg.
6. Cashew Nuts: Steal if <= 35.00 AED/kg (<= 17.50 AED for 500g).
7. Dates (Khalas, Khudri, Sagai, Madjool): Steal if <= 10.00 AED/kg (Khalas) or <= 16.00 AED/kg (premium).
8. Pistachios (Pista): Steal if <= 44.00 AED/kg (<= 22.00 AED for 500g).
9. Electronics & Gadgets: Steal if >= 25% genuine discount on appliances, kitchen gadgets, TVs, or phones.
10. Snacks & Favorites (Loacker Wafers, Emirates Pofaki, Mr Krisps Cheez Balls): Steal if >= 20% off regular price or strong multipack value.
"""

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def normalize_item_key(item: dict) -> str:
    cat = str(item.get("category", "other")).lower().strip()
    name = re.sub(r"[^a-z0-9\s]", "", str(item.get("item", "")).lower())
    words = [w for w in name.split() if len(w) > 2][:4]
    return f"{cat}|{' '.join(words)}"


def update_price_history(items: list[dict], today_iso: str) -> list[dict]:
    history = {}
    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            history = {}

    cutoff = (datetime.strptime(today_iso, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")

    for k in list(history.keys()):
        history[k] = [e for e in history[k] if e.get("date", "") >= cutoff]
        if not history[k]:
            del history[k]

    for it in items:
        key = normalize_item_key(it)
        metric = float(it.get("unit_price_numeric") or it.get("offer_price") or 0)
        if metric <= 0:
            it["is_30d_low"] = False
            continue

        past_entries = [e for e in history.get(key, []) if e.get("date") != today_iso]
        if past_entries:
            prev_min = min(float(e["metric"]) for e in past_entries)
            if metric < prev_min:
                it["is_30d_low"] = True
                it["prev_30d_low"] = round(prev_min, 2)
            else:
                it["is_30d_low"] = False
        else:
            it["is_30d_low"] = False

        today_entries = [e for e in history.get(key, []) if e.get("date") == today_iso]
        if not today_entries:
            history.setdefault(key, []).append({
                "date": today_iso,
                "metric": round(metric, 2),
                "store": it.get("store", ""),
            })
        elif metric < float(today_entries[0]["metric"]):
            today_entries[0]["metric"] = round(metric, 2)
            today_entries[0]["store"] = it.get("store", "")

    HISTORY_FILE.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")
    return items


async def fetch_personal_watchlist(http: httpx.AsyncClient) -> list[dict]:
    try:
        resp = await http.get(WATCHLIST_URL, timeout=10)
        if resp.status_code == 200:
            return resp.json().get("rules", [])
    except Exception as exc:
        print(f"[WARN] Could not fetch personal watchlist: {exc}")
    return []


def apply_personal_watchlist(items: list[dict], rules: list[dict]) -> list[dict]:
    hits = []
    for it in items:
        it["is_watch_hit"] = False
        hay = f"{it.get('item', '')} {it.get('category', '')}".lower()
        offer = float(it.get("offer_price") or 0)
        unit_num = float(it.get("unit_price_numeric") or 0)

        for rule in rules:
            term = str(rule.get("item", "")).lower().strip()
            target = float(rule.get("max_price") or 0)
            if not term or target <= 0:
                continue
            if re.search(rf"\b{re.escape(term)}", hay):
                if (0 < offer <= target) or (0 < unit_num <= target):
                    it["is_watch_hit"] = True
                    it["watch_target"] = target
                    hits.append(it)
                    break
    return hits


def format_watch_hits_html(hits: list[dict]) -> str:
    if not hits:
        return ""
    lines = ["🎯 <b>PERSONAL PRICE ALERTS HIT!</b>"]
    for it in hits[:10]:
        name = html.escape(str(it.get("item", "")))
        pack = f" ({html.escape(str(it.get('pack_size')))})" if it.get("pack_size") else ""
        store = html.escape(str(it.get("store", "Store")))
        price = float(it.get("offer_price") or 0)
        unit = f", {html.escape(str(it.get('unit_price')))}" if it.get("unit_price") else ""
        target = float(it.get("watch_target") or 0)
        lines.append(f"• {name}{pack} @ {store} — <b>AED {price:.2f}</b> (target ≤ {target:.2f}{unit})")
    return "\n".join(lines) + "\n\n"


def fetch_online_frequent_buys(today_str: str) -> list[dict]:
    """Use Gemini + Google Search Grounding to fetch live UAE online prices for FREQUENT_BUYS."""
    if not FREQUENT_BUYS:
        return []

    products_str = ", ".join(FREQUENT_BUYS)
    prompt = f"""
    Today's date in Dubai, UAE is {today_str}.
    Search current UAE online grocery & e-commerce prices (in AED) for these exact products:
    {products_str}

    Check across: Carrefour UAE (carrefouruae.com), LuLu Hypermarket UAE (gcc.luluhypermarket.com), Amazon.ae, Noon / Noon Minutes, Union Coop, and Kibsons.
    Return ONLY a valid JSON object (no markdown fences, no commentary) with up to 12 verified current listings:
    {{
      "items": [
        {{
          "item": "Loacker Quadratini Napolitaner Wafers",
          "pack_size": "250 g",
          "store": "Carrefour Online",
          "category": "Snacks & Favorites",
          "offer_price": 14.95,
          "regular_price": 18.50,
          "unit_price": "AED 5.98/100g",
          "unit_price_numeric": 5.98,
          "valid_until": "Online Live",
          "is_steal": false,
          "image_url": "",
          "flyer_url": "https://www.carrefouruae.com/..."
        }}
      ]
    }}

    RULES:
    - Set `store` to the online retailer name (e.g., "Amazon.ae", "Carrefour Online", "LuLu Online", "Noon", "Union Coop Online").
    - Set `category` strictly to "Snacks & Favorites".
    - Only include listings where you found an actual current AED price.
    - Mark `"is_steal": true` only if discounted >= 20% off regular price.
    """
    for attempt in range(2):
        try:
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.1,
                ),
            )
            match = re.search(r"\{.*\}", resp.text or "", re.DOTALL)
            if match:
                data = json.loads(match.group(0))
                return data.get("items", [])
        except Exception as exc:
            print(f"[WARN] Online Frequent Buys attempt {attempt + 1} failed: {exc}")
            time.sleep(3)
    return []


async def discover_active_flyers(http: httpx.AsyncClient) -> list[dict]:
    found = []
    seen_urls = set()

    for store_label, page_url in STORE_URLS:
        store_count = 0
        max_per_source = 5 if store_label in AGGREGATOR_LABELS else 2
        try:
            resp = await http.get(page_url, headers=HEADERS, timeout=20)
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
                if store_count >= max_per_source:
                    break
                href = a["href"].strip()
                text = a.get_text(" ", strip=True)
                low = f"{href} {text}".lower()

                if "expired" in low or href.startswith("#") or href.startswith("javascript:"):
                    continue

                if any(k in low for k in TARGET_KEYWORDS) and any(h in href.lower() for h in FLYER_PATH_HINTS):
                    full_url = urljoin(page_url, href)
                    if full_url not in seen_urls and full_url != page_url:
                        seen_urls.add(full_url)
                        found.append({"store": store_label, "title": text[:80], "url": full_url})
                        store_count += 1
        except Exception as exc:
            print(f"[WARN] {store_label}: {exc}")
    return found


async def extract_flyer_content(http: httpx.AsyncClient, flyer: dict) -> dict:
    try:
        resp = await http.get(flyer["url"], headers=HEADERS, timeout=20)
        soup = BeautifulSoup(resp.text, "html.parser")

        header_txt = ""
        h1 = soup.find("h1")
        if h1:
            header_txt = h1.get_text(" ", strip=True)

        lines = []
        for tr in soup.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) >= 2 and "AED" in " ".join(cells):
                img = tr.find("img")
                img_url = img["src"] if img and img.get("src", "").startswith("http") else ""
                lines.append(f"{' | '.join(cells)} {f'[IMG: {img_url}]' if img_url else ''}")

        if not lines:
            for el in soup.find_all(["li", "div", "article"], limit=100):
                txt = el.get_text(" ", strip=True)
                if "AED" in txt and 12 < len(txt) < 220:
                    img = el.find("img")
                    img_url = img["src"] if img and img.get("src", "").startswith("http") else ""
                    lines.append(f"{txt} {f'[IMG: {img_url}]' if img_url else ''}")

        unique_lines = list(dict.fromkeys(lines))[:55]
        if len(unique_lines) >= 3:
            text_blob = (
                f"=== SOURCE: {flyer['store']} | FLYER: {header_txt or flyer['title']} ({flyer['url']}) ===\n"
                + "\n".join(unique_lines)
            )
            return {"mode": "text", "text": text_blob}

        img_urls = []
        for img in soup.find_all("img"):
            src = img.get("data-src") or img.get("data-lazy-src") or img.get("src") or ""
            if not src or src.startswith("data:"):
                continue
            full_img = urljoin(flyer["url"], src)
            low_img = full_img.lower()
            if any(w in low_img for w in SKIP_IMG_WORDS):
                continue
            if any(ext in low_img for ext in (".jpg", ".jpeg", ".png", ".webp")):
                if full_img not in img_urls:
                    img_urls.append(full_img)

        if img_urls:
            return {
                "mode": "vision",
                "store": flyer["store"],
                "title": header_txt or flyer["title"],
                "url": flyer["url"],
                "images": img_urls[:3],
            }
        return {"mode": "empty"}
    except Exception as exc:
        print(f"[WARN] Flyer failed {flyer['url']}: {exc}")
        return {"mode": "empty"}


def parse_batch_with_gemini(batch_blob: str, today_str: str) -> list[dict]:
    favs = ", ".join(FREQUENT_BUYS)
    prompt = f"""
    Today's date in Dubai is: {today_str}.
    You are a Dubai supermarket price-indexing engine for Al Karama, Dubai.

    STRICT EXPIRY RULE:
    - Check the flyer's valid dates / end date.
    - COMPLETELY DROP any flyer or item whose end date is BEFORE {today_str}.
    - Only keep items active on or after {today_str} (or with no end date listed that appear current).

    PRIORITY FREQUENT BUYS:
    - ALWAYS extract these items FIRST if they appear anywhere in the batch: {favs}.
    - Assign them to category `"Snacks & Favorites"`.

    EXTRACTION RULES:
    - Extract up to 60 grocery, fresh food, snacks, household, and electronics items from this batch.
    - Set `store` to the ACTUAL supermarket/retailer name (e.g., "Nesto", "LuLu Hypermarket", "VIVA", "Day to Day", "Al Madina", "Carrefour", "KM Trading", "West Zone", "Al Maya", "Union Coop", "Sharaf DG", "Al Adil", "Centro", "Jumbo"), NOT the aggregator name.
    - Assign each item to ONE of these exact categories:
      "Chicken", "Eggs", "Milk", "Fish & Seafood", "Vegetables", "Cashew, Dates & Pista", "Snacks & Favorites", "Electronics", "Pantry & Other"
    - Calculate `unit_price` (string like "AED 9.33/kg") AND `unit_price_numeric` (number in AED per kg, per L, or per 30-egg tray).
    - Mark `"is_steal": true` ONLY if the item meets these strict thresholds:
      {WATCHLIST_RULES}
    - Preserve exact `image_url` if `[IMG: ...]` is present, otherwise `""`.

    Return valid JSON:
    {{
      "items": [
        {{
          "item": "Sadia Whole Chicken",
          "pack_size": "1.5 kg",
          "store": "Nesto",
          "category": "Chicken",
          "offer_price": 13.99,
          "regular_price": 21.99,
          "unit_price": "AED 9.33/kg",
          "unit_price_numeric": 9.33,
          "valid_until": "Dec 31",
          "is_steal": true,
          "image_url": "https://...",
          "flyer_url": "https://..."
        }}
      ]
    }}

    SCRAPED BATCH:
    {batch_blob[:32000]}
    """
    for attempt in range(3):
        try:
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            data = json.loads(resp.text)
            return data.get("items", [])
        except Exception as exc:
            print(f"[WARN] Batch Gemini attempt {attempt + 1} failed: {exc}")
            time.sleep(5 * (attempt + 1))
    return []


async def parse_vision_flyer(http: httpx.AsyncClient, v_flyer: dict, today_str: str) -> list[dict]:
    parts = []
    for img_url in v_flyer["images"]:
        try:
            r = await http.get(img_url, headers=HEADERS, timeout=15)
            if r.status_code == 200 and len(r.content) > 25_000:
                ctype = r.headers.get("content-type", "image/jpeg").split(";")[0].strip()
                if ctype not in ("image/jpeg", "image/png", "image/webp"):
                    ctype = "image/jpeg"
                parts.append(types.Part.from_bytes(data=r.content, mime_type=ctype))
        except Exception:
            continue

    if not parts:
        return []

    favs = ", ".join(FREQUENT_BUYS)
    prompt = f"""
    Today's date in Dubai is: {today_str}.
    You are reading a Dubai supermarket flyer image for {v_flyer['store']} ({v_flyer['title']}).
    Flyer URL: {v_flyer['url']}

    STRICT EXPIRY RULE:
    - If the flyer clearly shows an end date BEFORE {today_str}, return {{"items": []}}.

    EXTRACTION RULES:
    - ALWAYS prioritize these frequent buys if visible: {favs} (category: "Snacks & Favorites").
    - Read up to 25 clearly visible grocery, fresh food, snacks, or electronics deals from these flyer images.
    - Set `store` to the ACTUAL supermarket name visible on the flyer (or "{v_flyer['store']}").
    - Set `flyer_url` to "{v_flyer['url']}" and `image_url` to "".
    - Assign each item to ONE of these categories:
      "Chicken", "Eggs", "Milk", "Fish & Seafood", "Vegetables", "Cashew, Dates & Pista", "Snacks & Favorites", "Electronics", "Pantry & Other"
    - Calculate `unit_price` (e.g., "AED 9.33/kg") and `unit_price_numeric` (number).
    - Mark `"is_steal": true` ONLY if it meets:
      {WATCHLIST_RULES}

    Return valid JSON:
    {{
      "items": [
        {{
          "item": "Product Name",
          "pack_size": "1 kg",
          "store": "Day to Day",
          "category": "Vegetables",
          "offer_price": 3.50,
          "regular_price": 5.00,
          "unit_price": "AED 3.50/kg",
          "unit_price_numeric": 3.50,
          "valid_until": "Dec 31",
          "is_steal": true,
          "image_url": "",
          "flyer_url": "{v_flyer['url']}"
        }}
      ]
    }}
    """
    for attempt in range(2):
        try:
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=[prompt, *parts],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            data = json.loads(resp.text)
            return data.get("items", [])
        except Exception as exc:
            print(f"[WARN] Vision attempt {attempt + 1} failed for {v_flyer['store']}: {exc}")
            time.sleep(4)
    return []


def discount_pct(item: dict) -> float:
    offer = float(item.get("offer_price") or 0)
    reg = float(item.get("regular_price") or 0)
    if reg > offer > 0:
        return (reg - offer) / reg
    return 0.0


def build_telegram_digest(steal_items: list[dict], today_str: str) -> str:
    if not steal_items:
        return ""

    grocery_steals = [
        it for it in steal_items
        if str(it.get("category", "")).lower() != "electronics"
    ]
    electronics_steals = [
        it for it in steal_items
        if str(it.get("category", "")).lower() == "electronics"
    ]
    electronics_steals.sort(key=discount_pct, reverse=True)
    capped_steals = grocery_steals[:30] + electronics_steals[:5]

    prompt = f"""
    Today is {today_str}. Write a concise, clean Telegram HTML alert for a couple in Al Karama, Dubai based ONLY on these verified active steal deals:

    {json.dumps(capped_steals, ensure_ascii=False)}

    STRICT RULES:
    - Group items under these headers ONLY IF that category has at least 1 item (OMIT any empty category completely):
      🥚 <b>Eggs, Chicken &amp; Milk</b>
      🐟 <b>Fish &amp; Seafood</b>
      🥦 <b>Vegetables</b>
      🥜 <b>Cashew, Dates &amp; Pista</b>
      🍿 <b>Snacks &amp; Favorites</b>
      🔌 <b>Top 5 Electronics &amp; Gadgets</b>
    - Format each bullet cleanly: • Item (Pack) @ Store — <b>AED X.XX</b> (Unit price, valid date). If `"is_30d_low": true`, append `📉 30-DAY LOW`.
    - Escape any & as &amp; in HTML. Do NOT use <br> or unsupported tags.
    - End with a 2-line <b>Best Karama Route</b> telling them which 1–2 stores give the biggest savings right now.
    - Max 3000 characters. Return ONLY the HTML text (no markdown code fences).
    """
    for attempt in range(3):
        try:
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.1),
            )
            return resp.text.strip()
        except Exception as exc:
            print(f"[WARN] Digest Gemini attempt {attempt + 1} failed: {exc}")
            time.sleep(4 * (attempt + 1))
    return ""


async def send_telegram_alert(http: httpx.AsyncClient, html_body: str):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID or not html_body.strip():
        print("Skipping Telegram alert (no active steals/hits or missing credentials).")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    html_text = html_body + "\n\n🔍 <a href='https://jeenupious.github.io/karama-deals/'>Search all Karama prices live</a>"

    resp = await http.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": html_text[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    print("Telegram status:", resp.status_code)

    if resp.status_code == 400:
        print("Telegram 400 detail:", resp.text)
        plain_text = BeautifulSoup(html_text, "html.parser").get_text()
        resp2 = await http.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "text": plain_text[:4000],
                "disable_web_page_preview": True,
            },
        )
        print("Telegram fallback status:", resp2.status_code, resp2.text if resp2.status_code != 200 else "")


async def main():
    dubai_tz = timezone(timedelta(hours=4))
    now = datetime.now(dubai_tz)
    now_str = now.strftime("%d %b %Y, %I:%M %p GST")
    today_str = now.strftime("%d %b %Y")
    today_iso = now.strftime("%Y-%m-%d")
    print(f"[{now_str}] Scanning 5 UAE flyer platforms + Vision Mode + Online Frequent Buys...")

    async with httpx.AsyncClient(follow_redirects=True) as http:
        flyers, watch_rules = await asyncio.gather(
            discover_active_flyers(http),
            fetch_personal_watchlist(http),
        )
        print(f"Found {len(flyers)} flyer pages. Loaded {len(watch_rules)} personal /watch alerts.")

        all_items = []
        if flyers:
            extracted = await asyncio.gather(*(extract_flyer_content(http, f) for f in flyers))
            text_pages = [e["text"] for e in extracted if e.get("mode") == "text"]
            vision_flyers = [e for e in extracted if e.get("mode") == "vision"][:4]
            print(f"Extracted {len(text_pages)} text flyers and {len(vision_flyers)} image-only flyers for Vision.")

            batch_size = 4
            for i in range(0, len(text_pages), batch_size):
                batch_blob = "\n\n".join(text_pages[i:i + batch_size])
                batch_items = parse_batch_with_gemini(batch_blob, today_str)
                all_items.extend(batch_items)
                print(f"Text batch {i // batch_size + 1}: +{len(batch_items)} active items")

            for vf in vision_flyers:
                v_items = await parse_vision_flyer(http, vf, today_str)
                all_items.extend(v_items)
                print(f"Vision ({vf['store']}): +{len(v_items)} active items")

        # Online Frequent Buys (Amazon.ae, Carrefour Online, LuLu Online, Noon, etc.)
        online_items = fetch_online_frequent_buys(today_str)
        all_items.extend(online_items)
        print(f"Online Frequent Buys: +{len(online_items)} live listings")

        deduped = []
        seen_keys = set()
        for it in all_items:
            key = (
                str(it.get("store", "")).lower().strip(),
                str(it.get("item", "")).lower().strip(),
                it.get("offer_price"),
            )
            if key not in seen_keys and it.get("item") and it.get("offer_price"):
                seen_keys.add(key)
                deduped.append(it)

        deduped = update_price_history(deduped, today_iso)
        watch_hits = apply_personal_watchlist(deduped, watch_rules)
        print(f"Tagged {sum(1 for it in deduped if it.get('is_30d_low'))} 30-day lows and {len(watch_hits)} personal /watch hits.")

        payload = {
            "updated_at": now_str,
            "total_items": len(deduped),
            "items": deduped,
        }
        DEALS_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved {payload['total_items']} active items to deals.json")

        steals = [it for it in deduped if it.get("is_steal") or it.get("is_30d_low")]
        digest_html = build_telegram_digest(steals, today_str)
        final_html = format_watch_hits_html(watch_hits) + digest_html
        await send_telegram_alert(http, final_html)
        print("Done!")


if __name__ == "__main__":
    asyncio.run(main())
