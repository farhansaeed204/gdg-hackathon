"""UseFirst for food businesses: an end-of-shift surplus planner for restaurants,
cafes, caterers, hotel buffets and campus kitchens.

AI names the food. Plain, tested rules decide what to serve, donate, freeze or bin.
"""
import json
import os
import re
from typing import Any

from flask import Flask, jsonify, request, send_from_directory

import agents

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - optional if running without google-genai
    genai = None
    types = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB request limit

MAX_PHOTO_BYTES = 4 * 1024 * 1024  # 4 MB
MAX_ITEMS = 40
MAX_NAME_LEN = 60
MAX_TEXT_LEN = 2000
MAX_QTY = 1000

VALID_CATEGORIES = {
    "cooked_food": "Cooked dish",
    "cut_fruit": "Cut fruit / salad",
    "dairy_eggs": "Dairy & eggs",
    "raw_meat": "Raw meat / fish",
    "bread_baked": "Bread / baked",
    "packaged_dry": "Packaged / dry",
    "other": "Other",
}

VALID_STORAGE = {
    "fridge": "Chiller (5 °C or below)",
    "hot_hold": "Hot holding (60 °C or above)",
    "room": "Room temp / on the pass",
    "freezer": "Freezer",
}

VALID_DATE_STATUS = {
    "no_date": "Made in-house / no date",
    "valid": "Date not passed",
    "best_before_passed": "Best-before passed",
    "use_by_passed": "Use-by passed",
}

VALID_UNITS = {"kg": "kg", "portions": "portions", "pieces": "pieces"}

# Meals per unit, used only for the "meals that can still be saved" estimate.
MEALS_PER_UNIT = {"kg": 2.5, "portions": 1.0, "pieces": 0.5}  # 1 meal is about 400 g
KG_PER_MEAL = 0.4  # turns portions and pieces into an estimated weight

# Cautious demo chiller limits in hours. Check against the FDA Food Code,
# USDA FoodKeeper and Sindh Food Authority guidance before real use.
DEMO_FRIDGE_LIMIT_HOURS = {
    "cooked_food": 72.0,   # 3 days
    "cut_fruit": 72.0,     # 3 days
    "raw_meat": 48.0,      # 2 days
    "dairy_eggs": 120.0,   # 5 days
    "bread_baked": 120.0,  # 5 days
    "packaged_dry": 168.0, # 7 days
    "other": 72.0,         # 3 days
}
HOT_HOLD_LIMIT_HOURS = 4.0
PERISHABLE = {"cooked_food", "cut_fruit", "dairy_eggs", "raw_meat"}

SAFETY_NOTE = (
    "Guidance only: UseFirst never claims food is safe. It uses holding place, time "
    "and package dates, not photos. Follow your food safety plan and local food "
    "authority rules. When in doubt, do not serve or donate."
)

KEYWORD_RULES = [
    ("raw_meat", [
        "raw chicken", "raw meat", "raw beef", "raw mutton", "raw fish", "marinated",
        "mince", "keema", "chicken breast", "steak", "prawn", "shrimp", "fish fillet",
    ]),
    ("cooked_food", [
        "cooked", "leftover", "biryani", "curry", "karahi", "dal", "daal", "gravy",
        "nihari", "haleem", "pulao", "rice", "pasta", "noodle", "soup", "handi",
        "stew", "sabzi", "roast", "lasagna", "pizza", "khichdi", "korma", "qorma",
        "tikka", "kebab", "kabab", "aloo", "chana", "fried",
    ]),
    ("cut_fruit", [
        "cut fruit", "melon", "mango", "papaya", "salad", "coleslaw", "chopped",
        "banana", "pineapple", "berries", "grapes", "fruit", "cut veg", "guava",
    ]),
    ("dairy_eggs", [
        "milk", "yogurt", "yoghurt", "dahi", "raita", "cheese", "paneer", "kheer",
        "butter", "cream", "egg", "lassi", "custard", "mayo", "dessert",
    ]),
    ("bread_baked", [
        "bread", "roti", "naan", "paratha", "chapati", "bun", "cake", "muffin",
        "pastry", "croissant", "bagel", "toast", "rusk", "sheermal", "taftan",
    ]),
    ("packaged_dry", [
        "canned", "tin", "biscuit", "cracker", "chips", "cereal", "jam",
        "sauce", "ketchup", "oats", "snack", "bottled", "packet",
    ]),
]

