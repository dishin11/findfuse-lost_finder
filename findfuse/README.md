# 🔎 FindFuse

An AI-powered Lost &amp; Found platform where four agents do the boring part: read the
photo, match items across the city, verify the real owner with private questions, then
arrange a safe handover.

Built for a solo hackathon: FastAPI + SQLite + one HTML file. No login, no build step,
no database server.

---

## Quick start (2 commands)

```bash
cd findit-detective
pip install -r requirements.txt
./run.sh                     # or: uvicorn app.main:app --reload --port 8000
```

Open **http://localhost:8000**

That's it. The database (`findit.db`) is created and seeded with 10 sample items on the
first run, so the demo works immediately — with or without a Gemini API key.

### Optional: turn on the real Gemini AI

```bash
export GEMINI_API_KEY="your-key-from-https://aistudio.google.com/apikey"
./run.sh
```

| Variable            | Default              | What it does                                        |
| ------------------- | -------------------- | --------------------------------------------------- |
| `GEMINI_API_KEY`    | *(empty)*            | Enables real Gemini vision + text calls             |
| `GEMINI_MODEL`      | `gemini-2.5-flash`   | Model name — change it in `app/config.py` too       |
| `FINDIT_DB`         | `./findit.db`        | SQLite file location                                |
| `FINDIT_SEED`       | `1`                  | `0` starts with an empty database                   |
| `MIN_MATCH_CONFIDENCE` | `50`              | Matches below this % are hidden                     |
| `AI_TIMEOUT_SECONDS`| `25`                 | Per-call timeout before falling back to local mode  |

### What happens without a key?

Every agent has a **local fallback engine** (keyword + attribute similarity, haversine
distance, time-plausibility, detail-overlap scoring). The whole flow still runs end to
end — the UI labels each agent step as `local` instead of `gemini`, and the header badge
says *"local agent mode (no API key)"*. If a Gemini call fails or returns bad JSON, that
single step silently falls back and logs a warning to the activity timeline. Nothing
crashes.

---

## The 60-second demo

1. Click **▶ Run demo** in the header.
   → A lost black Adidas backpack is posted and you land on the verification screen.
2. Watch the **Agent log** button (top right) — or open **Timeline** — while each agent
   writes its steps.
3. On the verification screen, click **✨ Autofill demo answers** (answers a real owner
   would give), then **Submit answers** → verdict **verified** with a score.
4. Click **Arrange pickup** → the Recovery Agent writes both notifications and a public
   pickup spot/time.
5. Click **Mark as returned** → status becomes `returned`, the demo strip at the top
   turns all-green.

**Or do it by talking instead.** On any match, click **Chat** (or *"Prefer to just talk?"*
on the verification screen). The owner describes hidden details — sticker, contents, name
on the tag — and the Verification Agent replies in the thread, never repeating the
finder's private notes. Flip the **You are: the finder** switch to see the finder's
private notes and reply from that side. When enough details match, press
**Verify ownership from this chat** to get a verdict scored from the whole conversation,
which then unlocks the pickup plan exactly like the questionnaire does.

Prefer doing it by hand? **Home → I lost something**, fill the form (or hit a location
preset like *Indiranagar Metro*), and post. The found backpack from the seed data is picked
up by the Matching Agent at ~97% with a written explanation.

### Seeded demo data

| Type  | Item                                   | Note                        |
| ----- | -------------------------------------- | --------------------------- |
| FOUND | Black Adidas backpack, Indiranagar Metro (Bengaluru) | partner for the "Run demo" item (has private notes) |
| LOST  | Blue iPhone 13, Connaught Place (New Delhi) | pair 1 |
| FOUND | Blue iPhone, CP Central Park (New Delhi) | pair 1 (private notes) |
| LOST  | Red Milton bottle, Marine Drive (Mumbai) | pair 2 |
| FOUND | Red steel bottle, Marine Drive (Mumbai) | pair 2 (private notes) |
| LOST  | Brown leather wallet, Charminar (Hyderabad) | single |
| FOUND | Keys with blue keychain, FC Road (Pune) | single (private notes) |
| LOST  | White AirPods case, T. Nagar (Chennai) | single |
| FOUND | Grey folding umbrella, Park Street (Kolkata) | single (private notes) |
| LOST  | Black-framed spectacles, MI Road (Jaipur) | single |

