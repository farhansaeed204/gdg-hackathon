# UseFirst for Kitchens

**Close every shift with less food in the bin.** An end-of-shift surplus planner for restaurants, cafés, caterers, hotel buffets and campus cafeterias. Staff log what is left; every item gets a ticket (serve now, use next service, donate, freeze, check or bin) with a serve-by time and its value in PKR. Owners get a weekly waste report.

Built for the GDG Kolachi Road to DevFest Karachi 2026 Students Buildathon.

- **Gemini (Vertex AI)** reads typed stock lists and photos of prep boards into items with quantities, and suggests specials and staff meals.
- **Plain, tested rules** (not AI) make every serve / donate / freeze / bin call.
- **Three agents** (Shift Close, Donation, Prep Planner) use Gemini function calling to decide which kitchen tool to run next, then write a short brief for the manager. The tools are the same tested rules, so no agent ever makes a food-safety call.
- **Optional sign-in with Supabase** (email or Google) backs up the stock and weekly log and syncs them across the kitchen's phones. The app works fully without an account.
- Works with no AI at all: a built-in parser ("6 kg biryani, 40 naan") and offline ideas take over, and the page switches to offline mode after one failed AI call.

## Features

- Shift planner with a live ticket rail, serve-by times, kg of food to act on, kg that can go to people free of charge and meals that can still be saved. No prices anywhere.
- Holding places: chiller, hot holding (4-hour limit), room temperature (2 hours, 1 in a hot kitchen), freezer.
- **Specials & staff meals** from use-first stock, sized to the amounts left.
- **Request donation pickup:** a WhatsApp message to your partner NGO with ready-to-eat surplus only; the manager sends it.
- **Shift log** (Served / Donated / Binned, with undo) and a **weekly owner report**: value saved vs binned, meals donated, waste rate, 7-day chart, most-binned items and "prep less" tips.
- Reminders before serve-by times, copyable shift and weekly reports, installable and usable offline.
- **Agents:** run close-out, find a donation pickup (Google Search grounding for real food banks and NGOs near the kitchen's area, with Google Maps links), or plan tomorrow's prep from the week's log. Ask the kitchen agent a free question when Gemini is on. Offline, each agent runs the same steps in a fixed order.
- **About page** (`#about`): mission, how decisions are made, privacy, tech and FAQ.
- Smooth motion (tickets slide in, figures count up, sections fade in, agent steps appear one by one); turned off for people who ask their device for reduced motion.

## Agents

| Agent | Tools it can call | What you get |
|---|---|---|
| Shift Close Agent | `plan_shift`, `suggest_specials`, `draft_donation_request` | What to serve first (with serve-by times), specials, what to donate, what to bin and the kg at stake |
| Donation Agent | `plan_shift`, `find_donation_partners`, `draft_donation_request` | Food banks, NGOs and shelters near the area, plus a WhatsApp pickup request for the manager to send |
| Prep Planner Agent | `weekly_waste`, `prep_forecast` | What to prep less of tomorrow (and by how much) and what to keep |

With Gemini on, `/api/agent` gives Gemini the agent's goal and tools (function calling, up to 6 steps); Gemini picks the order and writes the brief. Any line that calls food "safe" is dropped. If Gemini fails, the same tools run in a fixed order. The code is in `agents.py`.

## Optional sign-in and cloud sync (Supabase)

1. Create a Supabase project. In the SQL editor, run `supabase/schema.sql` (one private row per kitchen, protected by Row Level Security).
2. For Google sign-in, turn on the Google provider under Authentication, and add your site's address to the allowed redirect URLs.
3. Give the app the project URL and the **anon (public)** key: on the server set `SUPABASE_URL` and `SUPABASE_ANON_KEY`; on a static host (Netlify) fill `CLOUD_CFG` near the end of the page's script. Never use the service-role key here.

This copy is already connected to the Supabase project `ikblqzukxmsvyrktfeni` (table created, privacy rules tested). Set `SUPABASE_URL=""` to turn sync off. Two things to finish in the Supabase dashboard:

- **Authentication → URL Configuration:** set the Site URL to where the app runs (for example your Cloud Run or Netlify address) and add `http://localhost:8080` to the redirect URLs, so the confirmation email brings people back to the app.
- **Authentication → Providers → Google** (optional): add a Google OAuth client. The "Continue with Google" button appears by itself once this is on.

Without a project, the Sign in button explains that cloud sync is off and everything stays on the device.

## Run it locally

```powershell
pip install -r requirements.txt
```

Optional, to turn on Gemini (sign in yourself first with `gcloud auth application-default login`):

```powershell
$env:GOOGLE_GENAI_USE_VERTEXAI="true"; $env:GOOGLE_CLOUD_PROJECT="your-project-id"; $env:GOOGLE_CLOUD_LOCATION="global"
```

```powershell
python app.py
```

Open http://localhost:8080. Press **Load example** for a 10-second demo.

If the model is not found, set `GEMINI_MODEL` to the name the workshop gives.

## Tests

```powershell
python -m pytest -q
```

24 tests cover the agents (offline steps, a fake Gemini that calls tools, the fallback when Gemini fails, the page and server agents matching), the Supabase settings and privacy rules, every rule (including hot holding and the hot-kitchen switch), quantities and PKR totals, parsing amounts, input clamping, photo checks, security headers, the AI fallbacks, the install files, and that the browser rules match the server rules.

## Deploy to Cloud Run

```powershell
./deploy.ps1
```

It enables the needed APIs and runs `gcloud run deploy` with the Vertex AI settings. If `SUPABASE_URL` and `SUPABASE_ANON_KEY` are set in your shell, it passes them on too.

### Netlify (live: https://usefirst-kitchens.netlify.app)

`netlify.toml` publishes `public/` and the function `netlify/functions/api.mjs`, which adds Gemini to the static page:

- `POST /api/parse`: Gemini reads typed lists and photos of leftovers.
- `POST /api/ideas`: Gemini suggests specials.
- `POST /api/agent-step`: one step of an agent. Gemini picks the next tool; the page runs it with the same rules and sends the result back (function calling, up to 6 steps).
- `POST /api/partners`: Gemini with Google Search grounding finds real food banks and NGOs near the kitchen's area; the page also shows them on an embedded Google map.

Set `GEMINI_API_KEY` (a Google AI Studio key) in the Netlify site's environment variables. Without it everything still works with the built-in rules and fixed agent steps.

```powershell
npx -y netlify-cli@latest deploy --prod --dir public --functions netlify/functions
```

The Cloud Run service account needs the **Vertex AI User** role.

## Files

| File | What it does |
|---|---|
| `app.py` | Flask app: rules engine, Gemini calls with fallbacks, security headers |
| `agents.py` | The three agents, their tools and the Gemini function-calling loop |
| `supabase/schema.sql` | Optional cloud-sync table with Row Level Security |
| `public/` | Static copy of the page for Netlify |
| `backup_antigravity/` | The simpler version that replaced these files on 5 Dec, kept for reference |
| `templates/index.html` | The single page (no frameworks, no build step); also works alone on a static host |
| `static/` | Install files: manifest, service worker, icon |
| `deploy.ps1` | One-command Cloud Run deploy |
| `tests/test_app.py` | Rule and API tests |
| `Dockerfile` | Container for Cloud Run (gunicorn, non-root user) |

## API

| Route | Input | Output |
|---|---|---|
| `POST /api/parse` | `text` and/or `photo` (JPG/PNG/WebP, ≤4 MB) | Items with type, quantity and unit |
| `POST /api/plan` | Items with storage, hours, label, qty, unit; `hot_kitchen` | Sorted tickets, counts, `kg_to_act_on`, `kg_to_bin`, `kg_to_give_free`, `meals_to_give_free`, meals estimate |
| `POST /api/ideas` | The plan | Up to 3 specials or staff meals from use-first items only |
| `POST /api/agent` | `agent` (close, donate, prep), items, `hot_kitchen`, `kitchen` {name, partner, area}, `log`, optional `question` | Steps taken, the manager's brief, and data cards (specials, donation draft, partners, prep changes) |
| `GET /healthz` | – | `{status, ai, cloud}` (cloud is the public Supabase URL and anon key, or null) |

## Safety

UseFirst never says food is safe and never judges food from a photo. It follows the 2-hour room-temperature rule (1 hour above ~32 °C) and "when in doubt, throw it out". Hot-holding and chiller limits are cautious demo values to be checked against the FDA Food Code, USDA guidance and Sindh Food Authority rules before real use. Raw meat and binned items are never offered for donation.