# Optional cloud sync with Supabase (set SUPABASE_URL="" to turn it off). The publishable key is public by design; Row Level
# Security in supabase/schema.sql keeps each kitchen's data private to its login.
DEFAULT_SUPABASE_URL = "https://ikblqzukxmsvyrktfeni.supabase.co"
DEFAULT_SUPABASE_KEY = "sb_publishable_8S1QPf2KYaI1PdXd6WUp4Q_1xn0IWHz"  # publishable key: safe to share
SUPABASE_URL = os.environ.get("SUPABASE_URL", DEFAULT_SUPABASE_URL).strip().rstrip("/")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY", DEFAULT_SUPABASE_KEY).strip()
if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?", SUPABASE_URL) or not re.fullmatch(r"[A-Za-z0-9._-]{20,}", SUPABASE_ANON_KEY):
    SUPABASE_URL = SUPABASE_ANON_KEY = ""

QTY_PATTERN = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(kgs?|kilos?|portions?|plates?|pcs|pieces?)?\b\s*(?:of\s+)?(.*)$",
    re.IGNORECASE,
)


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-XSS-Protection"] = "0"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; "
        f"connect-src 'self'{(' ' + SUPABASE_URL) if SUPABASE_URL else ''}; "
        "manifest-src 'self'; "
        "worker-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-src https://www.google.com; frame-ancestors 'none'"
    )
    return response


def sanitize_name(raw_name: Any) -> str:
    text = str(raw_name or "").strip()
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_NAME_LEN]


def clamp_number(value: Any, min_val: float, max_val: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN check
        return default
    return max(min_val, min(max_val, num))


def detect_image_mime(data: bytes) -> str | None:
    if len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def classify_keyword(name: str) -> str:
    lowered = f" {name.lower()} "
    for category, keywords in KEYWORD_RULES:
        for kw in keywords:
            if kw in lowered:
                return category
    return "other"


def normalize_unit(raw: str | None, category: str) -> str:
    raw = (raw or "").lower()
    if raw.startswith("k"):
        return "kg"
    if raw.startswith("por") or raw.startswith("plate"):
        return "portions"
    if raw.startswith("p"):
        return "pieces"
    return "pieces" if category == "bread_baked" else "kg"


def keyword_parse(text: str) -> list[dict[str, Any]]:
    """Split a typed stock list like '5 kg biryani, 40 naan, 12 portions daal'."""
    cleaned = text[:MAX_TEXT_LEN]
    parts = re.split(r"[,;\n]+|\band\b", cleaned, flags=re.IGNORECASE)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for part in parts:
        part = part.strip()
        if not part:
            continue
        qty, unit_raw, rest = 1.0, None, part
        match = QTY_PATTERN.match(part)
        if match and match.group(3).strip():
            qty = clamp_number(match.group(1), 0, MAX_QTY, 1)
            unit_raw = match.group(2)
            rest = match.group(3)
        name = sanitize_name(rest)
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        category = classify_keyword(name)
        items.append({
            "name": name,
            "category": category,
            "qty": qty,
            "unit": normalize_unit(unit_raw, category),
        })
        if len(items) >= MAX_ITEMS:
            break
    return items


def validate_ai_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for entry in raw_items[:MAX_ITEMS]:
        if not isinstance(entry, dict):
            continue
        name = sanitize_name(entry.get("name"))
        if not name:
            continue
        category = str(entry.get("category", "other")).strip()
        if category not in VALID_CATEGORIES:
            category = "other"
        unit = str(entry.get("unit", "")).strip().lower()
        if unit not in VALID_UNITS:
            unit = normalize_unit(unit, category)
        items.append({
            "name": name,
            "category": category,
            "qty": round(clamp_number(entry.get("qty", 1), 0, MAX_QTY, 1), 2),
            "unit": unit,
        })
    return items


def ai_configured() -> bool:
    if genai is None or types is None:
        return False
    use_vertex = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").lower() == "true"
    has_api_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    return use_vertex or has_api_key


_client = None


def gemini_client():
    """One shared Gemini client with a hard timeout, so a slow network never stalls the demo."""
    global _client
    if _client is None:
        timeout_ms = int(clamp_number(os.environ.get("GEMINI_TIMEOUT_MS", 12000), 2000, 60000, 12000))
        _client = genai.Client(http_options=types.HttpOptions(timeout=timeout_ms))
    return _client


def gemini_json(contents: list[Any], temperature: float) -> Any:
    response = gemini_client().models.generate_content(
        model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
        contents=contents,
        config=types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=1500,
            response_mime_type="application/json",
        ),
    )
    return json.loads((response.text or "").strip())


