# VTU Diary Automation

<div align="center">

![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Selenium](https://img.shields.io/badge/Selenium-4.6%2B-43B02A?style=for-the-badge&logo=selenium&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.x-000000?style=for-the-badge&logo=flask&logoColor=white)
![Google Gemini](https://img.shields.io/badge/Google_Gemini_AI-8E75B2?style=for-the-badge&logo=google&logoColor=white)
![Status](https://img.shields.io/badge/Status-Active-22c55e?style=for-the-badge)

**A Python automation tool that logs into the VTU Diary portal, fills forms, and submits diary entries automatically — powered by Selenium and Google Gemini AI.**

</div>

---

## Overview

VTU (Visvesvaraya Technological University) requires students to maintain a lab diary through an online portal with repetitive, manual data entry. This tool automates the entire login-and-submit workflow using Selenium WebDriver, eliminating the need for tedious manual entry.

It also integrates **Google Gemini AI** to intelligently generate diary content based on the task context.

**Key highlights:**
- Fully automated login and form submission for the VTU Diary portal
- AI-powered diary content generation using Google Gemini
- Headless browser support (runs without opening a visible browser)
- Flask web interface for easy configuration and triggering
- Environment-variable-based credential management (no hardcoded passwords)

---

## Features

| Feature | Description |
|---------|-------------|
| Automated Login | Logs into the VTU Diary portal using your credentials |
| Form Auto-Fill | Fills diary entry forms (date, task, hours, etc.) automatically |
| AI Content Generation | Uses Google Gemini to draft realistic lab diary entries |
| Scheduled Execution | Can be scheduled to run at fixed times |
| Flask Web UI | Simple web interface to trigger automation and view logs |
| Headless Mode | Runs Chrome in headless mode — no visible browser window |
| Env-Based Config | All credentials stored safely in `.env` file |

---

## Requirements

- **Python** 3.8+
- **Google Chrome** (latest stable version)
- **ChromeDriver** matching your Chrome version
- A **VTU Diary** account (email + password)
- A **Google Gemini API key** (free tier available)

---

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/Suprit-U/VTU-Diary-Automation.git
cd VTU-Diary-Automation
```

### 2. Create and activate a virtual environment

```bash
# Create virtual environment
python -m venv venv

# Activate on Windows
venv\Scripts\activate

# Activate on macOS/Linux
source venv/bin/activate
```

> The `activate venv.txt` file in the repo contains the exact activation command for your system.

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

**Dependencies installed:**

| Package | Purpose |
|---------|---------|
| `selenium >= 4.6.0` | Browser automation |
| `requests` | HTTP requests |
| `beautifulsoup4` | HTML parsing |
| `flask` | Web interface |
| `google-genai` | Google Gemini AI integration |
| `python-dotenv` | Load `.env` credentials |

### 4. Install ChromeDriver

Selenium requires a ChromeDriver that matches your installed Chrome version.

**Option A — Automatic (Selenium 4.6+):**
Selenium Manager automatically downloads the correct ChromeDriver. No manual steps needed.

**Option B — Manual:**
1. Check your Chrome version: open Chrome → `Help > About Google Chrome`
2. Download the matching ChromeDriver from [chromedriver.chromium.org](https://chromedriver.chromium.org/downloads)
3. Place `chromedriver.exe` in your system PATH or the project directory

### 5. Configure credentials

Copy the example `.env` file and fill in your credentials:

```bash
cp .env.example .env
```

Edit `.env` with your details:

```env
EMAIL=your_vtu_email@example.com
PASSWORD=your_vtu_password
GEMINI_API_KEY=your_google_gemini_api_key
GEMINI_MODEL=gemini-1.5-flash
```

> Get a free Gemini API key at [aistudio.google.com](https://aistudio.google.com/app/apikey).

---

## Usage

### Run the automation directly

```bash
python automate_login.py
```

This will:
1. Launch Chrome (headless by default)
2. Log in to the VTU Diary portal
3. Fill and submit diary entries
4. Save logs to `diary_contents/`

### Run the Flask web interface

```bash
python -m flask run
# or
flask run
```

Open [http://localhost:5000](http://localhost:5000) in your browser to use the web UI.

---

## Project Structure

```
VTU-Diary-Automation/
├── automate_login.py       # Main automation script
├── diary_contents/         # Saved diary entry outputs and logs
├── requirements.txt        # Python dependencies
├── .env.example            # Environment variable template
├── .env                    # Your credentials (DO NOT commit this)
├── activate venv.txt       # Virtual environment activation command
└── implementation_plan.md  # Project planning notes
```

---

## Configuration

| Variable | Description | Example |
|----------|-------------|---------|
| `EMAIL` | Your VTU Diary login email | `student@vtu.ac.in` |
| `PASSWORD` | Your VTU Diary password | `yourpassword` |
| `GEMINI_API_KEY` | Google Gemini API key | `AIza...` |
| `GEMINI_MODEL` | Gemini model to use | `gemini-1.5-flash` |

---

## Troubleshooting

**ChromeDriver version mismatch**
```
SessionNotCreatedException: Message: session not created
```
- Update Chrome to the latest version, or manually download the matching ChromeDriver

**Login failed**
- Double-check your `EMAIL` and `PASSWORD` in `.env`
- Ensure the VTU Diary portal is accessible in your browser

**Gemini API error**
- Verify your `GEMINI_API_KEY` is valid at [aistudio.google.com](https://aistudio.google.com)
- Check your API quota limits

**`ModuleNotFoundError`**
- Ensure you have activated the virtual environment before running:
  ```bash
  venv\Scripts\activate  # Windows
  source venv/bin/activate  # macOS/Linux
  ```

---

## Security Notice

> **Never commit your `.env` file.** It contains sensitive credentials.
> The `.gitignore` excludes `.env` by default. Always use `.env.example` as a template.

---

## Author

**Suprit U** — [GitHub](https://github.com/Suprit-U)

---

*Part of the [Suprit-U/Public](https://github.com/Suprit-U/Public) project collection.*
