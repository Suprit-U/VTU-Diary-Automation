# VTU Diary Automation — v4.0 Implementation Plan

Move all user interaction to the browser, add logout, persist the previous diary
description, and fix the AI tone.

---

## Proposed Changes

### 1 — Web-Based I/O (SSE Log Streaming + Phase-Based SPA)

**Problem:** Progress is currently printed to the terminal; the confirm/regenerate prompt
uses `input()` in the terminal.

**Solution:** Replace the current Flask multi-page approach with a **single-page app (SPA)**
that has four phases rendered in the browser:

| Phase | What the browser shows |
|---|---|
| `input` | The existing input form (daily work, reference URL, multi-day toggle, etc.) |
| `running` | A live scrolling log — progress streamed via **Server-Sent Events (SSE)** |
| `preview` | The three generated sections with char counts + **Submit / Regenerate / Cancel** buttons |
| `done` | Success banner with entry details |

**New Flask routes added:**

| Route | Purpose |
|---|---|
| `GET /stream` | SSE endpoint — streams `_log_queue` to browser |
| `GET /status` | Returns `{"phase": "input" \| "running" \| "preview" \| "done"}` |
| `GET /preview_data` | Returns humanized content + hours/skills for preview phase |
| `POST /confirm` | Receives `{"choice": "submit" \| "regenerate" \| "cancel"}` |

**New globals:**
```python
import queue
_log_queue      = queue.Queue(maxsize=2000)
_current_phase  = ["input"]   # list so nested functions can mutate it
_preview_data   = {}
_confirm_event  = threading.Event()
_confirm_choice = [None]
```

**`log(msg)` replaces `print()`** — writes to terminal AND enqueues for SSE.  
**`set_phase(phase)`** — updates `_current_phase[0]`.

The JS in the browser polls `/status` every 800 ms to detect phase transitions and
switches the visible panel accordingly. SSE is used only for the log feed.

---

### 2 — Logout Before Closing Browser

**New function `logout(driver)`:**
```python
def logout(driver):
    try:
        btn = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable(
                (By.XPATH, "//button[@aria-label='Log out of your account']")
            )
        )
        btn.click()
        time.sleep(2)
        log("✓ Logged out successfully")
    except Exception as e:
        log(f"⚠ Logout: {e}")
```

Called in `main()` inside the `finally` block, before `driver.quit()`.

---

### 3 — Previous Description Persistence

**File:** `diary_contents/previous_description.json`
```json
{ "date": "2026-04-27", "description": "Work focuses on structuring..." }
```

**New functions:**
- `save_previous_description(date_str, description)` — writes the file
- `load_previous_description()` — reads the file; returns `{"date":..., "description":...}` or `None`

**When saved:** In `get_latest_diary_date_and_content()`, after extracting
`<td class="py-4 px-3">`, immediately call `save_previous_description(...)`.

> The file is overwritten every run with the freshest entry from the portal,
> so it's always accurate.

---

### 4 — "Continue with Previous Description" Feature

If `previous_description.json` exists when the input form loads:

- A collapsible **info card** appears at the top of the form showing the saved date + a
  snippet of the description
- A toggle checkbox: **"Use previous entry as AI context (recommended)"** — checked by default
- Clicking **"Try to continue with previous description"** (a separate button):
  - Pre-fills the "Today's Work" textarea with a brief context sentence derived from the
    saved description
  - The saved description is sent to Gemini as `previous_entry_context`

On form submit the flag `use_prev_desc` is sent in the JSON payload; the backend
picks it up and passes the saved description to `generate_ai_content()` as context.

---

### 5 — AI Prompt Tone Fix

Add an **ABSOLUTELY FORBIDDEN** block to both the single-day and multi-day prompts:

```
ABSOLUTELY FORBIDDEN — never use these phrases or constructs:
- "Right now, work centers on..."
- "Behind the scenes..."
- "Currently, the focus is on..."
- "At this stage...", "At the moment..."
- "This session saw...", "The session explored..."
- Any time-of-day reference ("in the morning", "during the day")
- Narrating intermediate struggle ("tried X then got error, then tried Y")

REQUIRED sentence starters (use variety):
- "Implemented [feature] using [technology/pattern]."
- "Fixed [issue] by [method]."
- "Configured [component] to [achieve goal]."
- "Resolved [error] using [approach]."
- "Integrated [X] with [Y] via [mechanism]."
- "Refactored [module] to [improvement]."
```

---

## Execution Order

1. Add `import queue`, new globals, `log()`, `set_phase()`
2. Add `save_previous_description()`, `load_previous_description()`
3. Update `get_latest_diary_date_and_content()` to call save
4. Add `logout(driver)` function
5. Replace Flask HTML constants with new SPA HTML
6. Add new Flask routes (`/stream`, `/status`, `/preview_data`, `/confirm`)
7. Update `_run_flask()` → add `threaded=True`
8. Update `collect_user_inputs_via_web()` → set phase to `input`, pass prev desc to template
9. Update AI prompt builders — add forbidden phrases block
10. Update `main()` — use `log()`, call `set_phase()`, add logout, wire confirm flow

## Verification Plan

- Run script → browser opens → form shows → submit → browser switches to progress log
- Progress messages appear in real-time in the browser
- After humanization, browser shows preview with 3 sections and buttons
- Clicking Submit → form fills → browser shows done screen → browser logs out → closes
- `diary_contents/previous_description.json` created after every run
- "Continue" card appears on next run if file exists
- AI output does not contain any of the forbidden phrases

> [!IMPORTANT]
> The `input()` call used for the preview confirm step will be removed entirely.
> All user decisions happen in the browser.

> [!NOTE]
> Flask will be started **once at the beginning of `main()`** and stay alive for the
> entire run. The browser is opened once and stays open until the script finishes.