def ai_parse(text: str, image_bytes: bytes | None, image_mime: str | None) -> tuple[list[dict[str, Any]] | None, str]:
    if not ai_configured():
        return None, "AI not configured; used the built-in word list."

    prompt = (
        "You read stock lists, prep sheets, whiteboards and photos from a restaurant kitchen. "
        "List each food item. Do NOT judge safety or freshness. For each item give: name (short), "
        "category from [cooked_food, cut_fruit, dairy_eggs, raw_meat, bread_baked, packaged_dry, other], "
        "qty (a number; estimate if not written) and unit from [kg, portions, pieces]. "
        'Return ONLY a JSON array: [{"name": "...", "category": "...", "qty": 1, "unit": "kg"}].'
    )
    contents: list[Any] = [prompt]
    if text:
        contents.append(f"Kitchen list: {text[:MAX_TEXT_LEN]}")
    if image_bytes and image_mime:
        contents.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

    try:
        validated = validate_ai_items(gemini_json(contents, 0.1))
        if not validated:
            return None, "AI returned no recognisable items; used the built-in word list."
        return validated, "Gemini read the items. Check quantities and times before planning."
    except Exception:
        return None, "AI unavailable; used the built-in word list."


def kg_for(qty: float, unit: str) -> float:
    """Estimated weight of an item, so kg, portions and pieces can be added up."""
    return round(qty * MEALS_PER_UNIT.get(unit, 1.0) * KG_PER_MEAL, 2)


def meals_for(qty: float, unit: str) -> int:
    return int(round(qty * MEALS_PER_UNIT.get(unit, 1.0)))


