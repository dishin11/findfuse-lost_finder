# 🔎 FindFuse — AI-Powered Lost & Found

FindFuse is an AI-powered Lost & Found platform designed to help people reconnect with misplaced belongings. Its multi-agent workflow analyses item details, discovers likely matches, verifies ownership using private information, and helps coordinate a safer handover.

The project is built with **FastAPI**, **SQLite**, and a browser-based interface. It can run locally without an AI API key; connecting a Gemini API key enables Gemini-powered vision and text processing.

## ✨ Key Features

- **Smart item intake:** analyse item descriptions and photos to extract useful attributes such as category, colour, brand, material, and distinctive marks.
- **AI-assisted matching:** rank possible lost-and-found pairs using item similarity, time, and geographic distance.
- **Privacy-aware ownership checks:** ask questions based on hidden details that only the real owner should know.
- **Owner–finder chat:** allow both sides to share details while the verification agent evaluates the conversation.
- **Recovery planning:** prepare handover suggestions, simulated notifications, and a public pickup location.
- **Activity timeline:** inspect the actions and outputs produced by the agents.
- **Local fallback mode:** continue using the core workflow without a Gemini API key.

## 🧠 Agent Workflow

| Agent | Responsibility |
|---|---|
| Intake Agent | Extracts structured attributes from a reported item. |
| Matching Agent | Finds and ranks possible lost-and-found matches. |
| Verification Agent | Checks ownership through hidden-detail questions or chat. |
| Notification & Recovery Agent | Prepares notifications and a suggested handover plan. |

Match confidence combines visual similarity, description similarity, time plausibility, and distance. The README in the application folder documents the scoring approach and implementation details.

## 🛠️ Tech Stack

- **Backend:** Python, FastAPI
- **Database:** SQLite
- **Frontend:** HTML, Tailwind CSS, vanilla JavaScript
- **AI integration:** Gemini API (optional)
- **Maps:** Leaflet and OpenStreetMap tiles, with a built-in fallback map

## 📁 Repository Structure

The application source is inside the `findfuse/` directory:

```text
findfuse-lost_finder/
├── README.md
└── findfuse/
    ├── app/
    │   ├── __init__.py
    │   ├── agents.py
    │   ├── ai.py
    │   ├── config.py
    │   ├── db.py
    │   ├── main.py
    │   └── prompts.py
    ├── static/
    │   ├── index.html
    │   └── tailwind.css
    ├── .env.example
    ├── .gitignore
    ├── README.md
    ├── requirements.txt
    └── run.sh
```

## 🚀 Run Locally

### 1. Clone the repository

```bash
git clone https://github.com/dishin11/findfuse-lost_finder.git
cd findfuse-lost_finder/findfuse
```

### 2. Create and activate a virtual environment (recommended)

**macOS / Linux**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

**Windows**
```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Start the application

```bash
./run.sh
```

Alternatively, start the FastAPI server directly:

```bash
uvicorn app.main:app --reload --port 8000
```

Open **http://localhost:8000** in your browser. Interactive API documentation is available at **http://localhost:8000/docs**.

## 🔑 Optional Gemini API Configuration

The application supports local fallback behaviour without an API key. To enable Gemini-powered AI features, create a key in [Google AI Studio](https://aistudio.google.com/apikey), then set the environment variable before starting the server:

**macOS / Linux**
```bash
export GEMINI_API_KEY="your-api-key"
./run.sh
```

**Windows PowerShell**
```powershell
$env:GEMINI_API_KEY="your-api-key"
./run.sh
```

See `findfuse/.env.example` and `findfuse/README.md` for the available configuration options and detailed setup notes.

> **Security:** Never commit a real API key, passwords, or other secrets. Keep them in your local environment or an untracked `.env` file.

## 🎬 Demo

The application includes seeded sample data and a guided demo flow. From the app, use **Run demo** to see an item report move through matching, ownership verification, recovery planning, and returned status.

## 🔌 API Overview

The FastAPI backend exposes endpoints for:

- Application configuration and item listing/creation
- Item details and re-running matches
- Match verification by questions or chat
- Recovery planning and return status
- Agent activity timeline and notifications
- Running the guided demo

For the complete endpoint list and request formats, see the application documentation in [`findfuse/README.md`](findfuse/README.md) and visit `/docs` while the server is running.

## ⚠️ Current Demo Limitations

- The project is a hackathon/demo implementation and does not include production-grade user authentication.
- Notifications are simulated; real email or push delivery is not configured.
- Image data is stored in the local SQLite database rather than an external image-storage service.
- The local matching fallback uses heuristic similarity and is intended for demonstration, not production identity or ownership decisions.

Use a safe, public handover location and verify ownership in person before returning valuable belongings.

## 🤝 Contributing

Contributions, bug reports, and ideas are welcome. Fork the repository, create a feature branch, and open a pull request with a clear description of your changes.

## 📄 License

No license has been specified yet. Please contact the repository owner before reusing or distributing this project.

---

**FindFuse — helping lost things find their way home.**