Reset the demo at any time: `rm findit.db` and restart.

---

## Screens

| Route              | Screen                                                            |
| ------------------ | ----------------------------------------------------------------- |
| `#/home`           | Two big buttons + recent items + live counters                     |
| `#/report/lost`    | Report form: photo, description, date/time, location pin, contact  |
| `#/report/found`   | Same form + **private details only the owner would know**          |
| map                | Every report form has a **map picker**; every item page has a **map of the spot** |
| `#/item/{id}`      | Item detail, AI attributes, ranked matches with score breakdown    |
| `#/verify/{mid}`   | Verification: 3 ownership questions → verdict card                 |
| `#/chat/{mid}`     | Owner ↔ finder chat; the agent reads it and can verify from it     |
| `#/recovery/{mid}` | Pickup plan, simulated notifications, "Mark as returned"           |
| `#/timeline`       | Live agent activity log (polls every 4s)                           |

A slide-out **Agent log** drawer is available on every screen — good for showing judges
that the agents are really working.

---

## Maps and exact locations

The report form carries a real map picker: **tap or drag the pin**, hit **Use my location**,
or **search a place** by name. The pin and the lat/lng fields are two-way bound, and the
address is reverse-geocoded into the location text when the network allows it.

Tiles come from OpenStreetMap through Leaflet, loaded at runtime from unpkg. If the CDN or
the tile server is unreachable, the app **falls back to a built-in schematic canvas map**
(streets, distance rings, draggable pin) so the picker never breaks and the demo works
offline. The item page draws the same map with the item's pin.

## The agents

All prompts live in **`app/prompts.py`** (one block per agent, easy to edit). All logic
lives in **`app/agents.py`**.

| Agent | Trigger | Prompt | Output |
| ----- | ------- | ------ | ------ |
| **1. Intake** | item posted | `INTAKE_SYSTEM` | category, colour, brand, material, distinctive marks, size, keywords → `ai_attributes` |
| **2. Matching** | after intake | `MATCHING_SYSTEM` | top 3 opposite-type items with visual + text scores, combined with time & distance |
| **3. Verification** | user opens verify | `QUESTIONS_SYSTEM` + `VERDICT_SYSTEM` | 3 hidden-detail questions, then `verified / uncertain / rejected` + score + reasoning |
| **3b. Verification (chat)** | owner sends a chat message | `CHAT_SYSTEM` | reply + hidden-detail check, then a verdict scored from the whole conversation |
| **4. Notification & Recovery** | verdict = verified | `RECOVERY_SYSTEM` | messages for both users, public pickup spot, pickup window, safety tip |

**The owner's secret.** A lost post must include one detail only the true owner would know
(a sticker, a name written inside, what was in a pocket). The finder's private notes are
collected the same way. When the two independent descriptions overlap, the agent logs
*"Owner's secret confirmed by the finder"*, adds *"both posts describe the same hidden
detail"* to the match explanation, and shows the cross-check inside the verdict card. If
the finder left no notes, the verdict says the secret could not be cross-checked and the
handover must be confirmed in person.

**Match confidence** = `0.35 × visual + 0.30 × description + 0.15 × time + 0.20 × distance`
— visual and description come from Gemini (or the local engine); time rewards a find
shortly *after* the loss and penalises a find *before* it; distance uses haversine, full
marks under 200 m, fading to zero at 5 km. Only matches above 50% are stored and shown.

Every step is appended to the `activity` table (agent, action, result, level, timestamp)
and streamed to the timeline + drawer.

---