def evaluate_item(item: dict[str, Any], hot_kitchen: bool) -> dict[str, Any]:
    """Apply plain, deterministic kitchen rules (cautious demo values)."""
    name = sanitize_name(item.get("name")) or "Unnamed item"
    category = str(item.get("category", "other"))
    if category not in VALID_CATEGORIES:
        category = "other"
    storage = str(item.get("storage", "fridge"))
    if storage not in VALID_STORAGE:
        storage = "fridge"
    date_status = str(item.get("date_status", "no_date"))
    if date_status not in VALID_DATE_STATUS:
        date_status = "no_date"
    unit = str(item.get("unit", "kg"))
    if unit not in VALID_UNITS:
        unit = "kg"

    hours = clamp_number(item.get("hours_elapsed", 0), 0.0, 2400.0, 0.0)
    looks_off = bool(item.get("looks_off", False))
    qty = clamp_number(item.get("qty", 1), 0, MAX_QTY, 1)

    room_limit = 1.0 if hot_kitchen else 2.0
    fridge_limit = DEMO_FRIDGE_LIMIT_HOURS[category]
    perishable = category in PERISHABLE

    def result(urgency, action, priority, reason, usable, hours_left=None):
        return {
            "name": name, "category": category, "category_label": VALID_CATEGORIES[category],
            "storage": storage, "storage_label": VALID_STORAGE[storage],
            "date_label": VALID_DATE_STATUS[date_status], "hours_elapsed": hours,
            "qty": qty, "unit": unit, "kg": kg_for(qty, unit),
            "meals": meals_for(qty, unit) if usable else 0,
            "action": action, "urgency": urgency, "priority": priority, "reason": reason,
            "counts_toward_meals": usable,
            "hours_left": None if hours_left is None else round(max(0.0, hours_left), 2),
        }

    if looks_off:
        return result("discard", "Do not serve or donate", 1, "Looks or smells off. When in doubt, throw it out.", False)
    if date_status == "use_by_passed":
        return result("discard", "Do not serve or donate", 1, "Use-by date has passed.", False)
    if storage == "room" and perishable and hours > room_limit:
        label = "1 hour (hot kitchen)" if hot_kitchen else "2 hours"
        return result("discard", "Do not serve or donate", 1, f"At room temperature over {label}.", False)
    if storage == "hot_hold" and hours > HOT_HOLD_LIMIT_HOURS:
        return result("discard", "Do not serve or donate", 1, "In hot holding over 4 hours (cautious limit).", False)
    if storage == "fridge" and hours > fridge_limit:
        days = int(fridge_limit // 24)
        return result("discard", "Do not serve or donate", 1, f"In the chiller over {days} days (cautious limit).", False)
    if storage == "freezer":
        return result("freeze", "Keep frozen", 6, "Frozen. Label with the date and use first-in, first-out.", True)
    if date_status == "best_before_passed":
        return result("check", "Check the label first", 3,
                      "Best-before date passed. Check quality before use; if unsure, bin it.", False)
    if storage == "hot_hold":
        return result("use_now", "Serve now", 2,
                      "In hot holding. Serve it this service; if not served in time, do not donate.", True,
                      HOT_HOLD_LIMIT_HOURS - hours)
    if category == "bread_baked":
        return result("share", "Donate today or freeze", 5, "Bread keeps best when donated the same day or frozen.", True)
    if storage == "room" and perishable:
        return result("use_now", "Serve now or chill", 2,
                      "Still inside the room-temperature limit. Serve now or move it to the chiller.", True,
                      room_limit - hours)
    if storage == "fridge" and hours >= fridge_limit * 0.65:
        return result("use_now", "Use today", 2,
                      "Close to its chiller limit. Make it today's special or the staff meal.", True,
                      fridge_limit - hours)
    return result("use_soon", "Use next service", 4,
                  "Within its chiller limit. Plan it into the next service, or donate it fresh.", True,
                  fridge_limit - hours if storage == "fridge" else None)


FALLBACK_IDEAS = {
    "cooked_food": ("Biryani or pulao special", "Reheat to steaming hot all the way through and sell as a lunch special."),
    "cut_fruit": ("Fruit chaat cups", "Sell as a side or dessert today; keep chilled until served."),
    "dairy_eggs": ("Raita or egg paratha roll", "Use dahi for raita with every main; cook eggs fully for rolls."),
    "raw_meat": ("Karahi or tikka of the day", "Cook it fully today and feature it on the board."),
    "bread_baked": ("Bread pakora or naan pizza", "Turn day-old bread into a snack special or staff meal."),
    "packaged_dry": ("Staff snack tray", "Use opened packs first, first-in, first-out."),
    "other": ("Chef's mixed plate", "Combine use-first items into one staff meal or special."),
}


def fallback_ideas(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ideas: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        cat = item["category"]
        if cat in seen:
            continue
        seen.add(cat)
        title, tip = FALLBACK_IDEAS[cat]
        uses = [i["name"] for i in items if i["category"] == cat][:4]
        ideas.append({"title": title, "uses": uses, "steps": [tip]})
        if len(ideas) >= 3:
            break
    return ideas


def validate_ideas(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    ideas: list[dict[str, Any]] = []
    for entry in raw[:3]:
        if not isinstance(entry, dict):
            continue
        title = sanitize_name(entry.get("title"))
        if not title:
            continue
        uses = [sanitize_name(u) for u in (entry.get("uses") or [])[:6] if sanitize_name(u)]
        steps = []
        for s in (entry.get("steps") or [])[:4]:
            step = re.sub(r"\s+", " ", str(s or "")).strip()[:160]
            if step:
                steps.append(step)
        ideas.append({"title": title, "uses": uses, "steps": steps})
    return ideas


def make_ideas(usable: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """Specials for use-first items: Gemini when on, the built-in list otherwise."""
    if ai_configured():
        prompt = (
            "You are a head chef at a busy Karachi restaurant. Suggest up to 3 daily specials or "
            "staff meals that use up these items before they are wasted, sized to the quantities. "
            "Do NOT comment on whether food is safe. Always say to reheat cooked food until steaming hot. "
            "Max 3 short steps each. "
            'Return ONLY JSON: [{"title": "...", "uses": ["item"], "steps": ["..."]}].\n'
            "Items: " + ", ".join(f'{i["qty"]:g} {i["unit"]} {i["name"]}' for i in usable)
        )
        try:
            ideas = validate_ideas(gemini_json([prompt], 0.6))
            if ideas:
                return ideas, "ai"
        except Exception:
            pass
    return fallback_ideas(usable), "fallback"


def search_partners(area: str) -> list[dict[str, Any]]:
    """Gemini with Google Search grounding finds real donation partners near the kitchen."""
    found = gemini_client().models.generate_content(
        model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
        contents=(f"Find up to 4 real food banks, food-donation NGOs or shelters in or near '{area}' that "
                  "accept surplus food from restaurants. For each give its name, type and one line on why it fits. "
                  "Do not invent addresses or phone numbers."),
        config=types.GenerateContentConfig(
            temperature=0.2, max_output_tokens=700,
            tools=[types.Tool(google_search=types.GoogleSearch())],
        ),
    )
    raw = gemini_json([
        "Turn these search findings into JSON. Keep only places named in the findings. "
        'Return ONLY: [{"name": "...", "kind": "Food bank | NGO | Shelter", "why": "..."}].\n'
        + (found.text or "")[:4000]
    ], 0.1)
    partners = []
    for p in raw[:4] if isinstance(raw, list) else []:
        if not isinstance(p, dict):
            continue
        name = agents.clean_line(p.get("name"), 80)
        if name:
            partners.append({"name": name, "kind": agents.clean_line(p.get("kind"), 30) or "Partner",
                             "why": agents.clean_line(p.get("why"), 180)})
    return partners


@app.route("/")
def index():
    response = send_from_directory(os.path.join(BASE_DIR, "templates"), "index.html")
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "manifest.webmanifest",
                               mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    response = send_from_directory(os.path.join(BASE_DIR, "static"), "sw.js", mimetype="text/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/icon.svg")
def icon():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "icon.svg", mimetype="image/svg+xml")


@app.route("/healthz")
def healthz():
    cloud = {"url": SUPABASE_URL, "anon_key": SUPABASE_ANON_KEY} if SUPABASE_URL else None
    return jsonify({"status": "ok", "ai": ai_configured(), "cloud": cloud})


@app.route("/api/parse", methods=["POST"])
def api_parse():
    text = ""
    image_bytes = None
    image_mime = None

    if request.content_type and "multipart/form-data" in request.content_type:
        text = str(request.form.get("text", "") or "").strip()
        photo = request.files.get("photo")
        if photo and photo.filename:
            raw = photo.read(MAX_PHOTO_BYTES + 1)
            if len(raw) > MAX_PHOTO_BYTES:
                return jsonify({"error": "Photo is larger than 4 MB."}), 400
            mime = detect_image_mime(raw)
            if mime is None:
                return jsonify({"error": "Unsupported photo format. Use JPG, PNG, or WebP."}), 400
            image_bytes = raw
            image_mime = mime
    else:
        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text", "") or "").strip()

    if not text and not image_bytes:
        return jsonify({"error": "Type some stock items or upload a photo."}), 400

    items, note = ai_parse(text, image_bytes, image_mime)
    source = "ai"
    if items is None:
        source = "keyword_fallback"
        items = keyword_parse(text) if text else []

    return jsonify({"items": items, "source": source, "note": note})


@app.route("/api/plan", methods=["POST"])
def api_plan():
    payload = request.get_json(silent=True) or {}
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify({"error": "Add at least one item to build a plan."}), 400

    hot_kitchen = bool(payload.get("hot_kitchen", payload.get("hot_weather", False)))
    evaluated = [evaluate_item(i, hot_kitchen) for i in raw_items[:MAX_ITEMS] if isinstance(i, dict)]
    if not evaluated:
        return jsonify({"error": "No valid items found."}), 400

    evaluated.sort(key=lambda x: (
        x["priority"],
        x["hours_left"] if x["hours_left"] is not None else float("inf"),
        -x["hours_elapsed"],
        x["name"].lower(),
    ))
    # Food that can be given away free: ready to eat, inside its limits, never raw meat.
    free = [i for i in evaluated if i["urgency"] in {"share", "use_soon"} and i["category"] != "raw_meat"]
    counts = {k: sum(1 for i in evaluated if i["urgency"] == k)
              for k in ("discard", "use_now", "check", "use_soon", "share", "freeze")}

    return jsonify({
        "plan": evaluated,
        "meals_helped_estimate": sum(i["meals"] for i in evaluated),
        "kg_to_act_on": round(sum(i["kg"] for i in evaluated if i["urgency"] not in {"freeze", "discard"}), 2),
        "kg_to_bin": round(sum(i["kg"] for i in evaluated if i["urgency"] == "discard"), 2),
        "kg_to_give_free": round(sum(i["kg"] for i in free), 2),
        "meals_to_give_free": sum(i["meals"] for i in free),
        "hot_kitchen": hot_kitchen,
        "counts": counts,
        "safety_note": SAFETY_NOTE,
    })


@app.route("/api/ideas", methods=["POST"])
def api_ideas():
    """Suggest specials and staff meals from items the rules marked use now / use next service.

    The rules decide WHAT to use; Gemini only suggests HOW. Binned items are never sent.
    """
    payload = request.get_json(silent=True) or {}
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        return jsonify({"error": "No items."}), 400

    usable: list[dict[str, Any]] = []
    for entry in raw_items[:MAX_ITEMS]:
        if not isinstance(entry, dict) or entry.get("urgency") not in {"use_now", "use_soon"}:
            continue
        name = sanitize_name(entry.get("name"))
        cat = str(entry.get("category", "other"))
        if name:
            usable.append({
                "name": name,
                "category": cat if cat in VALID_CATEGORIES else "other",
                "qty": clamp_number(entry.get("qty", 1), 0, MAX_QTY, 1),
                "unit": entry.get("unit") if entry.get("unit") in VALID_UNITS else "kg",
            })

    if not usable:
        return jsonify({"ideas": [], "source": "none", "note": "Nothing in the use-first list."})

    ideas, source = make_ideas(usable)
    note = "Specials by Gemini." if source == "ai" else "Quick ideas (offline list)."
    return jsonify({"ideas": ideas, "source": source, "note": note})


@app.route("/api/agent", methods=["POST"])
def api_agent():
    """Run one agent. Gemini plans the tool calls when on; the same tools run in order when off."""
    payload = request.get_json(silent=True) or {}
    agent = str(payload.get("agent", ""))
    if agent not in agents.AGENTS:
        return jsonify({"error": "Unknown agent."}), 400
    raw_items = payload.get("items") if isinstance(payload.get("items"), list) else []
    if agent != "prep" and not raw_items:
        return jsonify({"error": "Add tonight's stock first so the agent has something to work with."}), 400
    ctx = {
        "items": raw_items[:MAX_ITEMS],
        "hot_kitchen": bool(payload.get("hot_kitchen")),
        "log": payload.get("log"),
        "kitchen": payload.get("kitchen"),
        "question": payload.get("question"),
    }
    deps = {"evaluate": evaluate_item, "ideas": make_ideas}
    gemini = None
    if ai_configured():
        deps["search_partners"] = search_partners
        gemini = {"client": gemini_client(), "types": types,
                  "model": os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")}
    return jsonify(agents.run_agent(agent, ctx, deps, gemini))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port, debug=False)
