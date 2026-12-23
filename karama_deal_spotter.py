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

# Your selected Karama & nearby supermarkets + electronics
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
    found = []
    for store_label, page_url in STORE_URLS:
        try:
            resp = await http.get(page_url, headers=HEADERS, timeout=20)
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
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

                    if full_url not in [x["url"] for x in found]:
                        found.append({"store": store_label, "title": text[:80], "url": full_url})
        except Exception as exc:
            print(f"[WARN] {store_label}: {exc}")
    return found[:20]


async def extract_flyer_text(http: httpx.AsyncClient, flyer: dict) -> str:
    try:
        resp = await http.get(flyer["url"], headers=HEADERS, timeout=20)
        soup = BeautifulSoup(resp.text, "html.parser")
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

        unique_lines = list(dict.fromkeys(lines))[:65]
        if not unique_lines:
            return ""
        return f"=== {flyer['store']} | {flyer['title']} ({flyer['url']}) ===\n" + "\n".join(unique_lines)
    except Exception as exc:
        print(f"[WARN] Flyer failed {flyer['url']}: {exc}")
        return ""


def parse_and_compare_with_gemini(scraped_blob: str) -> dict:
    prompt = f"""
    You are a Dubai supermarket price-indexing and deal-comparison engine for Al Karama, Dubai.
    From the scraped flyers below, do TWO things:

    1. BUILD SEARCHABLE CATALOG (`all_items`):
       Extract as many grocery, fresh food, household, and electronics items as possible (up to 120 items) with clean structured fields so a user can search any keyword (like "chicken", "eggs", "milk", "rice", "prawns", "cashew") and compare prices across supermarkets.
       - Normalize pack sizes into a clear `unit_price` string when possible (e.g., "AED 9.33/kg", "AED 0.49/egg").
       - Mark `"is_steal": true` ONLY if the item meets these strict weekly watchlist thresholds:
         {WATCHLIST_RULES}

    2. BUILD WEEKLY TELEGRAM DIGEST (`telegram_html`):
       Summarize ONLY the `"is_steal": true` winners grouped under:
       🥚 <b>Eggs, Chicken &amp; Milk</b>
       🐟 <b>Fish &amp; Seafood</b>
       🥦 <b>Vegetables</b>
       🥜 <b>Cashew, Dates &amp; Pista</b>
       🔌 <b>Electronics &amp; Gadgets Steals</b>
       End with a 2-line <b>Best Karama Route</b> recommendation.

    Return valid JSON with this exact schema:
    {{
      "all_items": [
        {{
          "item": "Sadia Whole Chicken",
          "pack_size": "1.5 kg",
          "store": "Nesto",
          "category": "Chicken",
          "offer_price": 13.99,
          "regular_price": 21.99,
          "unit_price": "AED 9.33/kg",
          "valid_until": "Dec 25",
          "is_steal": true,
          "image_url": "https://...",
          "flyer_url": "https://..."
        }}
      ],
      "has_steals": true,
      "telegram_html": "HTML message for Telegram (max 3500 chars)"
    }}

    SCRAPED DATA:
    {scraped_blob[:35000]}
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
            return json.loads(resp.text)
        except Exception as exc:
            print(f"[WARN] Gemini attempt {attempt + 1} failed: {exc}")
            time.sleep(5 * (attempt + 1))
    return {"all_items": [], "has_steals": False, "telegram_html": ""}


async def send_telegram_alert(http: httpx.AsyncClient, data: dict):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID or not data.get("has_steals"):
        print("Skipping Telegram alert (no steals or missing credentials).")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    html_text = data["telegram_html"] + "\n\n🔍 <a href='https://jeenupious.github.io/karama-deals/'>Search all Karama prices live</a>"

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

    # Fallback to plain text if Telegram rejects HTML formatting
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
    now_str = datetime.now(dubai_tz).strftime("%d %b %Y, %I:%M %p GST")
    print(f"[{now_str}] Scanning Karama supermarkets...")

    async with httpx.AsyncClient(follow_redirects=True) as http:
        flyers = await discover_active_flyers(http)
        print(f"Found {len(flyers)} active flyers.")
        if not flyers:
            return

        pages = await asyncio.gather(*(extract_flyer_text(http, f) for f in flyers))
        combined = "\n\n".join(p for p in pages if p)
        if not combined.strip():
            print("No price text extracted.")
            return

        result = parse_and_compare_with_gemini(combined)

        # Save searchable database for GitHub Pages
        payload = {
            "updated_at": now_str,
            "total_items": len(result.get("all_items", [])),
            "items": result.get("all_items", []),
        }
        DEALS_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved {payload['total_items']} items to deals.json")

        await send_telegram_alert(http, result)
        print("Done!")


if __name__ == "__main__":
    asyncio.run(main())
