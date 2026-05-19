"""
VTU Internship Diary Automation — v4.0
=======================================
New in v4.0:
  • Full browser-based I/O — all phases (input → running → preview → done)
    rendered in the browser. No terminal input() calls.
  • SSE live log streaming — progress messages stream in real time.
  • Previous description persistence — saved to diary_contents/previous_description.json
    after every run; shown as a card with "Use as context" toggle on next run.
  • Logout before browser close — clicks the Logout button on the VTU portal.
  • AI prompt tone hardened — ABSOLUTELY FORBIDDEN phrase block added.

All v3.0 features retained:
  • Multi-day task planner
  • CleverHumanizer 'Simple Academic' style
  • Reference URL scraping
  • Smart weekend scheduling
  • Academic tone enforcement
"""

# ──────────────────────────────────────────────────────────────────────────────
#  IMPORTS
# ──────────────────────────────────────────────────────────────────────────────
import json
import os
import queue
import random
import threading
import time
import traceback
import webbrowser
from datetime import datetime, timedelta

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template_string
from flask import request as flask_request
from google import genai
from google.genai import types
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

# Load .env from the same directory as this script
from pathlib import Path
load_dotenv(Path(__file__).parent / ".env")

# ──────────────────────────────────────────────────────────────────────────────
#  CONFIGURATION  (loaded from .env — do not hardcode secrets here)
# ──────────────────────────────────────────────────────────────────────────────
URL             = "https://vtu.internyet.in/sign-in"
EMAIL           = os.environ["EMAIL"]           # set in .env
PASSWORD        = os.environ["PASSWORD"]        # set in .env

GEMINI_API_KEY  = os.environ["GEMINI_API_KEY"]  # set in .env
GEMINI_MODEL    = os.environ.get("GEMINI_MODEL", "models/gemini-2.5-flash-lite")

HUMANIZER_URL   = "https://cleverhumanizer.ai/"

SKILLS          = ["Kotlin", "UI/UX", "Git", "Android Studio", "Google Cloud"]

HOURS_WEEKDAY   = [6.0, 6.5, 7.0]
HOURS_WEEKEND   = [4.0, 4.5]

SAVE_CONTENT    = True
CONTENT_FOLDER  = "diary_contents"

# Persistent file paths
MULTI_DAY_PLAN_FILE   = os.path.join(CONTENT_FOLDER, "multi_day_plan.json")
PREV_DESC_FILE        = os.path.join(CONTENT_FOLDER, "previous_description.json")

# ──────────────────────────────────────────────────────────────────────────────
#  PHASE / LOG GLOBALS  (v4.0)
# ──────────────────────────────────────────────────────────────────────────────

_log_queue      = queue.Queue(maxsize=2000)
_current_phase  = ["input"]   # list so nested functions can mutate it
_preview_data   = {}
_confirm_event  = threading.Event()
_confirm_choice = [None]


def log(msg: str):
    """Print to terminal AND push to SSE queue."""
    print(msg)
    try:
        _log_queue.put_nowait(msg)
    except queue.Full:
        pass


def set_phase(phase: str):
    """Update the current SPA phase and notify browser."""
    _current_phase[0] = phase
    log(f"[PHASE:{phase}]")


# ──────────────────────────────────────────────────────────────────────────────
#  PREVIOUS DESCRIPTION  —  persist / load
# ──────────────────────────────────────────────────────────────────────────────