## API

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET`  | `/api/config` | AI on/off, model name, last AI error |
| `GET`  | `/api/items` | list items (`?type=lost&status=open`) |
| `POST` | `/api/items` | create item → runs Intake + Matching. A **lost** item is rejected (422) without `private_notes` |
| `GET`  | `/api/items/{id}` | item + its matches + verification state |
| `POST` | `/api/items/{id}/rematch` | re-run the Matching Agent |
| `GET`  | `/api/matches/{id}` | one match with both items |
| `POST` | `/api/matches/{id}/verify` | generate (or fetch) the 3 questions |
| `POST` | `/api/matches/{id}/answer` | `{"answers": ["...","...","..."]}` → verdict |
| `GET`  | `/api/matches/{id}/messages` | the owner ↔ finder chat |
| `POST` | `/api/matches/{id}/messages` | send `{"sender":"owner\|finder","body":"..."}` → agent may reply |
| `GET`  | `/api/matches/{id}/finder-brief` | private notes for the finder's side (needs auth in production) |
| `POST` | `/api/matches/{id}/verify-chat` | verdict scored from everything the owner said in chat |
| `POST` | `/api/matches/{id}/recover` | notifications + pickup plan |
| `POST` | `/api/matches/{id}/return` | mark returned |
| `POST` | `/api/matches/{id}/demo-answers` | canned answers for the demo |
| `GET`  | `/api/activity` | agent log (`?item_id=` or `?match_id=`) |
| `GET`  | `/api/notifications` | simulated messages |
| `POST` | `/api/demo/run` | post the demo backpack and run the agents |

Interactive docs: **http://localhost:8000/docs**

---

## Project layout

```
findit-detective/
├── app/
│   ├── config.py      # env vars + model name (single place to change it)
│   ├── db.py          # SQLite schema, helpers, 10 seed items
│   ├── prompts.py     # ← all four agent prompts, edit freely
│   ├── ai.py          # Gemini client, strict-JSON parsing, safe fallback
│   ├── agents.py      # the four agents + local engines
│   └── main.py        # FastAPI routes
├── static/
│   ├── index.html     # the whole SPA (vanilla JS, hash router)
│   └── tailwind.css   # pre-built Tailwind — no CDN needed, works offline
├── requirements.txt
├── run.sh
└── README.md
```

### Data model

`items` — id, type (lost|found), title, description, category, color, brand, image
(data URL), lat, lng, location_text, timestamp, contact_name, contact_email,
`private_notes` (never sent to the browser — **required for lost items**: the secret detail
only the true owner would know), status (open|matched|verifying|verified|
returned), `ai_attributes` (JSON), created_at.

`messages` — match_id, sender (owner|finder|agent), body, meta (JSON), created_at.

`matches` — lost_item_id, found_item_id, confidence, reasoning, breakdown (JSON),
plan (JSON), status. `verifications` — questions, answers, verdict, score, reasoning.
`activity` — the agent timeline. `notifications` — simulated messages.

---

## Troubleshooting

- **"local agent mode" badge** → no `GEMINI_API_KEY` in the environment. Expected.
- **`last_ai_error`** in `/api/config` tells you why a Gemini call failed (bad key,
  quota, safety block, non-JSON output). The app keeps working meanwhile.
- **Port in use** → `PORT=8080 ./run.sh`.
- **Styling looks plain** → `static/tailwind.css` must be served at `/static/`. If you
  edit classes in `index.html`, rebuild it:
  `npx tailwindcss@3 -i input.css -o static/tailwind.css --minify` (config in the repo
  root of the build folder) — or just re-add the Tailwind Play CDN script tag.
- **Notifications** are simulated: they are stored in the DB, shown in the UI, and
  printed to the server console (`[notification] -> email: message`).

## Known limits (deliberate, for a 3-hour build)

No auth (name + email identify a user), no real email/push delivery, no image storage
service (images are data URLs inside SQLite), and the local fallback engine is keyword
based — good enough to demo, not a production matcher. Gemini mode does the real vision
work.
