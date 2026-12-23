"""The one shape every new application takes: a web app with a backend and a frontend.

Shared by the requirement, architecture, file-planning and code-writing prompts, so they all agree.
The shape is chosen because it starts with one command, opens in the preview frame, and needs no build step.
"""

WEB_APP_SHAPE = """Every application is a complete web application with a backend AND a frontend, used in a browser.
Never build a command-line tool, a script that only prints, or an API without pages: if the description asks for
one (e.g. "for the command line", "a Python tool", "a web API"), build the same features as a web app instead,
with pages and buttons for everything the user would have typed.
The shape (keep to it exactly):
- Backend: Python FastAPI in main.py at the project root, with `app = FastAPI(...)`. It is started as
  `uvicorn main:app` with the host and port given to it; never hardcode a port and never call uvicorn.run
  outside an `if __name__ == "__main__":` block.
- JSON API under /api/... (e.g. GET /api/tasks, POST /api/tasks, PATCH /api/tasks/{id}, DELETE /api/tasks/{id}),
  with Pydantic models for request bodies and proper HTTP status codes and error messages.
- Data is stored on the server in SQLite (the standard library sqlite3 module, a file such as data.db next to
  main.py, created at startup), never only in the browser. The browser's localStorage may not be kept.
- Frontend: plain HTML, CSS and JavaScript (no build step, no React, no npm) in static/index.html,
  static/style.css and static/app.js. main.py serves static/index.html at GET / (FileResponse) and mounts
  StaticFiles at /static. Pages refer to "/static/style.css" and "/static/app.js".
- Keep every file small enough to write in one answer (about 300 lines at most). If the frontend script would
  be longer, split it into several files (e.g. static/api.js for the API calls and static/app.js for the page),
  each loaded with its own <script> tag in order; split long CSS the same way.
- static/app.js calls the API with fetch("/api/...") and JSON, updates the page without reloading, shows
  loading, empty and error states, and validates input before sending it.
- The page looks finished and modern: a clear layout, readable typography, spacing, hover and focus states,
  and it works on a phone (responsive CSS). Every feature in the requirements has a visible control.
- requirements.txt lists fastapi, uvicorn, and every other package used; tests use pytest with
  fastapi.testclient.TestClient, which needs httpx in requirements.txt.
- Tests (tests/test_main.py) call the API through TestClient and check that GET / returns the page; they use
  a temporary database (e.g. an environment variable for the database path, set in the test) so they never
  touch the real data.
- README.md is shown to the user on the app's overview page, so write it for a person using the app, not a
  developer. Start with one sentence on what the app is for, then "## How to use it": short numbered steps
  naming the actual buttons, fields and pages (e.g. "Type a task in **What needs to be done?** and press
  **Add Task**"), covering every feature. Then "## Good to know" (where data is kept, limits). Only then
  "## Run it yourself" with the install and start commands and "## Tests" with the test command.
  In the file plan README.md is written LAST: it depends_on static/index.html, static/app.js and main.py and
  has the highest generation_order, so it describes the finished pages."""