def save_previous_description(date_str: str, description: str):
    """Overwrite previous_description.json with the latest portal entry."""
    os.makedirs(CONTENT_FOLDER, exist_ok=True)
    data = {"date": date_str, "description": description}
    try:
        with open(PREV_DESC_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        log(f"   💾 Previous description saved → {PREV_DESC_FILE}")
    except Exception as e:
        log(f"   ⚠ Could not save previous description: {e}")


def load_previous_description():
    """Return {date, description} dict or None."""
    if not os.path.exists(PREV_DESC_FILE):
        return None
    try:
        with open(PREV_DESC_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# ──────────────────────────────────────────────────────────────────────────────
#  MULTI-DAY PLAN  —  load / save / mark-submitted helpers
# ──────────────────────────────────────────────────────────────────────────────

def load_multi_day_plan():
    if not os.path.exists(MULTI_DAY_PLAN_FILE):
        return None
    try:
        with open(MULTI_DAY_PLAN_FILE, "r", encoding="utf-8") as f:
            plan = json.load(f)
        log(f"\n📋 Active multi-day plan found: '{plan['task_name']}' "
            f"(Day {plan['current_day']} of {plan['total_days']})")
        return plan
    except Exception as e:
        log(f"⚠ Could not read multi-day plan: {e}")
        return None


def save_multi_day_plan(plan):
    os.makedirs(CONTENT_FOLDER, exist_ok=True)
    with open(MULTI_DAY_PLAN_FILE, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2, ensure_ascii=False)
    log(f"   💾 Multi-day plan saved → {MULTI_DAY_PLAN_FILE}")


def mark_day_submitted(plan):
    day_idx = plan["current_day"] - 1
    plan["entries"][day_idx]["submitted"] = True
    plan["current_day"] += 1

    if plan["current_day"] > plan["total_days"]:
        try:
            os.remove(MULTI_DAY_PLAN_FILE)
            log(f"\n🎉 Multi-day task '{plan['task_name']}' completed! Plan file removed.")
        except Exception:
            pass
        return None
    else:
        save_multi_day_plan(plan)
        remaining = plan["total_days"] - (plan["current_day"] - 1)
        log(f"\n✅ Day {plan['current_day'] - 1} submitted. "
            f"{remaining} day(s) remaining in this task.")
        return plan


def delete_multi_day_plan():
    try:
        if os.path.exists(MULTI_DAY_PLAN_FILE):
            os.remove(MULTI_DAY_PLAN_FILE)
            log("🗑  Multi-day plan file deleted.")
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────────────
#  SPA HTML  (single file, four phases)
# ──────────────────────────────────────────────────────────────────────────────

SPA_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>VTU Diary Automation v4.0</title>
  <style>
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

    :root {
      --bg:        #0f1117;
      --surface:   #1a1d2e;
      --border:    #2d3148;
      --accent:    #6366f1;
      --accent2:   #8b5cf6;
      --amber:     #f59e0b;
      --green:     #22c55e;
      --red:       #ef4444;
      --text:      #e2e8f0;
      --muted:     #64748b;
      --subtle:    #94a3b8;
    }

    body {
      font-family: 'Segoe UI', system-ui, sans-serif;
      background: var(--bg); color: var(--text);
      min-height: 100vh; display: flex;
      align-items: flex-start; justify-content: center;
      padding: 2rem 1rem;
    }

    /* ── shared card ── */
    .card {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 16px; padding: 2.5rem 2rem;
      width: 100%; max-width: 680px;
      box-shadow: 0 8px 40px rgba(0,0,0,0.4);
    }
    .header { display: flex; align-items: center; gap: 0.75rem; margin-bottom: 2rem; }
    .header-icon {
      width: 40px; height: 40px; border-radius: 10px;
      display: flex; align-items: center; justify-content: center; font-size: 1.2rem;
      flex-shrink: 0;
    }
    .icon-input  { background: linear-gradient(135deg,#6366f1,#8b5cf6); }
    .icon-run    { background: linear-gradient(135deg,#0ea5e9,#6366f1); }
    .icon-prev   { background: linear-gradient(135deg,#f59e0b,#d97706); }
    .icon-done   { background: linear-gradient(135deg,#22c55e,#16a34a); }
    h1 { font-size: 1.25rem; font-weight: 700; color: #f1f5f9; }
    .subtitle { font-size: 0.8rem; color: var(--muted); margin-top: 2px; }

    /* ── phase panels ── */
    .phase { display: none; }
    .phase.active { display: block; }

    /* ── form elements ── */
    .date-badge {
      display: inline-block; background: #1e293b; border: 1px solid #334155;
      border-radius: 8px; padding: 0.4rem 0.9rem;
      font-size: 0.8rem; color: var(--subtle); margin-bottom: 1.5rem;
    }
    .field { margin-bottom: 1.5rem; }
    label {
      display: block; font-size: 0.8rem; font-weight: 600;
      color: var(--subtle); text-transform: uppercase;
      letter-spacing: 0.05em; margin-bottom: 0.5rem;
    }
    label span.opt {
      font-weight: 400; text-transform: none;
      color: #475569; letter-spacing: 0; margin-left: 4px;
    }
    input[type="text"], input[type="url"], input[type="number"], textarea, select {
      width: 100%; background: var(--bg); border: 1px solid var(--border);
      border-radius: 8px; color: var(--text);
      padding: 0.65rem 0.9rem; font-size: 0.9rem;
      font-family: inherit; outline: none; transition: border-color 0.2s;
    }
    input:focus, textarea:focus, select:focus { border-color: var(--accent); }
    textarea { resize: vertical; min-height: 90px; line-height: 1.5; }
    .row2 { display: flex; gap: 0.75rem; }
    .row2 > .field { flex: 1; margin-bottom: 0; }
    .hidden { display: none; }
    hr { border: none; border-top: 1px solid var(--border); margin: 1.5rem 0; }

    /* ── previous description card ── */
    .prev-card {
      background: #12102a; border: 1px solid #3b2f6e;
      border-radius: 12px; padding: 1.2rem 1.4rem; margin-bottom: 1.5rem;
    }
    .prev-card-header {
      display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 0.6rem;
    }
    .prev-card-title {
      font-size: 0.72rem; font-weight: 700; text-transform: uppercase;
      letter-spacing: 0.07em; color: #a78bfa;
    }
    .prev-date-badge {
      font-size: 0.7rem; color: #7c3aed; background: #2e1065;
      border-radius: 4px; padding: 0.15rem 0.5rem;
    }
    .prev-snippet {
      font-size: 0.82rem; color: #9ca3af; line-height: 1.55;
      margin-bottom: 0.9rem;
      display: -webkit-box; -webkit-line-clamp: 3;
      -webkit-box-orient: vertical; overflow: hidden;
    }
    .prev-actions { display: flex; gap: 0.6rem; align-items: center; }
    .toggle-row {
      display: flex; align-items: center; gap: 0.6rem;
      font-size: 0.8rem; color: #c4b5fd; cursor: pointer;
    }
    .toggle-row input[type="checkbox"] {
      width: 16px; height: 16px; accent-color: #a78bfa;
      cursor: pointer; flex-shrink: 0;
    }
    .btn-prev-use {
      padding: 0.4rem 0.85rem; background: #3b0764;
      border: 1px solid #7c3aed; border-radius: 6px;
      color: #c4b5fd; font-size: 0.78rem; cursor: pointer;
      transition: background 0.15s;
    }
    .btn-prev-use:hover { background: #4c1d95; }

    /* ── multi-day toggle & panel ── */
    .checkbox-row {
      display: flex; align-items: center; gap: 0.75rem;
      margin-bottom: 1.5rem; background: var(--bg);
      border: 1px solid var(--border); border-radius: 8px; padding: 0.75rem 1rem;
    }
    .checkbox-row input[type="checkbox"] {
      width: 18px; height: 18px; accent-color: var(--accent);
      cursor: pointer; flex-shrink: 0;
    }
    .checkbox-label { font-size: 0.875rem; color: #cbd5e1; cursor: pointer; }
    .multiday-panel {
      background: #12102a; border: 1px solid #3b2f6e;
      border-radius: 10px; padding: 1.2rem; margin-bottom: 1.5rem;
    }
    .multiday-panel .panel-title {
      font-size: 0.75rem; font-weight: 700; text-transform: uppercase;
      letter-spacing: 0.06em; color: #a78bfa; margin-bottom: 1rem;
    }

    /* ── weekend section ── */
    .weekend-section {
      background: #1e1b2e; border: 1px solid #3b2f6e;
      border-radius: 10px; padding: 1.2rem; margin-bottom: 1.5rem;
    }
    .weekend-section .section-title {
      font-size: 0.75rem; font-weight: 700; text-transform: uppercase;
      letter-spacing: 0.06em; color: #a78bfa; margin-bottom: 1rem;
    }
    .radio-group { display: flex; flex-direction: column; gap: 0.5rem; }
    .radio-item {
      display: flex; align-items: center; gap: 0.6rem;
      padding: 0.5rem 0.75rem; border-radius: 6px;
      cursor: pointer; transition: background 0.15s;
    }
    .radio-item:hover { background: #2d2b3d; }
    .radio-item input[type="radio"] {
      accent-color: #a78bfa; width: 15px; height: 15px; flex-shrink: 0;
    }
    .radio-item span { font-size: 0.875rem; color: #c4b5fd; }

    /* ── buttons ── */
    .submit-btn {
      width: 100%; padding: 0.85rem;
      background: linear-gradient(135deg, var(--accent), var(--accent2));
      border: none; border-radius: 10px; color: #fff;
      font-size: 0.95rem; font-weight: 700; cursor: pointer;
      transition: opacity 0.2s, transform 0.1s; margin-top: 0.5rem;
    }
    .submit-btn:hover { opacity: 0.9; transform: translateY(-1px); }
    .submit-btn:active { transform: translateY(0); }
    .submit-btn:disabled { opacity: 0.5; cursor: not-allowed; transform: none; }

    /* ── progress banner (multi-day) ── */
    .progress-banner {
      background: #1c1a08; border: 1px solid #854d0e;
      border-radius: 12px; padding: 1.2rem 1.4rem; margin-bottom: 2rem;
    }
    .progress-banner .task-name { font-size: 1rem; font-weight: 700; color: #fbbf24; margin-bottom: 0.5rem; }
    .progress-row { display: flex; align-items: center; gap: 1rem; margin-bottom: 0.75rem; }
    .day-badge { background: #92400e; color: #fde68a; border-radius: 6px; padding: 0.25rem 0.65rem; font-size: 0.8rem; font-weight: 700; white-space: nowrap; }
    .progress-bar-wrap { flex: 1; background: #292524; border-radius: 999px; height: 8px; overflow: hidden; }
    .progress-bar-fill { height: 100%; background: linear-gradient(90deg,#f59e0b,#fbbf24); border-radius: 999px; }
    .progress-pct { font-size: 0.75rem; color: #d97706; white-space: nowrap; }
    .preview-section { background: #111827; border: 1px solid #1f2937; border-radius: 10px; padding: 1rem 1.2rem; margin-bottom: 1.5rem; }
    .preview-section .preview-title { font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.07em; color: #6b7280; margin-bottom: 0.6rem; }
    .preview-text { font-size: 0.85rem; color: #9ca3af; line-height: 1.6; max-height: 100px; overflow: hidden; -webkit-mask-image: linear-gradient(to bottom, black 60%, transparent 100%); }
    .btn-row { display: flex; gap: 0.75rem; margin-top: 0.5rem; }
    .amber-btn { flex: 1; padding: 0.85rem; background: linear-gradient(135deg,#f59e0b,#d97706); border: none; border-radius: 10px; color: #1c1917; font-size: 0.95rem; font-weight: 700; cursor: pointer; transition: opacity 0.2s; }
    .amber-btn:hover { opacity: 0.9; }
    .cancel-btn { padding: 0.85rem 1.2rem; background: transparent; border: 1px solid #3f3f46; border-radius: 10px; color: #71717a; font-size: 0.875rem; cursor: pointer; transition: all 0.2s; }
    .cancel-btn:hover { border-color: var(--red); color: var(--red); }

    /* ── running phase ── */
    #logBox {
      background: #09090d; border: 1px solid #1e293b;
      border-radius: 10px; padding: 1rem 1.2rem;
      height: 340px; overflow-y: auto;
      font-family: 'Consolas', 'Courier New', monospace;
      font-size: 0.78rem; line-height: 1.7; color: #94a3b8;
    }
    .log-line { margin: 0; white-space: pre-wrap; word-break: break-word; }
    .log-ok   { color: #4ade80; }
    .log-warn { color: #fbbf24; }
    .log-err  { color: #f87171; }
    .log-phase{ display: none; }
    .pulse { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #6366f1; animation: pulse 1.2s infinite; margin-right: 6px; }
    @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:0.3} }

    /* ── preview phase ── */
    .section-card {
      background: #0f1117; border: 1px solid #2d3148;
      border-radius: 10px; padding: 1.2rem 1.4rem; margin-bottom: 1rem;
    }
    .section-label {
      font-size: 0.7rem; font-weight: 700; text-transform: uppercase;
      letter-spacing: 0.07em; color: var(--muted); margin-bottom: 0.5rem;
    }
    .section-body { font-size: 0.85rem; color: #cbd5e1; line-height: 1.65; }
    .char-count { font-size: 0.7rem; color: var(--muted); margin-top: 0.4rem; text-align: right; }
    .meta-row {
      display: flex; gap: 0.6rem; flex-wrap: wrap; margin-bottom: 1.5rem;
    }
    .meta-chip {
      background: #1e293b; border: 1px solid #334155;
      border-radius: 6px; padding: 0.25rem 0.65rem;
      font-size: 0.75rem; color: var(--subtle);
    }
    .confirm-btns { display: flex; gap: 0.75rem; margin-top: 1rem; }
    .btn-submit { flex: 2; padding: 0.9rem; background: linear-gradient(135deg,var(--green),#16a34a); border: none; border-radius: 10px; color: #fff; font-size: 0.95rem; font-weight: 700; cursor: pointer; }
    .btn-submit:hover { opacity: 0.9; }
    .btn-regen  { flex: 1; padding: 0.9rem; background: transparent; border: 1px solid #334155; border-radius: 10px; color: var(--subtle); font-size: 0.875rem; cursor: pointer; }
    .btn-regen:hover  { border-color: var(--amber); color: var(--amber); }
    .btn-cancel { padding: 0.9rem 1rem; background: transparent; border: 1px solid #334155; border-radius: 10px; color: var(--muted); font-size: 0.875rem; cursor: pointer; }
    .btn-cancel:hover { border-color: var(--red); color: var(--red); }

    /* ── done phase ── */
    .done-banner {
      background: #0d2218; border: 1px solid #166534;
      border-radius: 12px; padding: 2rem; text-align: center;
      margin-bottom: 1.5rem;
    }
    .done-icon { font-size: 2.5rem; margin-bottom: 0.75rem; }
    .done-title { font-size: 1.1rem; font-weight: 700; color: var(--green); margin-bottom: 0.4rem; }
    .done-sub   { font-size: 0.85rem; color: #86efac; }
    .done-meta  { background: #052e16; border: 1px solid #166534; border-radius: 8px; padding: 0.9rem 1.2rem; }
    .done-meta-row { display: flex; justify-content: space-between; font-size: 0.82rem; color: #4ade80; padding: 0.25rem 0; }
    .done-meta-row span:first-child { color: #86efac; }
  </style>
</head>
<body>
<div class="card" id="mainCard">

  <!-- ════════════════════════════════════════════════════════ -->
  <!--  PHASE: INPUT                                           -->
  <!-- ════════════════════════════════════════════════════════ -->
  <div class="phase active" id="phase-input">

    <div class="header">
      <div class="header-icon icon-input">📓</div>
      <div>
        <h1>VTU Diary Automation <span style="color:var(--muted);font-size:0.8rem">v4.0</span></h1>
        <div class="subtitle">Fill in context — all processing happens right here</div>
      </div>
    </div>

    <div class="date-badge" id="dateBadge">Loading date…</div>

    <!-- Previous description card (shown only when file exists) -->
    <div id="prevCard" class="prev-card hidden">
      <div class="prev-card-header">
        <span class="prev-card-title">📌 Previous Diary Entry</span>
        <span class="prev-date-badge" id="prevDateBadge">—</span>
      </div>
      <div class="prev-snippet" id="prevSnippet"></div>
      <div class="prev-actions">
        <label class="toggle-row">
          <input type="checkbox" id="usePrevDescCheck" checked/>
          Use as AI context (recommended)
        </label>
        <button type="button" class="btn-prev-use" id="btnPrevContinue">
          Try to continue with previous description
        </button>
      </div>
    </div>

    <!-- Multi-day active plan banner -->
    <div id="multidayActiveBanner" class="hidden">
      <div class="progress-banner">
        <div class="task-name" id="bannerTaskName">—</div>
        <div class="progress-row">
          <div class="day-badge" id="bannerDayBadge">—</div>
          <div class="progress-bar-wrap">
            <div class="progress-bar-fill" id="bannerProgress" style="width:0%"></div>
          </div>
          <div class="progress-pct" id="bannerPct">0%</div>
        </div>
        <div style="font-size:0.75rem;color:#78716c;" id="bannerRef"></div>
      </div>
      <div class="preview-section">
        <div class="preview-title">📄 Pre-generated Work Summary</div>
        <div class="preview-text" id="bannerPreview"></div>
      </div>
      <input type="hidden" id="multiday_continue" value="true"/>
    </div>

    <!-- Weekend selector (shown if next_date is weekend) -->
    <div id="weekendSection" class="weekend-section hidden">
      <div class="section-title">🗓 Weekend Detected — Choose Entry Mode</div>
      <div class="radio-group">
        <label class="radio-item">
          <input type="radio" name="weekend_mode" value="extend_friday" checked/>
          <span>Extend / continue Friday's topic</span>
        </label>
        <label class="radio-item">
          <input type="radio" name="weekend_mode" value="fresh"/>
          <span>Generate fresh new content</span>
        </label>
        <label class="radio-item">
          <input type="radio" name="weekend_mode" value="skip"/>
          <span>Skip — no entry for this day</span>
        </label>
      </div>
    </div>

    <!-- Main fields -->
    <div class="field">
      <label>Today's Work / Tasks</label>
      <textarea id="daily_work" rows="4"
        placeholder="e.g. Implemented ViewModel for ProductList screen, connected to Room DB via repository pattern, handled loading/error states with StateFlow…"></textarea>
    </div>

    <div class="field">
      <label>Reference Link <span class="opt">(optional)</span></label>
      <input type="url" id="reference_url" placeholder="https://developer.android.com/…"/>
    </div>

    <hr/>

    <!-- Multi-day toggle (only when no plan active) -->
    <div id="multiDayToggleArea">
      <div class="checkbox-row">
        <input type="checkbox" id="multiDayToggle"/>
        <label class="checkbox-label" for="multiDayToggle">
          This task spans multiple days (generates all days at once — saves plan for future runs)
        </label>
      </div>
      <div id="multiDayFields" class="hidden multiday-panel">
        <div class="panel-title">📅 Multi-Day Task Details</div>
        <div class="field">
          <label>Task / Feature Name</label>
          <input type="text" id="multi_day_task_name" placeholder="e.g. Retrofit + REST API Integration"/>
        </div>
        <div class="row2">
          <div class="field">
            <label>Total Days</label>
            <input type="number" id="multi_day_total" min="2" max="10" value="4"/>
          </div>
          <div class="field">
            <label>This is Day #</label>
            <input type="number" id="multi_day_start_day" min="1" max="10" value="1"/>
          </div>
        </div>
        <div class="field" style="margin-bottom:0">
          <label>Overall Goal <span class="opt">(achieved by final day)</span></label>
          <input type="text" id="multi_day_goal" placeholder="e.g. Fully working API layer with error handling"/>
        </div>
      </div>
    </div>

    <div class="field">
      <label>Specific Blockers / Issues <span class="opt">(optional)</span></label>
      <input type="text" id="blockers_hint" placeholder="e.g. Gradle sync conflict, Room migration error…"/>
    </div>

    <!-- Cancel plan button (only when plan active) -->
    <div id="cancelPlanArea" class="hidden" style="margin-bottom:1rem">
      <button type="button" class="cancel-btn" id="cancelPlanBtn" style="width:100%">
        🗑 Cancel Multi-Day Plan
      </button>
    </div>

    <button type="button" class="submit-btn" id="submitInputBtn">
      ✓ Generate Diary Entry
    </button>
  </div>

  <!-- ════════════════════════════════════════════════════════ -->
  <!--  PHASE: RUNNING                                         -->
  <!-- ════════════════════════════════════════════════════════ -->
  <div class="phase" id="phase-running">
    <div class="header">
      <div class="header-icon icon-run">⚙️</div>
      <div>
        <h1>Generating your diary entry…</h1>
        <div class="subtitle"><span class="pulse"></span>Live progress below</div>
      </div>
    </div>
    <div id="logBox"></div>
  </div>

  <!-- ════════════════════════════════════════════════════════ -->
  <!--  PHASE: PREVIEW                                         -->
  <!-- ════════════════════════════════════════════════════════ -->
  <div class="phase" id="phase-preview">
    <div class="header">
      <div class="header-icon icon-prev">📝</div>
      <div>
        <h1>Preview Generated Content</h1>
        <div class="subtitle">Review before submitting to the VTU portal</div>
      </div>
    </div>

    <div class="meta-row" id="previewMeta"></div>

    <div class="section-card">
      <div class="section-label">Work Summary</div>
      <div class="section-body" id="prevWorkSummary">—</div>
      <div class="char-count" id="prevWsLen"></div>
    </div>
    <div class="section-card">
      <div class="section-label">Learnings / Outcomes</div>
      <div class="section-body" id="prevLearnings">—</div>
      <div class="char-count" id="prevLrnLen"></div>
    </div>
    <div class="section-card">
      <div class="section-label">Blockers / Risks</div>
      <div class="section-body" id="prevBlockers">—</div>
      <div class="char-count" id="prevBlkLen"></div>
    </div>

    <div class="confirm-btns">
      <button class="btn-submit" id="btnSubmit">✅ Submit to VTU Portal</button>
      <button class="btn-regen"  id="btnRegen">🔄 Regenerate</button>
      <button class="btn-cancel" id="btnCancel">✕</button>
    </div>
  </div>

  <!-- ════════════════════════════════════════════════════════ -->
  <!--  PHASE: DONE                                            -->
  <!-- ════════════════════════════════════════════════════════ -->
  <div class="phase" id="phase-done">
    <div class="header">
      <div class="header-icon icon-done">🎉</div>
      <div>
        <h1>Diary Entry Complete!</h1>
        <div class="subtitle">Submitted to the VTU portal successfully</div>
      </div>
    </div>
    <div class="done-banner">
      <div class="done-icon">✅</div>
      <div class="done-title">Entry submitted successfully</div>
      <div class="done-sub" id="doneSubMsg">The browser will close shortly.</div>
    </div>
    <div class="done-meta" id="doneMeta"></div>
  </div>

</div><!-- .card -->

<script>
// ─── state from server ─────────────────────────────────────────────────────
const prevDescData    = {{ prev_desc_json | safe }};
const activePlanData  = {{ active_plan_json | safe }};
const isWeekend       = {{ is_weekend_json | safe }};

// ─── boot ──────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  // date badge
  const d = new Date();
  document.getElementById('dateBadge').textContent =
    d.toLocaleDateString('en-US', {weekday:'long', year:'numeric', month:'long', day:'numeric'});

  // previous description card
  if (prevDescData) {
    document.getElementById('prevCard').classList.remove('hidden');
    document.getElementById('prevDateBadge').textContent = prevDescData.date;
    document.getElementById('prevSnippet').textContent   = prevDescData.description;
  }

  // active multi-day plan banner
  if (activePlanData) {
    document.getElementById('multidayActiveBanner').classList.remove('hidden');
    document.getElementById('multiDayToggleArea').classList.add('hidden');
    document.getElementById('cancelPlanArea').classList.remove('hidden');
    const pct = Math.round((activePlanData.current_day - 1) / activePlanData.total_days * 100);
    document.getElementById('bannerTaskName').textContent = activePlanData.task_name;
    document.getElementById('bannerDayBadge').textContent =
      `Day ${activePlanData.current_day} of ${activePlanData.total_days}`;
    document.getElementById('bannerProgress').style.width = pct + '%';
    document.getElementById('bannerPct').textContent      = pct + '%';
    document.getElementById('bannerPreview').textContent  = activePlanData.work_summary_preview;
    if (activePlanData.reference_url)
      document.getElementById('bannerRef').textContent = '📎 ' + activePlanData.reference_url;
  }

  // weekend
  if (isWeekend) {
    document.getElementById('weekendSection').classList.remove('hidden');
  }

  // multi-day toggle
  document.getElementById('multiDayToggle').addEventListener('change', function() {
    document.getElementById('multiDayFields').classList.toggle('hidden', !this.checked);
  });

  // "Continue with previous description" button
  document.getElementById('btnPrevContinue').addEventListener('click', () => {
    const ta = document.getElementById('daily_work');
    if (prevDescData && prevDescData.description) {
      ta.value = `Continuing from previous session: ${prevDescData.description.substring(0, 200)}…`;
    }
  });

  // cancel plan
  document.getElementById('cancelPlanBtn').addEventListener('click', async () => {
    if (!confirm('Cancel the entire multi-day plan? Remaining pre-planned days will be deleted.')) return;
    await fetch('/cancel_plan', { method: 'POST' });
    switchPhase('running');
    startSSE();
  });

  // main submit
  document.getElementById('submitInputBtn').addEventListener('click', submitInput);

  // preview buttons
  document.getElementById('btnSubmit').addEventListener('click', () => sendConfirm('submit'));
  document.getElementById('btnRegen' ).addEventListener('click', () => sendConfirm('regenerate'));
  document.getElementById('btnCancel').addEventListener('click', () => sendConfirm('cancel'));
});

// ─── phase switching ────────────────────────────────────────────────────────
function switchPhase(p) {
  document.querySelectorAll('.phase').forEach(el => el.classList.remove('active'));
  const el = document.getElementById('phase-' + p);
  if (el) el.classList.add('active');
}

// ─── input submission ───────────────────────────────────────────────────────
async function submitInput() {
  const btn = document.getElementById('submitInputBtn');
  btn.disabled = true; btn.textContent = 'Sending…';

  const payload = {
    daily_work:           document.getElementById('daily_work').value,
    reference_url:        document.getElementById('reference_url').value,
    blockers_hint:        document.getElementById('blockers_hint').value,
    use_prev_desc:        document.getElementById('usePrevDescCheck').checked ? 'true' : 'false',
    multiday_continue:    activePlanData ? 'true' : 'false',
  };

  // weekend radio
  const wRadio = document.querySelector('input[name="weekend_mode"]:checked');
  if (wRadio) payload.weekend_mode = wRadio.value;

  // multi-day new plan fields
  if (!activePlanData && document.getElementById('multiDayToggle').checked) {
    payload.is_multi_day       = 'on';
    payload.multi_day_task_name = document.getElementById('multi_day_task_name').value;
    payload.multi_day_total     = document.getElementById('multi_day_total').value;
    payload.multi_day_start_day = document.getElementById('multi_day_start_day').value;
    payload.multi_day_goal      = document.getElementById('multi_day_goal').value;
  }

  await fetch('/submit', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify(payload)
  });

  switchPhase('running');
  startSSE();
}

// ─── SSE log streaming ──────────────────────────────────────────────────────
function startSSE() {
  const box = document.getElementById('logBox');
  const es  = new EventSource('/stream');

  es.onmessage = e => {
    const raw = e.data;

    // Phase transitions
    if (raw.startsWith('[PHASE:')) {
      const p = raw.replace('[PHASE:','').replace(']','').trim();
      if (p === 'preview') {
        loadPreview();
        switchPhase('preview');
        es.close();
      } else if (p === 'done') {
        switchPhase('done');
        es.close();
      }
      return;
    }

    // Colour coding
    let cls = 'log-line';
    if (raw.includes('✓') || raw.includes('✅') || raw.toLowerCase().includes('success'))
      cls += ' log-ok';
    else if (raw.includes('⚠') || raw.includes('WARNING'))
      cls += ' log-warn';
    else if (raw.includes('❌') || raw.includes('✗') || raw.toLowerCase().includes('error'))
      cls += ' log-err';

    const p = document.createElement('p');
    p.className = cls; p.textContent = raw;
    box.appendChild(p);
    box.scrollTop = box.scrollHeight;
  };

  es.onerror = () => { es.close(); };
}

// ─── preview loading ─────────────────────────────────────────────────────────
async function loadPreview() {
  const res  = await fetch('/preview_data');
  const data = await res.json();

  document.getElementById('prevWorkSummary').textContent = data.work_summary || '—';
  document.getElementById('prevLearnings'  ).textContent = data.learnings    || '—';
  document.getElementById('prevBlockers'   ).textContent = data.blockers     || '—';
  document.getElementById('prevWsLen' ).textContent = `${(data.work_summary||'').length} chars`;
  document.getElementById('prevLrnLen').textContent = `${(data.learnings   ||'').length} chars`;
  document.getElementById('prevBlkLen').textContent = `${(data.blockers    ||'').length} chars`;

  const meta = document.getElementById('previewMeta');
  meta.innerHTML = '';
  const chips = [
    data.date, `${data.hours} h`, ...(data.skills||[])
  ];
  chips.forEach(c => {
    const span = document.createElement('span');
    span.className = 'meta-chip'; span.textContent = c;
    meta.appendChild(span);
  });

  if (data.reference_url) {
    const span = document.createElement('span');
    span.className = 'meta-chip'; span.textContent = '🔗 ' + data.reference_url;
    meta.appendChild(span);
  }
}

// ─── confirm action ──────────────────────────────────────────────────────────
async function sendConfirm(choice) {
  document.getElementById('btnSubmit').disabled = true;
  document.getElementById('btnRegen' ).disabled = true;
  document.getElementById('btnCancel').disabled = true;

  if (choice === 'submit' || choice === 'cancel') {
    switchPhase('running');
    startSSE();
  } else if (choice === 'regenerate') {
    switchPhase('running');
    startSSE();
  }

  await fetch('/confirm', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ choice })
  });

  // Re-enable in case we come back to preview
  setTimeout(() => {
    document.getElementById('btnSubmit').disabled = false;
    document.getElementById('btnRegen' ).disabled = false;
    document.getElementById('btnCancel').disabled = false;
  }, 5000);
}

// ─── poll for done-phase data ────────────────────────────────────────────────
function pollStatus() {
  setInterval(async () => {
    const res  = await fetch('/status');
    const data = await res.json();
    if (data.phase === 'done') {
      // populate done card if data available
      const d = data.done_data || {};
      const meta = document.getElementById('doneMeta');
      if (d.date) {
        meta.innerHTML = `
          <div class="done-meta-row"><span>Date</span><span>${d.date}</span></div>
          <div class="done-meta-row"><span>Hours</span><span>${d.hours}</span></div>
          <div class="done-meta-row"><span>Skills</span><span>${(d.skills||[]).join(', ')}</span></div>
        `;
        if (d.multi_day_remaining > 0) {
          document.getElementById('doneSubMsg').textContent =
            `📅 Multi-day task: ${d.multi_day_remaining} day(s) remaining. Run tomorrow!`;
        }
      }
    }
  }, 1500);
}
pollStatus();
</script>
</body>
</html>
"""


# ──────────────────────────────────────────────────────────────────────────────
#  FLASK SERVER  (v4.0 — single instance, stays alive for full run)
# ──────────────────────────────────────────────────────────────────────────────

_user_inputs   = {}
_input_ready   = threading.Event()
_flask_app     = Flask(__name__)
_active_plan   = None   # set before starting server


@_flask_app.route("/")
def index():
    prev_desc   = load_previous_description()
    is_weekend  = _user_inputs.get("_is_weekend", False)

    # Build active plan summary for JS
    aplan_js = "null"
    if _active_plan:
        entry   = _active_plan["entries"][_active_plan["current_day"] - 1]
        pct     = int((_active_plan["current_day"] - 1) / _active_plan["total_days"] * 100)
        aplan_js = json.dumps({
            "task_name":        _active_plan["task_name"],
            "current_day":      _active_plan["current_day"],
            "total_days":       _active_plan["total_days"],
            "pct":              pct,
            "reference_url":    _active_plan.get("reference_url", ""),
            "work_summary_preview": entry["work_summary"][:400],
        })

    prev_js  = json.dumps(prev_desc) if prev_desc else "null"
    weekend_js = "true" if is_weekend else "false"

    return render_template_string(
        SPA_HTML,
        prev_desc_json   = prev_js,
        active_plan_json = aplan_js,
        is_weekend_json  = weekend_js,
    )


@_flask_app.route("/submit", methods=["POST"])
def submit():
    data = flask_request.get_json(force=True)
    _user_inputs.update(data)
    _input_ready.set()
    return jsonify({"status": "ok"})


@_flask_app.route("/cancel_plan", methods=["POST"])
def cancel_plan():
    _user_inputs["_cancel_plan"] = True
    _input_ready.set()
    return jsonify({"status": "ok"})


@_flask_app.route("/stream")
def stream():
    """SSE endpoint — streams _log_queue to browser."""
    def event_gen():
        while True:
            try:
                msg = _log_queue.get(timeout=30)
                yield f"data: {msg}\n\n"
            except queue.Empty:
                yield "data: \n\n"   # heartbeat
    return Response(event_gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


@_flask_app.route("/status")
def status():
    done_data = _preview_data.get("_done_data", {})
    return jsonify({"phase": _current_phase[0], "done_data": done_data})


@_flask_app.route("/preview_data")
def preview_data():
    return jsonify(_preview_data)


@_flask_app.route("/confirm", methods=["POST"])
def confirm():
    data = flask_request.get_json(force=True)
    _confirm_choice[0] = data.get("choice", "cancel")
    _confirm_event.set()
    return jsonify({"status": "ok"})


def _run_flask(port=5000):
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    _flask_app.run(port=port, debug=False, use_reloader=False, threaded=True)


def start_flask_server(next_date, active_plan=None):
    """
    Start Flask once. Browser opens once and stays open.
    Called from main() before anything else.
    """
    global _active_plan
    _active_plan = active_plan

    is_weekend = next_date.strftime('%A') in ('Saturday', 'Sunday')
    _user_inputs["_is_weekend"] = is_weekend
    _input_ready.clear()

    port = 5000
    t = threading.Thread(target=_run_flask, args=(port,), daemon=True)
    t.start()
    time.sleep(1.2)

    url = f"http://localhost:{port}"
    log(f"\n🌐 Opening browser → {url}")
    webbrowser.open(url)
    log("⏳ Waiting for form submission…")


def wait_for_input():
    _input_ready.wait()
    _input_ready.clear()
    log("✅ Form submitted!")
    return dict(_user_inputs)


def wait_for_confirm():
    """Block until browser sends submit/regenerate/cancel."""
    _confirm_event.clear()
    _confirm_event.wait()
    choice = _confirm_choice[0]
    _confirm_choice[0] = None
    return choice


# ──────────────────────────────────────────────────────────────────────────────
#  REFERENCE URL SCRAPING
# ──────────────────────────────────────────────────────────────────────────────

def extract_topics_from_url(url_str):
    if not url_str or not url_str.strip().startswith("http"):
        return None
    try:
        log(f"\n🔗 Extracting topics from: {url_str}")
        headers = {"User-Agent": "Mozilla/5.0 (compatible; DiaryBot/2.0)"}
        resp = requests.get(url_str.strip(), headers=headers, timeout=10)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
            tag.decompose()

        topics = []
        for h in soup.find_all(["h1", "h2", "h3"], limit=12):
            t = h.get_text(strip=True)
            if t and 3 < len(t) < 120:
                topics.append(t)
        for code in soup.find_all(["code", "strong", "b"], limit=30):
            t = code.get_text(strip=True)
            if t and 3 < len(t) < 60:
                topics.append(t)

        seen, unique = set(), []
        for t in topics:
            if t.lower() not in seen:
                seen.add(t.lower())
                unique.append(t)

        page_text = soup.get_text(separator=" ", strip=True)
        snippet   = " ".join(page_text.split())[:300]
        result    = (f"Extracted topics: {', '.join(unique[:18])}\n"
                     f"Page snippet: {snippet}")
        log(f"   ✓ Extracted {len(unique)} topics")
        return result
    except Exception as e:
        log(f"   ⚠ Could not extract topics: {e}")
        return f"Reference URL provided: {url_str} (fetch failed)"


# ──────────────────────────────────────────────────────────────────────────────
#  FORBIDDEN PHRASES BLOCK  (shared by both prompt builders)
# ──────────────────────────────────────────────────────────────────────────────

FORBIDDEN_BLOCK = """
ABSOLUTELY FORBIDDEN — never use any of these phrases or constructs:
- "Right now, work centers on…"
- "Behind the scenes…"
- "Currently, the focus is on…"
- "At this stage…", "At the moment…"
- "This session saw…", "The session explored…"
- Any time-of-day reference ("in the morning", "during the day", "this afternoon")
- Narrating struggle attempts ("tried X then got error Y, then tried Z")

REQUIRED sentence starters — use varied combinations:
- "Implemented [feature] using [technology/pattern]."
- "Fixed [issue] by [method]."
- "Configured [component] to [achieve goal]."
- "Resolved [error] using [approach]."
- "Integrated [X] with [Y] via [mechanism]."
- "Refactored [module] to [improvement]."
- "Encountered [problem] and resolved it using [approach]."
- "Established [setup] to enable [capability]."
- "Applied [pattern] to address [requirement]."
"""

# ──────────────────────────────────────────────────────────────────────────────
#  AI CONTENT GENERATION  —  single day
# ──────────────────────────────────────────────────────────────────────────────

def _build_prompt_single(date, day_name, user_inputs,
                          previous_entry_context=None,
                          reference_context=None):
    daily_work    = user_inputs.get("daily_work", "").strip()
    blockers_hint = user_inputs.get("blockers_hint", "").strip()
    weekend_mode  = user_inputs.get("weekend_mode", "")
    use_prev_desc = user_inputs.get("use_prev_desc", "true") != "false"

    work_ctx    = (f"\n\nActual tasks performed:\n{daily_work}\n"
                   f"Base the Work Summary primarily on these tasks."
                   if daily_work else "")

    ref_ctx     = (f"\n\nReference material:\n{reference_context}\n"
                   f"Integrate relevant topics naturally."
                   if reference_context else "")

    blocker_ctx = (f"\n\nKnown blocker/issue: {blockers_hint}. "
                   f"Build the Blockers section around this."
                   if blockers_hint else "")

    prev_ctx    = ""
    if previous_entry_context and use_prev_desc:
        prev_ctx = (f"\n\nPrevious diary entry (for continuity):\n"
                    f"{previous_entry_context[:600]}\n"
                    f"Continue the technical narrative logically — "
                    f"same feature area, next step in progression.")

    weekend_note = {
        "extend_friday": ("\n\nNote: Weekend entry. Extend or reinforce the previous "
                          "weekday's work — revision, documentation, or consolidation."),
        "fresh":         ("\n\nNote: Weekend entry with fresh content. "
                          "Choose a related but distinct Android topic."),
    }.get(weekend_mode, "")

    return f"""You are writing an internship diary entry for an Android development student at MindMatrix.

Date: {date.strftime('%B %d, %Y')} ({day_name}){work_ctx}{ref_ctx}{blocker_ctx}{prev_ctx}{weekend_note}

Write exactly THREE sections. Each section must be approximately 800 characters (~130-140 words).

TONE AND STYLE — CRITICAL:
- Formal, academic, declarative. Third-person or passive voice.
- NEVER: "Today I did", "This morning", "I worked on", "I learned", "I explored".
- USE: "Implementation of X was carried out", "Examination of X revealed",
  "Configuration of Y required", "Integration of Z was completed".
- Use precise technical adjectives: structured, modular, lifecycle-aware, reactive,
  stateful, composable, asynchronous, coroutine-scoped, idiomatic.
- Plain paragraphs only — no bullet points, no markdown, no section headings.
{FORBIDDEN_BLOCK}
SECTION 1 — WORK SUMMARY (~800 chars):
Specific Android work done. Mention concrete APIs/patterns: Jetpack Compose, Kotlin,
MVVM, ViewModel, StateFlow, Room, Retrofit, Navigation, LazyColumn, etc.

SECTION 2 — LEARNINGS/OUTCOMES (~800 chars):
At least 2 technical insights. Explain why they matter for Android development.

SECTION 3 — BLOCKERS/RISKS (~800 chars):
A challenge encountered and how it was resolved. If minor, describe a build warning,
tricky concept, or config problem and its resolution.

Return ONLY a valid JSON object — no markdown fences, no explanation:
{{
  "work_summary": "paragraph ~800 chars",
  "learnings":    "paragraph ~800 chars",
  "blockers":     "paragraph ~800 chars"
}}"""


def generate_ai_content(date, day_name, user_inputs, previous_entry_context=None):
    log(f"\n🤖 Generating content with {GEMINI_MODEL}…")

    ref_url  = user_inputs.get("reference_url", "").strip()
    ref_ctx  = extract_topics_from_url(ref_url) if ref_url else None
    prompt   = _build_prompt_single(date, day_name, user_inputs,
                                    previous_entry_context, ref_ctx)
    try:
        client   = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model   = GEMINI_MODEL,
            contents= prompt,
            config  = types.GenerateContentConfig(
                temperature=0.75, top_p=0.9, top_k=40, max_output_tokens=1800,
            ),
        )

        text = response.text.strip()
        if text.startswith("```json"): text = text[7:]
        elif text.startswith("```"):   text = text[3:]
        if text.endswith("```"):       text = text[:-3]

        content = json.loads(text.strip())
        for key in ('work_summary', 'learnings', 'blockers'):
            log(f"   ✓ {key}: {len(content.get(key, ''))} chars")
        log("✅ Content generated!")
        return content

    except json.JSONDecodeError as e:
        log(f"⚠ JSON parse error: {e} — using fallback")
        return _fallback_content()
    except Exception as e:
        log(f"⚠ Gemini error: {e} — using fallback")
        return _fallback_content()


# ──────────────────────────────────────────────────────────────────────────────
#  AI CONTENT GENERATION  —  multi-day plan
# ──────────────────────────────────────────────────────────────────────────────

def generate_multi_day_plan(user_inputs, previous_entry_context=None):
    task_name  = user_inputs.get("multi_day_task_name", "Android feature").strip()
    total_days = int(user_inputs.get("multi_day_total", 4) or 4)
    start_day  = int(user_inputs.get("multi_day_start_day", 1) or 1)
    goal       = user_inputs.get("multi_day_goal", "").strip()
    ref_url    = user_inputs.get("reference_url", "").strip()
    daily_work = user_inputs.get("daily_work", "").strip()

    log(f"\n🤖 Generating multi-day plan: '{task_name}' "
        f"({total_days} days, starting Day {start_day})…")

    ref_ctx = extract_topics_from_url(ref_url) if ref_url else None

    if total_days == 2:
        stages = ["initial setup and scaffolding", "full implementation and testing"]
    elif total_days == 3:
        stages = ["initial setup and scaffolding",
                  "core implementation",
                  "testing, edge cases, and polish"]
    elif total_days == 4:
        stages = ["project setup, dependency configuration, and initial scaffolding",
                  "core implementation of the primary feature",
                  "integration testing, error handling, and edge cases",
                  "UI polish, documentation, and final review"]
    elif total_days == 5:
        stages = ["environment setup and dependency configuration",
                  "foundational implementation and data layer",
                  "UI layer and ViewModel wiring",
                  "error handling, edge cases, and testing",
                  "code review, optimisation, and final polish"]
    else:
        stages = [f"Day {i+1} progression" for i in range(total_days)]

    relevant_stages = stages[start_day - 1:]
    ref_section   = (f"\n\nReference material:\n{ref_ctx}\nUse these topics naturally."
                     if ref_ctx else "")
    goal_section  = (f"\n\nFinal goal by Day {total_days}: {goal}" if goal else "")
    work_section  = (f"\n\nDay {start_day} actual tasks: {daily_work}" if daily_work else "")
    prev_section  = (f"\n\nContext from last diary entry (for continuity):\n"
                     f"{previous_entry_context[:500]}"
                     if previous_entry_context else "")

    days_json = "\n".join(
        f'  {{ "day": {start_day + i}, '
        f'"work_summary": "...", "learnings": "...", "blockers": "..." }}'
        for i in range(len(relevant_stages))
    )
    stage_lines = "\n".join(
        f"  Day {start_day + i}: Focus on {s}"
        for i, s in enumerate(relevant_stages)
    )

    prompt = f"""You are planning a multi-day internship diary for an Android development student at MindMatrix.

Task: {task_name}
Days to generate: Day {start_day} through Day {total_days} ({len(relevant_stages)} entries){goal_section}{ref_section}{work_section}{prev_section}

Each day has a specific focus:
{stage_lines}

For EACH day write THREE sections of ~800 characters each (~130-140 words):
  work_summary — what was done that day (specific to that day's stage)
  learnings    — 2+ technical insights from that day's work
  blockers     — a challenge or minor issue encountered and its resolution

CRITICAL CONTINUITY RULES:
- Each day must build logically on the previous day.
- Day 1 sets up; Day 2 builds on that setup; Day 3 tests what Day 2 built; etc.
- Do NOT repeat the same content across days.
- Use progression words: "Building on the configuration established...",
  "With the repository layer completed...", "Following the integration test results..."

TONE (same rules as always):
- Formal, academic, declarative. NO "Today I did", NO first-person task narration.
- USE: "Implementation of X was carried out", "Examination revealed".
- Plain paragraphs only — no bullets, no markdown.
{FORBIDDEN_BLOCK}
Return ONLY valid JSON — no fences, no explanation:
{{
  "entries": [
{days_json}
  ]
}}"""

    try:
        client   = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model   = GEMINI_MODEL,
            contents= prompt,
            config  = types.GenerateContentConfig(
                temperature=0.75, top_p=0.9, top_k=40,
                max_output_tokens=500 * total_days + 500,
            ),
        )

        text = response.text.strip()
        if text.startswith("```json"): text = text[7:]
        elif text.startswith("```"):   text = text[3:]
        if text.endswith("```"):       text = text[:-3]

        data    = json.loads(text.strip())
        entries = data.get("entries", [])
        log(f"   ✓ Generated {len(entries)} entries")
        return entries

    except json.JSONDecodeError as e:
        log(f"⚠ JSON parse error in multi-day generation: {e}")
        log("   ↩ Falling back to per-day generation…")
        entries = []
        for i, stage in enumerate(relevant_stages):
            day_num = start_day + i
            fake    = dict(user_inputs)
            fake["daily_work"] = f"Day {day_num}: {stage} for {task_name}"
            content = generate_ai_content(
                datetime.now() + timedelta(days=i),
                (datetime.now() + timedelta(days=i)).strftime('%A'),
                fake, previous_entry_context if i == 0 else None,
            )
            content["day"] = day_num
            content["submitted"] = False
            entries.append(content)
        return entries

    except Exception as e:
        log(f"⚠ Gemini multi-day error: {e}")
        return []


# ──────────────────────────────────────────────────────────────────────────────
#  FALLBACK CONTENT
# ──────────────────────────────────────────────────────────────────────────────

def _fallback_content():
    options = [
        {
            'work_summary': (
                "Implementation of the navigation component proceeded using Jetpack Compose's NavHost "
                "and composable route definitions. Screens for the home, detail, and settings destinations "
                "were registered within the NavGraph, with argument passing between destinations handled "
                "via JSON serialisation using Gson for non-primitive types. Concurrently, UI components "
                "were updated to align with Material Design 3 specifications — Card, Button, and "
                "TopAppBar elements were replaced with their M3 equivalents. Color token assignments "
                "and typography scale configurations were adjusted to follow the updated design system. "
                "Navigation flow across all major screens was verified functional, and visual consistency "
                "across the application was confirmed through manual UI review."
            ),
            'learnings': (
                "Examination of Jetpack Compose's navigation internals revealed that the NavController "
                "maintains the back stack and maps composable destinations to route strings registered "
                "in the NavHost. Understanding argument passing via NavBackStackEntry clarified the "
                "importance of type-safe navigation approaches. The state hoisting pattern — lifting "
                "UI state to a shared ancestor composable — was reinforced as a mechanism for keeping "
                "leaf composables stateless and independently testable. Investigation of Material "
                "Design 3 theming clarified how dynamic colors are applied through the MaterialTheme "
                "object, enabling consistent styling without manual color assignments at each call site."
            ),
            'blockers': (
                "A Gradle sync failure was encountered due to a version conflict between two dependencies "
                "sharing a common transitive library at incompatible versions. Resolved by introducing "
                "an explicit version constraint via a resolutionStrategy block in the module-level "
                "build.gradle file. Synchronisation completed without errors following this intervention. "
                "Additionally, deprecation warnings relating to View-based APIs from older SDK versions "
                "were logged for scheduled cleanup and do not affect current functionality."
            )
        },
        {
            'work_summary': (
                "Refactoring of the application to conform to the MVVM architecture pattern was the "
                "primary focus. ViewModel classes were created for the main feature screens and all "
                "business logic was relocated out of composable functions. The UI layer now observes "
                "reactive state exclusively through StateFlow instances exposed by each ViewModel, "
                "collected inside composables via the collectAsState extension. A repository layer "
                "was introduced to abstract the data source, decoupling the ViewModel from specific "
                "data implementation details. Asynchronous operations within ViewModels were handled "
                "using coroutines scoped to viewModelScope, demonstrating clear separation of concerns "
                "between presentation and data layers."
            ),
            'learnings': (
                "Working through the MVVM refactor produced clarity on why ViewModels survive "
                "configuration changes — their lifecycle is scoped to the activity or fragment, "
                "not the composable recomposition cycle, preventing state loss during screen rotation. "
                "The distinction between StateFlow and SharedFlow was examined: StateFlow holds a "
                "current value and replays it to new collectors, making it appropriate for UI state "
                "representation. Structured concurrency concepts were reinforced — viewModelScope "
                "automatically cancels running coroutines when the ViewModel is cleared, preventing "
                "memory leaks from dangling async operations."
            ),
            'blockers': (
                "Selection of the appropriate coroutine scope presented an initial complication. "
                "Use of GlobalScope for a network operation generated a lint warning regarding "
                "potential memory leaks. Migration to viewModelScope resolved the warning and aligned "
                "the coroutine's lifecycle with the ViewModel, ensuring automatic cancellation on "
                "ViewModel clearance. A secondary concern arose around the distinction between "
                "remember and rememberSaveable in Compose — the latter persists state across "
                "process death, while the former survives only recompositions."
            )
        },
    ]
    return random.choice(options)


# ──────────────────────────────────────────────────────────────────────────────
#  CLEVERHUMANIZER
# ──────────────────────────────────────────────────────────────────────────────

def setup_humanizer_driver():
    log("Setting up Humanizer browser with clipboard permissions…")
    options = Options()
    options.add_argument("--enable-features=ClipboardAPI")
    options.add_argument(
        f"--unsafely-treat-insecure-origin-as-secure={HUMANIZER_URL}"
    )
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    options.add_experimental_option("prefs", {
        "profile.default_content_setting_values.clipboard": 1,
        "profile.content_settings.exceptions.clipboard": {
            HUMANIZER_URL: {"setting": 1}
        },
    })
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-notifications")
    driver = webdriver.Chrome(options=options)
    driver.maximize_window()
    return driver


def _set_simple_academic_style(driver_h, wait):
    for attempt in range(1, 4):
        try:
            style_btn = wait.until(
                EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, "button.dropdown-toggle.dark-bg")
                )
            )
            current = driver_h.execute_script(
                "var s = arguments[0].querySelector('.wStyle');"
                "return s ? s.textContent.trim() : '';",
                style_btn
            )
            log(f"   ℹ Attempt {attempt}: style = '{current}'")
            if "Simple Academic" in current or current == "Academic":
                log("   ✓ 'Simple Academic' already active")
                return True

            try:
                style_btn.click()
            except Exception:
                driver_h.execute_script("arguments[0].click();", style_btn)
            time.sleep(1.0)

            option = None
            for sel in [
                "div.w-option[data-value='academic']",
                "div.w-option[data-value='simple-academic']",
                "div.w-option[data-value='simple_academic']",
                "[data-value*='academic']",
            ]:
                try:
                    option = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, sel)))
                    break
                except Exception:
                    pass

            if not option:
                try:
                    option = wait.until(EC.element_to_be_clickable((
                        By.XPATH,
                        "//*[contains(@class,'w-option') and "
                        "(contains(translate(text(),'ABCDEFGHIJKLMNOPQRSTUVWXYZ',"
                        "'abcdefghijklmnopqrstuvwxyz'),'academic'))]"
                    )))
                except Exception:
                    pass

            if not option:
                log(f"   ⚠ Academic option not found on attempt {attempt}")
                try: style_btn.click()
                except Exception: pass
                time.sleep(0.5)
                continue

            try: option.click()
            except Exception: driver_h.execute_script("arguments[0].click();", option)
            time.sleep(1.0)

            try:
                btn2 = driver_h.find_element(By.CSS_SELECTOR, "button.dropdown-toggle.dark-bg")
                new_style = driver_h.execute_script(
                    "var s = arguments[0].querySelector('.wStyle');"
                    "return s ? s.textContent.trim() : '';", btn2
                )
            except Exception:
                new_style = ""

            if "Simple Academic" in new_style or "Academic" in new_style:
                log(f"   ✓ 'Simple Academic' confirmed (attempt {attempt})")
                return True

            log(f"   ⚠ Style shows '{new_style}' — retrying…")
            time.sleep(0.8)

        except Exception as e:
            log(f"   ⚠ Style error attempt {attempt}: {e}")
            time.sleep(0.8)

    log("   ⚠ Could not confirm 'Simple Academic' after 3 attempts — proceeding")
    return False


def humanize_with_cleverhumanizer(driver_h, text, field_name):
    try:
        log(f"\n   🔄 Humanizing {field_name}…")
        wait = WebDriverWait(driver_h, 20)

        if HUMANIZER_URL not in driver_h.current_url:
            driver_h.get(HUMANIZER_URL)
            time.sleep(3)

        driver_h.execute_script("window.scrollBy(0, 300);")
        time.sleep(1)

        log("   🎓 Setting 'Simple Academic'…")
        _set_simple_academic_style(driver_h, wait)

        log(f"   📝 Pasting text ({len(text)} chars)…")
        try:
            editor = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "div.ql-editor[contenteditable='true']")
            ))
            editor.click(); time.sleep(0.5)
            driver_h.execute_script("arguments[0].innerHTML = '';", editor)
            time.sleep(0.3)
            escaped = (text.replace("\\", "\\\\").replace("'", "\\'")
                           .replace("\n", "\\n").replace('"', '\\"'))
            driver_h.execute_script(
                f"arguments[0].innerHTML = '<p>{escaped}</p>';", editor
            )
            time.sleep(0.8)
        except Exception as e:
            log(f"   ⚠ Paste failed: {e}")
            return text

        log("   🎓 Re-verifying style…")
        _set_simple_academic_style(driver_h, wait)

        log("   🚀 Clicking Humanize AI…")
        try:
            btn = wait.until(EC.element_to_be_clickable((
                By.CSS_SELECTOR,
                "button.submitQuill[data-rewrite-provider='external'],"
                "button.downloadLink.submitQuill"
            )))
            btn.click()
        except Exception as e:
            log(f"   ⚠ Humanize button error: {e}")
            return text

        log("   ⏳ Waiting 15 s for humanization…")
        time.sleep(15)

        log("   📋 Copying result…")
        try:
            driver_h.execute_script("window.scrollBy(0, 400);")
            time.sleep(1)
            copy_btn = wait.until(EC.element_to_be_clickable((
                By.CSS_SELECTOR,
                "button.btn-close[data-target='text'][aria-label='Copy Text'],"
                "button[title='Copy Text']"
            )))
            copy_btn.click(); time.sleep(2)

            humanized = driver_h.execute_script("""
                return new Promise(resolve => {
                    navigator.clipboard.readText()
                        .then(t => resolve(t))
                        .catch(() => resolve(null));
                });
            """)

            if humanized and len(humanized) > 50:
                log(f"   ✓ {field_name} humanized ({len(humanized)} chars)")
                return humanized

            try:
                out = driver_h.find_element(By.CSS_SELECTOR, "div.ql-editor.output-editor")
                out_text = out.text.strip()
                if out_text and len(out_text) > 50:
                    log(f"   ✓ Got from output div ({len(out_text)} chars)")
                    return out_text
            except Exception:
                pass

            log("   ⚠ No humanized text retrieved — using original")
            return text

        except Exception as e:
            log(f"   ⚠ Copy failed: {e}")
            return text

    except Exception as e:
        log(f"   ❌ Humanization error ({field_name}): {e}")
        return text


def humanize_all_content(content):
    driver_h = None
    try:
        driver_h = setup_humanizer_driver()
        log("✓ Humanizer browser opened")
        driver_h.get(HUMANIZER_URL)
        time.sleep(4)
        log("✓ CleverHumanizer loaded")

        humanized = {}

        log("\n" + "-"*60 + "\n1/3 HUMANIZING WORK SUMMARY\n" + "-"*60)
        humanized['work_summary'] = humanize_with_cleverhumanizer(
            driver_h, content['work_summary'], "Work Summary"
        )
        driver_h.refresh(); time.sleep(3)

        log("\n" + "-"*60 + "\n2/3 HUMANIZING LEARNINGS\n" + "-"*60)
        humanized['learnings'] = humanize_with_cleverhumanizer(
            driver_h, content['learnings'], "Learnings"
        )
        driver_h.refresh(); time.sleep(3)

        log("\n" + "-"*60 + "\n3/3 HUMANIZING BLOCKERS\n" + "-"*60)
        humanized['blockers'] = humanize_with_cleverhumanizer(
            driver_h, content['blockers'], "Blockers"
        )

        log("\n✅ ALL CONTENT HUMANIZED!")
        return humanized

    except Exception as e:
        log(f"\n❌ Humanization error: {e}")
        log("ℹ Using original AI-generated content")
        return content
    finally:
        if driver_h:
            log("\n🔒 Closing humanizer browser…")
            driver_h.quit()
            time.sleep(1)


# ──────────────────────────────────────────────────────────────────────────────
#  CONTENT SAVING
# ──────────────────────────────────────────────────────────────────────────────

def save_content_to_file(date, content, hours, skills, links):
    try:
        os.makedirs(CONTENT_FOLDER, exist_ok=True)
        filename = os.path.join(CONTENT_FOLDER, f"diary_{date.strftime('%Y-%m-%d')}.txt")
        with open(filename, "w", encoding="utf-8") as f:
            f.write("="*70 + "\n")
            f.write(f"INTERNSHIP DIARY — {date.strftime('%B %d, %Y')}\n")
            f.write("="*70 + "\n\n")
            f.write("WORK SUMMARY:\n" + "-"*70 + "\n" + content['work_summary'] + "\n\n")
            f.write(f"HOURS WORKED: {hours}\n\n")
            if links:
                f.write("REFERENCE LINKS:\n" + "-"*70 + "\n" + links + "\n\n")
            f.write("LEARNINGS/OUTCOMES:\n" + "-"*70 + "\n" + content['learnings'] + "\n\n")
            f.write("BLOCKERS/RISKS:\n" + "-"*70 + "\n" + content['blockers'] + "\n\n")
            f.write("SKILLS USED:\n" + "-"*70 + "\n" + ", ".join(skills) + "\n")
            f.write("\n" + "="*70 + "\n")
            f.write("TEST AT:\n")
            f.write("  GPTZero : https://gptzero.me\n")
            f.write("  ZeroGPT : https://www.zerogpt.com\n")
            f.write("="*70 + "\n")
        log(f"✓ Saved → {filename}")
        return filename
    except Exception as e:
        log(f"⚠ Could not save file: {e}")
        return None


# ──────────────────────────────────────────────────────────────────────────────
#  SELENIUM / VTU PORTAL
# ──────────────────────────────────────────────────────────────────────────────

def setup_driver():
    log("Setting up VTU portal browser…")
    options = Options()
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    options.add_argument("--disable-blink-features=AutomationControlled")
    driver = webdriver.Chrome(options=options)
    driver.maximize_window()
    return driver


def login(driver, email, password):
    try:
        log(f"Opening {URL}…")
        driver.get(URL)
        wait = WebDriverWait(driver, 20)
        time.sleep(2)  # allow React SPA to render the form

        # Email — use placeholder (ID is dynamic in React/Radix UI)
        try:
            email_f = wait.until(EC.presence_of_element_located(
                (By.XPATH, "//input[@placeholder='Enter your email address']")
            ))
        except Exception:
            email_f = wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "input[autocomplete='email']")
            ))
        email_f.click()
        email_f.clear()
        email_f.send_keys(email)
        time.sleep(1)

        # Password — stable id='password'
        pass_f = wait.until(EC.presence_of_element_located((By.ID, "password")))
        pass_f.click()
        pass_f.clear()
        pass_f.send_keys(password)
        time.sleep(1)

        # Submit button
        try:
            btn = driver.find_element(By.CSS_SELECTOR, "button[type='submit']")
        except Exception:
            try:
                btn = driver.find_element(
                    By.XPATH,
                    "//button[contains(.,'Sign in') or contains(.,'Sign In') or contains(.,'Login')]"
                )
            except Exception:
                pass_f.send_keys(Keys.RETURN)
                try:
                    WebDriverWait(driver, 30).until(lambda d: "sign-in" not in d.current_url.lower())
                    log("✓ Login successful!")
                    return True
                except Exception:
                    log("✗ Still on login page")
                    return False

        try:
            btn.click()
        except Exception:
            driver.execute_script("arguments[0].click();", btn)

        try:
            WebDriverWait(driver, 30).until(lambda d: "sign-in" not in d.current_url.lower())
            log("✓ Login successful!")
            return True
        except Exception:
            log("✗ Still on login page")
            return False

    except Exception as e:
        log(f"Login error: {e}")
        traceback.print_exc()
        return False


def logout(driver):
    """Click the Logout button on the VTU portal before closing."""
    try:
        log("\n🔓 Logging out of VTU portal…")
        btn = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable(
                (By.XPATH, "//button[@aria-label='Log out of your account']")
            )
        )
        try:
            btn.click()
        except Exception:
            driver.execute_script("arguments[0].click();", btn)
        time.sleep(2)
        log("✓ Logged out successfully")
    except Exception as e:
        log(f"⚠ Logout: {e}")


def handle_popup(driver):
    try:
        wait  = WebDriverWait(driver, 10)
        popup = wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "div[role='dialog']"))
        )
        log("✓ Popup detected")
        driver.execute_script(
            "arguments[0].scrollTop = arguments[0].scrollHeight", popup
        )
        time.sleep(1)

        try:
            btn = driver.find_element(
                By.XPATH, "//button[contains(text(),'I Understand')]"
            )
        except Exception:
            try:
                btn = driver.find_element(By.CSS_SELECTOR, "button.primary-btn")
            except Exception:
                btns = popup.find_elements(By.TAG_NAME, "button")
                btn  = [b for b in btns if "I Understand" in b.text][0]

        driver.execute_script("arguments[0].scrollIntoView(true);", btn)
        time.sleep(0.5)
        try: btn.click()
        except Exception: driver.execute_script("arguments[0].click();", btn)
        log("✓ Popup dismissed")
        time.sleep(2)
        return True

    except Exception as e:
        log(f"No popup / error: {e}")
        return False


def navigate_to_diary_entries(driver):
    try:
        wait = WebDriverWait(driver, 15)
        link = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//a[@href='/dashboard/student/diary-entries']")
        ))
        link.click()
        time.sleep(3)
        log("✓ Navigated to Diary Entries")
        return True
    except Exception as e:
        log(f"Navigation error: {e}")
        traceback.print_exc()
        return False


def get_latest_diary_date_and_content(driver):
    """
    Reads the first row of diary entries:
      - td[1]           → date string
      - td.py-4.px-3    → work description
    Saves description to previous_description.json immediately.
    Returns (latest_date, previous_entry_text).
    """
    try:
        wait = WebDriverWait(driver, 10)
        time.sleep(2)

        row = wait.until(EC.presence_of_element_located((
            By.XPATH,
            "//tr[@class='border-b border-blue-300  hover:bg-gray-50']"
        )))

        date_text = row.find_element(By.XPATH, "./td[1]").text.strip()
        latest    = datetime.strptime(date_text, "%Y-%m-%d")
        log(f"✓ Latest diary date: {date_text}")

        prev_content = None
        try:
            cell         = row.find_element(By.CSS_SELECTOR, "td.py-4.px-3")
            prev_content = cell.text.strip()
        except Exception:
            try:
                cell         = row.find_element(By.XPATH, "./td[2]")
                prev_content = cell.text.strip()
            except Exception:
                pass

        if prev_content:
            log(f"   ✓ Previous description: {len(prev_content)} chars")
            # Save immediately — always overwrite with freshest data
            save_previous_description(date_text, prev_content)
        else:
            log("   ⚠ Could not extract previous description")

        return latest, prev_content

    except Exception as e:
        log(f"⚠ Could not read latest entry: {e}")
        return datetime.now() - timedelta(days=1), None


def click_create_diary(driver):
    try:
        wait = WebDriverWait(driver, 15)
        btn  = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//a[@href='/dashboard/student/student-diary']")
        ))
        btn.click()
        time.sleep(3)
        log("✓ Clicked Create Diary")
        return True
    except Exception as e:
        log(f"Create button error: {e}")
        traceback.print_exc()
        return False


def fill_diary_form(driver, next_date):
    """Step 1 of 2: select internship + date, click Continue."""
    try:
        wait = WebDriverWait(driver, 15)
        log(f"Target date: {next_date.strftime('%Y-%m-%d')}")

        log("Selecting internship…")
        internship_btn = wait.until(EC.element_to_be_clickable((By.ID, "internship_id")))
        internship_btn.click()
        time.sleep(2)
        try:
            first_opt = wait.until(EC.element_to_be_clickable((By.XPATH, "//div[@role='option']")))
            first_opt.click()
        except Exception:
            driver.execute_script("""
                var s = document.querySelector('select[name="internship_id"]');
                s.selectedIndex = 0;
                s.dispatchEvent(new Event('change', {bubbles:true}));
            """)
        log("✓ Internship selected")
        time.sleep(2)

        log("Opening calendar…")
        date_btn = wait.until(EC.element_to_be_clickable(
            (By.CSS_SELECTOR, "button[data-slot='popover-trigger']")
        ))
        date_btn.click()
        time.sleep(2)

        target_month = next_date.strftime('%B %Y')
        target_day   = str(next_date.day)

        for _ in range(12):
            try:
                hdr = driver.find_element(
                    By.CSS_SELECTOR,
                    "div[data-slot='header-label'], h2.rdp-caption_label, div.rdp-caption_label"
                )
                if target_month in hdr.text.strip():
                    break
                nxt = driver.find_element(
                    By.CSS_SELECTOR,
                    "button[name='next-month'], button[aria-label='Go to next month'], "
                    "button.rdp-nav_button_next"
                )
                nxt.click()
                time.sleep(0.5)
            except Exception:
                break

        day_btns = driver.find_elements(
            By.CSS_SELECTOR,
            "button[data-slot='day'], td.rdp-day button, button.rdp-day_button"
        )
        for b in day_btns:
            if b.text.strip() == target_day:
                try: b.click()
                except Exception: driver.execute_script("arguments[0].click();", b)
                break

        log(f"✓ Date set: {next_date.strftime('%B %d, %Y')}")
        time.sleep(1)

        continue_btn = wait.until(EC.presence_of_element_located(
            (By.XPATH, "//button[contains(.,'Continue') or contains(.,'Next') or @type='submit']")
        ))
        if driver.execute_script("return arguments[0].disabled", continue_btn):
            driver.execute_script("arguments[0].removeAttribute('disabled')", continue_btn)
            time.sleep(0.5)
        try: continue_btn.click()
        except Exception: driver.execute_script("arguments[0].click();", continue_btn)
        time.sleep(3)
        log("✓ Continuing to details form…")
        return True

    except Exception as e:
        log(f"fill_diary_form error: {e}")
        traceback.print_exc()
        return False


def fill_diary_details(driver, next_date, content, hours, skills, reference_links):
    """Step 2 of 2: fill all text fields, skills, submit."""
    try:
        wait = WebDriverWait(driver, 20)
        time.sleep(2)

        log("1. Work Summary…")
        ws = wait.until(EC.presence_of_element_located((
            By.XPATH,
            "//textarea[contains(@placeholder,'Briefly describe') "
            "or contains(@placeholder,'work you did')]"
        )))
        ws.click(); ws.clear(); ws.send_keys(content['work_summary'])
        log(f"   ✓ {len(content['work_summary'])} chars")
        time.sleep(1)

        log(f"2. Hours ({hours})…")
        hf = wait.until(EC.presence_of_element_located((
            By.XPATH, "//input[@type='number' or contains(@placeholder,'6.5')]"
        )))
        hf.click(); hf.clear(); hf.send_keys(str(hours))
        log("   ✓")
        time.sleep(1)

        if reference_links:
            log("3. Reference links…")
            try:
                lf = driver.find_element(By.XPATH,
                    "//textarea[contains(@placeholder,'Paste one or more') "
                    "or contains(@placeholder,'Reference Links')]"
                )
                lf.click(); lf.clear(); lf.send_keys(reference_links)
                log("   ✓")
                time.sleep(1)
            except Exception:
                log("   ⚠ Field not found (optional)")
        else:
            log("3. No reference links — skipping")

        log("4. Learnings…")
        lrn = wait.until(EC.presence_of_element_located((
            By.XPATH,
            "//textarea[contains(@placeholder,'What did you learn') "
            "or contains(@placeholder,'Learnings')]"
        )))
        lrn.click(); lrn.clear(); lrn.send_keys(content['learnings'])
        log(f"   ✓ {len(content['learnings'])} chars")
        time.sleep(1)

        log("5. Blockers…")
        try:
            blk = driver.find_element(By.XPATH,
                "//textarea[contains(@placeholder,'slowed you down') "
                "or contains(@placeholder,'Blockers')]"
            )
            blk.click(); blk.clear(); blk.send_keys(content['blockers'])
            log(f"   ✓ {len(content['blockers'])} chars")
            time.sleep(1)
        except Exception:
            log("   ⚠ Blockers field not found")

        log("6. Skills…")
        for skill in skills:
            try:
                si = wait.until(EC.element_to_be_clickable((
                    By.XPATH,
                    "//input[contains(@placeholder,'Add skills') or @role='combobox']"
                )))
                si.click(); time.sleep(0.5)
                si.send_keys(skill); time.sleep(1.5)
                try:
                    opt = wait.until(EC.element_to_be_clickable((
                        By.XPATH, f"//div[@role='option' and contains(.,'{skill}')]"
                    )))
                    opt.click()
                except Exception:
                    si.send_keys(Keys.RETURN)
                log(f"   ✓ {skill}")
                time.sleep(1)
            except Exception as e:
                log(f"   ⚠ '{skill}': {e}")

        log("✓ All fields filled!")
        time.sleep(2)

        log("7. Submitting…")
        sub = wait.until(EC.element_to_be_clickable((
            By.XPATH,
            "//button[@type='submit' and "
            "(contains(.,'Submit') or contains(.,'Save') or contains(.,'Create'))]"
        )))
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", sub)
        time.sleep(1)
        try: sub.click()
        except Exception: driver.execute_script("arguments[0].click();", sub)
        log("   ✓ Submitted!")
        time.sleep(3)
        return True

    except Exception as e:
        log(f"\n⚠ fill_diary_details error: {e}")
        traceback.print_exc()
        try:
            driver.save_screenshot("details_error.png")
            log("Screenshot → details_error.png")
        except Exception:
            pass
        return False


# ──────────────────────────────────────────────────────────────────────────────
#  HELPERS
# ──────────────────────────────────────────────────────────────────────────────

def calculate_hours(date):
    day = date.strftime('%A')
    if day in ('Saturday', 'Sunday'):
        h = random.choice(HOURS_WEEKEND)
        log(f"   Weekend ({day}): {h} h")
    else:
        h = random.choice(HOURS_WEEKDAY)
        log(f"   Weekday ({day}): {h} h")
    return h


# ──────────────────────────────────────────────────────────────────────────────
#  MAIN
# ──────────────────────────────────────────────────────────────────────────────

def main():
    driver = None
    try:
        driver = setup_driver()

        # ── Login ──────────────────────────────────────────────────────────
        log("\n" + "="*60 + "\nSTEP 1: LOGIN\n" + "="*60)
        if not login(driver, EMAIL, PASSWORD):
            log("✗ Login failed. Exiting.")
            return

        # ── Popup ──────────────────────────────────────────────────────────
        log("\n" + "="*60 + "\nSTEP 2: POPUP\n" + "="*60)
        handle_popup(driver)

        # ── Navigate ───────────────────────────────────────────────────────
        log("\n" + "="*60 + "\nSTEP 3: NAVIGATE\n" + "="*60)
        if not navigate_to_diary_entries(driver):
            log("✗ Navigation failed. Exiting.")
            return

        # ── Latest date + context ──────────────────────────────────────────
        log("\n" + "="*60 + "\nSTEP 4: LATEST DIARY DATE & DESCRIPTION\n" + "="*60)
        latest_date, previous_entry_context = get_latest_diary_date_and_content(driver)

        next_date = latest_date + timedelta(days=1)
        today     = datetime.now().date()
        day_name  = next_date.strftime('%A')

        log(f"\n  Latest  : {latest_date.strftime('%Y-%m-%d')} ({latest_date.strftime('%A')})")
        log(f"  Next    : {next_date.strftime('%Y-%m-%d')} ({day_name})")
        log(f"  Today   : {today}")

        if next_date.date() > today:
            log("\n✓ Diary up to date — nothing to do.")
            time.sleep(10)
            return

        log(f"\n⚠ Need entry for {next_date.strftime('%Y-%m-%d')}")

        # ── Check for active multi-day plan ────────────────────────────────
        log("\n" + "="*60 + "\nSTEP 5: MULTI-DAY CHECK\n" + "="*60)
        active_plan = load_multi_day_plan()

        # ── Start Flask + open browser (once, stays open) ─────────────────
        log("\n" + "="*60 + "\nSTEP 6: WEB UI\n" + "="*60)
        set_phase("input")
        start_flask_server(next_date, active_plan)

        # ── Navigate to create WHILE user fills form ───────────────────────
        log("\n" + "="*60 + "\nSTEP 7: CREATE DIARY (parallel with UI)\n" + "="*60)
        if not click_create_diary(driver):
            log("✗ Could not click Create. Exiting.")
            return

        log("\n" + "="*60 + "\nSTEP 8: DATE FORM\n" + "="*60)
        if not fill_diary_form(driver, next_date):
            log("✗ Date form failed. Exiting.")
            return

        # ── Wait for user form submission ──────────────────────────────────
        log("\n⏳ Waiting for form submission in browser…")
        user_inputs = wait_for_input()

        # ── Handle cancellations ───────────────────────────────────────────
        if user_inputs.get("_cancel_plan"):
            delete_multi_day_plan()
            log("⏭ Multi-day plan cancelled. Exiting.")
            set_phase("done")
            return

        if user_inputs.get("weekend_mode") == "skip":
            log("⏭ Skipping weekend entry.")
            set_phase("done")
            return

        reference_url = user_inputs.get("reference_url", "").strip()
        hours         = calculate_hours(next_date)

        # Determine whether to pass previous_entry_context to AI
        use_prev = user_inputs.get("use_prev_desc", "true") != "false"
        ai_prev_ctx = previous_entry_context if use_prev else None

        # Switch to running phase
        set_phase("running")

        # ══════════════════════════════════════════════════════════════════
        #  CONTENT GENERATION LOOP  (supports regenerate)
        # ══════════════════════════════════════════════════════════════════
        while True:
            log("\n" + "="*60 + "\nCONTENT GENERATION\n" + "="*60)

            # ── Multi-day continuation ─────────────────────────────────────
            if user_inputs.get("multiday_continue") == "true" and active_plan:
                log("\n" + "="*60 + "\nMULTI-DAY CONTINUATION\n" + "="*60)
                day_idx        = active_plan["current_day"] - 1
                entry          = active_plan["entries"][day_idx]
                override_blk   = user_inputs.get("blockers_hint", "").strip()
                extra_notes    = user_inputs.get("daily_work", "").strip()

                if extra_notes or override_blk:
                    log(f"\n   📝 User added notes — requesting Gemini merge…")
                    merge_prompt = f"""You have pre-planned content for a diary entry (Day {active_plan['current_day']} of {active_plan['total_days']}).
Merge the user's additional notes into the pre-planned content, keeping academic tone.

PRE-PLANNED WORK SUMMARY:
{entry['work_summary']}

PRE-PLANNED LEARNINGS:
{entry['learnings']}

PRE-PLANNED BLOCKERS:
{entry['blockers']}

ADDITIONAL USER NOTES (if any): {extra_notes}
BLOCKER OVERRIDE (if any): {override_blk}

Rules:
- Preserve the core pre-planned content. Only add/adjust based on user's notes.
- If blocker_override is given, replace the blockers section with it.
- Academic tone throughout. ~800 chars per section.
{FORBIDDEN_BLOCK}
Return ONLY valid JSON, no fences:
{{"work_summary":"...","learnings":"...","blockers":"..."}}"""

                    try:
                        client   = genai.Client(api_key=GEMINI_API_KEY)
                        response = client.models.generate_content(
                            model    = GEMINI_MODEL,
                            contents = merge_prompt,
                            config   = types.GenerateContentConfig(
                                temperature=0.6, max_output_tokens=1600
                            ),
                        )
                        text = response.text.strip()
                        if text.startswith("```"): text = text.split("```")[-2] if "```" in text else text[3:]
                        if text.endswith("```"):   text = text[:-3]
                        merged = json.loads(text.strip())
                        ai_content = {
                            "work_summary": merged.get("work_summary", entry["work_summary"]),
                            "learnings":    merged.get("learnings",    entry["learnings"]),
                            "blockers":     merged.get("blockers",     entry["blockers"]),
                        }
                        log("   ✓ Merge complete")
                    except Exception as e:
                        log(f"   ⚠ Merge failed ({e}) — using pre-planned content")
                        ai_content = {k: entry[k] for k in ("work_summary", "learnings", "blockers")}
                else:
                    ai_content = {k: entry[k] for k in ("work_summary", "learnings", "blockers")}

                log(f"\n📋 Using Day {active_plan['current_day']} content from plan")

            # ── New multi-day plan ─────────────────────────────────────────
            elif user_inputs.get("is_multi_day") == "on":
                log("\n" + "="*60 + "\nGENERATING MULTI-DAY PLAN\n" + "="*60)
                task_name  = user_inputs.get("multi_day_task_name", "Android feature").strip()
                total_days = int(user_inputs.get("multi_day_total", 4) or 4)
                start_day  = int(user_inputs.get("multi_day_start_day", 1) or 1)

                entries = generate_multi_day_plan(user_inputs, ai_prev_ctx)

                if not entries:
                    log("⚠ Multi-day generation failed — falling back to single day")
                    ai_content  = generate_ai_content(next_date, day_name, user_inputs, ai_prev_ctx)
                    active_plan = None
                else:
                    plan_entries = []
                    for e in entries:
                        plan_entries.append({
                            "day":          e.get("day", start_day + entries.index(e)),
                            "work_summary": e.get("work_summary", ""),
                            "learnings":    e.get("learnings", ""),
                            "blockers":     e.get("blockers", ""),
                            "submitted":    False,
                        })
                    active_plan = {
                        "task_name":   task_name,
                        "total_days":  total_days,
                        "current_day": start_day,
                        "reference_url": reference_url,
                        "entries":     plan_entries,
                    }
                    save_multi_day_plan(active_plan)
                    ai_content = {
                        k: plan_entries[0][k]
                        for k in ("work_summary", "learnings", "blockers")
                    }
                    log(f"\n✅ Plan saved — {total_days - start_day} future day(s) ready")

            # ── Normal single-day ──────────────────────────────────────────
            else:
                active_plan = None
                ai_content  = generate_ai_content(next_date, day_name, user_inputs, ai_prev_ctx)

            # ── Humanize ───────────────────────────────────────────────────
            log("\n" + "="*60 + "\nHUMANIZE\n" + "="*60)
            humanized_content = humanize_all_content(ai_content)

            # ── Push to preview and wait for confirm ───────────────────────
            _preview_data.clear()
            _preview_data.update(humanized_content)
            _preview_data["hours"]         = hours
            _preview_data["skills"]        = SKILLS
            _preview_data["date"]          = next_date.strftime('%B %d, %Y (%A)')
            _preview_data["reference_url"] = reference_url or ""

            set_phase("preview")
            log("⏳ Waiting for your decision in the browser…")

            choice = wait_for_confirm()
            log(f"👆 User chose: {choice}")

            if choice == "submit":
                break   # proceed to submission
            elif choice == "regenerate":
                log("\n🔄 Regenerating content…")
                set_phase("running")
                if active_plan and user_inputs.get("multiday_continue") == "true":
                    # For plan continuation just re-humanize fixed content
                    break
                # else loop again and re-generate
                continue
            else:  # cancel
                log("\n❌ Cancelled by user.")
                set_phase("done")
                return

        # ══════════════════════════════════════════════════════════════════
        #  SAVE + SUBMIT
        # ══════════════════════════════════════════════════════════════════
        set_phase("running")

        if SAVE_CONTENT:
            save_content_to_file(
                next_date, humanized_content, hours, SKILLS, reference_url or None
            )

        log("\n" + "="*60 + "\nSUBMIT FORM\n" + "="*60)
        submitted = fill_diary_details(
            driver, next_date, humanized_content,
            hours, SKILLS, reference_url or None
        )

        if submitted:
            if active_plan:
                active_plan = mark_day_submitted(active_plan)

            remaining = 0
            if active_plan and active_plan.get("current_day"):
                remaining = active_plan["total_days"] - (active_plan["current_day"] - 1)

            # ── Save full work summary as previous description ─────────────
            # The portal table only shows a truncated "View Entry" link (~10 chars).
            # Saving the actual submitted text here gives the AI proper context
            # on the very next run, without needing to scrape the portal detail page.
            save_previous_description(
                next_date.strftime("%Y-%m-%d"),
                humanized_content["work_summary"],
            )

            log("\n" + "="*60)
            log("✅ DIARY ENTRY COMPLETE!")
            log("="*60)
            log(f"  Date   : {next_date.strftime('%B %d, %Y')}")
            log(f"  Hours  : {hours}")
            log(f"  Skills : {', '.join(SKILLS)}")
            if remaining > 0:
                log(f"\n  📅 Multi-day task: {remaining} day(s) still pending.")

            _preview_data["_done_data"] = {
                "date":                next_date.strftime('%B %d, %Y'),
                "hours":               hours,
                "skills":              SKILLS,
                "multi_day_remaining": remaining,
            }
            set_phase("done")

        else:
            log("\n⚠ Submission incomplete — check VTU portal manually.")
            set_phase("done")

        # ── Logout ────────────────────────────────────────────────────────
        logout(driver)

        log("\n⏳ Keeping browser open 20 s…")
        time.sleep(20)

    except KeyboardInterrupt:
        log("\n\n⚠ Interrupted by user")
    except Exception as e:
        log(f"\n❌ Unexpected error: {e}")
        traceback.print_exc()
    finally:
        if driver:
            log("\n🔒 Closing VTU browser…")
            try:
                logout(driver)
            except Exception:
                pass
            driver.quit()
            log("✓ Done.")


# ──────────────────────────────────────────────────────────────────────────────
#  ENTRY POINT
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n" + "="*70)
    print("🤖  VTU DIARY AUTOMATION  v4.0")
    print("="*70)
    print("""
  ✓ Full browser-based I/O — no terminal input() anywhere
  ✓ SSE live log streaming — watch progress in real time
  ✓ Previous description saved & shown on next run
  ✓ "Continue with previous description" one-click feature
  ✓ Logout from VTU portal before closing browser
  ✓ AI prompt tone hardened — forbidden phrases blocked
  ✓ Multi-day task planner retained from v3.0
""")
    print(f"  Model   : {GEMINI_MODEL}")
    print(f"  Skills  : {', '.join(SKILLS)}")
    print(f"  Plan    : {MULTI_DAY_PLAN_FILE}")
    print("="*70)

    input("\nPress Enter to start…")
    main()

    print("\n" + "="*70)
    print("✅  AUTOMATION COMPLETE")
    print("="*70)