import os
import json
import time
import asyncio
from pathlib import Path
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
DEALS_FILE = BASE_DIR / "deals.json"

client = genai.Client(api_key=GEMINI_API_KEY)

# All 11 target stores around Al Karama / BurJuman + WoWDeals Dubai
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
    ("WoWDeals Dubai", "https://www.wowdeals.me/ae/dubai"),
]

TARGET_KEYWORDS = [
    "lulu", "nesto", "madina", "day-to-day", "day to day",
    "viva", "west-zone", "west zone", "centro", "km-trading",
    "km trading", "carrefour", "al-maya", "union-coop", "sharaf-dg"
]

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
"""

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


async def discover_active_flyers(http: httpx.AsyncClient) -> list[dict]:
    """Grab up to 2 newest flyer links per store so every store gets fair coverage."""
    found = []
    seen_urls = set()

    for store_label, page_url in STORE_URLS:
        store_count = 0
        max_per_store = 4 if store_label == "WoWDeals Dubai" else 2
        try:
            resp = await http.get(page_url, headers=HEADERS, timeout=20)
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
                if store_count >= max_per_store:
                    break
                href = a["href"]
                text = a.get_text(" ", strip=True)
                low = f"{href} {text}".lower()
                if any(k in low for k in TARGET_KEYWORDS) and (
                    "/offer" in href.lower() or "catalogue" in href.lower() or "offers" in href.lower()
                ):
                    if href.startswith("http"):
                        full_url = href
                    elif "wowdeals.me" in page_url:
                        full_url = f"https://www.wowdeals.me{href}"
                    else:
                        full_url = f"https://3orod.net{href}"

                    if full_url not in seen_urls:
                        seen_urls.add(full_url)
                        found.append({"store": store_label, "title": text[:80], "url": full_url})
                        store_count += 1
        except Exception as exc:
            print(f"[WARN] {store_label}: {exc}")
    return found


async def extract_flyer_text(http: httpx.AsyncClient, flyer: dict) -> str:
    try:
        resp = await http.get(flyer["url"], headers=HEADERS, timeout=20)
        soup = BeautifulSoup(resp.text, "html.parser")

        # Grab page title / date header if present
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
        if not unique_lines:
            return ""
        return (
            f"=== STORE: {flyer['store']} | FLYER: {header_txt or flyer['title']} ({flyer['url']}) ===\n"
            + "\n".join(unique_lines)
        )
    except Exception as exc:
        print(f"[WARN] Flyer failed {flyer['url']}: {exc}")
        return ""


def parse_batch_with_gemini(batch_blob: str, today_str: str) -> list[dict]:
    """Extract active, non-expired items from a batch of 3-4 stores."""
    prompt = f"""
    Today's date in Dubai is: {today_str}.
    You are a Dubai supermarket price-indexing engine for Al Karama, Dubai.

    STRICT EXPIRY RULE:
    - Check the flyer's valid dates / end date.
    - COMPLETELY DROP any flyer or item whose end date is BEFORE {today_str}.
    - Only keep items that are active on or after {today_str} (or have no end date listed and appear current).

    EXTRACTION RULES:
    - Extract up to 60 grocery, fresh food, household, and electronics items from this batch.
    - Assign each item to ONE of these exact categories:
      "Chicken", "Eggs", "Milk", "Fish & Seafood", "Vegetables", "Cashew, Dates & Pista", "Electronics", "Pantry & Other"
    - Calculate `unit_price` (string like "AED 9.33/kg" or "AED 0.43/egg") AND `unit_price_numeric` (number in AED per kg, per L, or per 30-egg tray so items can be sorted fairly by unit cost).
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
          "valid_until": "Dec 27",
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


def build_telegram_digest(steal_items: list[dict], today_str: str) -> str:
    """Create a clean, punchy Telegram digest omitting any empty categories."""
    if not steal_items:
        return ""

    prompt = f"""
    Today is {today_str}. Write a concise, clean Telegram HTML alert for a couple in Al Karama, Dubai based ONLY on these verified active steal deals:

    {json.dumps(steal_items[:40], ensure_ascii=False)}

    STRICT RULES:
    - Group items under these headers ONLY IF that category has at least 1 item (OMIT any empty category completely):
      🥚 <b>Eggs, Chicken &amp; Milk</b>
      🐟 <b>Fish &amp; Seafood</b>
      🥦 <b>Vegetables</b>
      🥜 <b>Cashew, Dates &amp; Pista</b>
      🔌 <b>Electronics &amp; Gadgets</b>
    - Format each bullet cleanly: • Item (Pack) @ Store — <b>AED X.XX</b> (Unit price, valid date)
    - Escape any & as &amp; in HTML. Do NOT use <br> or unsupported tags.
    - End with a 2-line <b>Best Karama Route</b> telling them which 1–2 stores give the biggest savings right now.
    - Max 3200 characters. Return ONLY the HTML text (no markdown code fences).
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
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID or not html_body:
        print("Skipping Telegram alert (no active steals or missing credentials).")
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
    print(f"[{now_str}] Scanning all 11 Karama supermarkets...")

    async with httpx.AsyncClient(follow_redirects=True) as http:
        flyers = await discover_active_flyers(http)
        print(f"Found {len(flyers)} flyer pages across stores.")
        if not flyers:
            return

        pages = await asyncio.gather(*(extract_flyer_text(http, f) for f in flyers))
        valid_pages = [p for p in pages if p]
        print(f"Extracted price tables from {len(valid_pages)} flyers.")

        # Process in batches of 4 flyers so no store gets truncated
        all_items = []
        batch_size = 4
        for i in range(0, len(valid_pages), batch_size):
            batch_blob = "\n\n".join(valid_pages[i:i + batch_size])
            batch_items = parse_batch_with_gemini(batch_blob, today_str)
            all_items.extend(batch_items)
            print(f"Batch {i // batch_size + 1}: +{len(batch_items)} active items")

        # Deduplicate by (store, item, offer_price)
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

        payload = {
            "updated_at": now_str,
            "total_items": len(deduped),
            "items": deduped,
        }
        DEALS_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved {payload['total_items']} active items to deals.json")

        steals = [it for it in deduped if it.get("is_steal")]
        print(f"Verified steals: {len(steals)}")
        digest_html = build_telegram_digest(steals, today_str)
        await send_telegram_alert(http, digest_html)
        print("Done!")


if __name__ == "__main__":
    asyncio.run(main())
