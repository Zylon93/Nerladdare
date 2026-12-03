# Nedladdare Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A self-hosted PWA on Pontus's home server that downloads videos from any yt-dlp-supported site, reachable via Tailscale and Android's share menu.

**Architecture:** One Python process (stdlib `ThreadingHTTPServer`) serves static PWA files and a small JSON API. A single worker thread runs the `yt-dlp` CLI as a subprocess, one job at a time, parsing progress lines. Jobs persist to `/downloads/.jobs.json`; files live in `/downloads`.

**Tech Stack:** Python 3.12 stdlib only (no web framework), yt-dlp CLI + ffmpeg in Docker, vanilla HTML/CSS/JS PWA, `unittest`.

**Spec:** `docs/2026-12-03-nedladdare-design.md`

## Global Constraints
- Port **8089**; Docker stack name **nedladdare**; downloads volume mounted at **/downloads**.
- No auth, no internet exposure (Tailscale only).
- Quality options exactly: **Bästa / 1080p / 720p / Bara ljud (mp3)** (ids `best`, `1080`, `720`, `audio`).
- yt-dlp updated (`pip install -U yt-dlp`) at container start and every 24 h.
- All UI text in Swedish. Files remain until user deletes them.
- Deviation from spec (Claude's call): stdlib server instead of FastAPI — no behaviour difference.

## Review Focus
1. Android share sends text like `"Kolla in det här! https://youtu.be/abc"` → first http(s) URL must be extracted (Task 1 test `test_extract_url_from_share_text`).
2. Unsupported/private/geo-blocked video → job ends `status="fel"` with yt-dlp's last ERROR line; next queued job still runs (Task 2 `test_failed_job_does_not_block_queue`).
3. Titles with emoji, `/`, quotes or 300 chars → saved file exists and download header is valid (Task 1 `test_output_template_limits_title`, Task 3 `test_download_header_unicode`).
4. Container restart mid-download → completed jobs still listed; jobs that were `laddar`/`köad` become `fel` with "Avbruten vid omstart" (Task 2 `test_reload_marks_interrupted`).
5. `/files/<id>` with unknown id or `../` → 404, never a file outside `/downloads` (Task 3 `test_files_rejects_traversal`).

---

## File Structure
- `app/ytdlp.py` — URL extraction, yt-dlp argument building, probe, download subprocess + progress parsing.
- `app/jobs.py` — `Job` dataclass, `JobQueue` (worker thread, persistence, delete).
- `app/server.py` — HTTP routing, static files, `main()`.
- `app/static/` — `index.html`, `app.js`, `style.css`, `manifest.json`, `sw.js`, `icon.svg`, `icon-192.png`, `icon-512.png`.
- `docker/Dockerfile`, `docker/entrypoint.sh`, `compose.yml`, `README.md` (Swedish, Dockhand steps).
- `tests/fake_ytdlp.py` — fake CLI driven by env vars; `tests/test_*.py`.

---

### Task 1: yt-dlp wrapper

**Files:** Create `app/ytdlp.py`, `tests/fake_ytdlp.py`, `tests/test_ytdlp.py`

**Interfaces — Produces:**
- `extract_url(text: str) -> str | None`
- `QUALITIES: dict[str, str]` = `{"best": "Bästa", "1080": "1080p", "720": "720p", "audio": "Bara ljud (mp3)"}`
- `build_args(url: str, quality: str, outdir: str, cookies: str | None) -> list[str]` (raises `ValueError` on unknown quality)
- `probe(url: str, cookies: str | None, binary: str = "yt-dlp") -> dict` → `{"title", "thumbnail", "duration", "site"}`; raises `DownloadError(msg)`
- `download(url, quality, outdir, cookies, on_progress: Callable[[float], None], binary="yt-dlp") -> str` (final filepath); raises `DownloadError`
- `class DownloadError(Exception)`

- [ ] **Step 1: Write failing tests**
  - `test_extract_url_from_share_text`: `"Kolla! https://youtu.be/abc?si=x  "` → `"https://youtu.be/abc?si=x"`; `"ingen länk"` → `None`.
  - `test_build_args_best`: contains `-f`, `bv*+ba/b`, `--merge-output-format`, `mp4`, `--no-playlist`, `--newline`, URL last.
  - `test_build_args_1080`: format `bv*[height<=1080]+ba/b[height<=1080]`; same pattern for 720.
  - `test_build_args_audio`: contains `-x`, `--audio-format`, `mp3`, no `-f`.
  - `test_build_args_cookies`: cookies path → `--cookies <path>`; `None` → absent.
  - `test_output_template_limits_title`: `-o` value == `f"{outdir}/%(title).120B [%(id)s].%(ext)s"`; args include `--restrict-filenames` is NOT used (keep unicode) but `--windows-filenames` IS.
  - `test_download_reports_progress_and_path`: with `binary=[sys.executable, "tests/fake_ytdlp.py"]` and env `FAKE_MODE=ok`, `on_progress` receives increasing floats ending at 100.0, return value is the path printed by fake.
  - `test_download_error_message`: `FAKE_MODE=fail` → `DownloadError` whose message is fake's `ERROR: ...` line without the `ERROR: ` prefix.
  - `test_probe`: `FAKE_MODE=ok` and `-J` → dict with title/thumbnail/duration/site (`extractor_key`).
- [ ] **Step 2:** `python -m unittest tests.test_ytdlp -v` → FAIL (import error).
- [ ] **Step 3: Implement.** `binary` may be str or list (prefix argv). Progress via `--progress-template "download:PROG %(progress._percent_str)s"`; parse lines starting `PROG`, strip `%`, float. Final path via `--print after_move:filepath` (also add `--no-simulate`). Collect stderr; on non-zero exit raise with last line starting `ERROR:`. Fake script: prints `PROG 10.0%`, `PROG 55.5%`, `PROG 100%`, then a path; `fail` writes `ERROR: [generic] Unsupported URL: x` to stderr, exits 1; `-J` prints JSON.
- [ ] **Step 4:** Tests PASS.
- [ ] **Step 5:** Commit `feat: yt-dlp wrapper`.

### Task 2: Job queue

**Files:** Create `app/jobs.py`, `tests/test_jobs.py`

**Interfaces — Consumes:** Task 1 `download`, `DownloadError`, `QUALITIES`.
**Produces:**
- `@dataclass Job(id: str, url: str, quality: str, title: str, thumbnail: str, status: str, progress: float, error: str, filepath: str, created: float)`; `status ∈ {"köad","laddar","klar","fel"}`; `Job.to_dict()` adds `filename` and `size` (bytes or 0).
- `JobQueue(outdir: str, downloader=download, cookies_path: str | None = None)` with `.start()`, `.add(url, quality, title="", thumbnail="") -> Job`, `.list() -> list[Job]` (newest first), `.get(id) -> Job | None`, `.delete(id) -> bool` (removes file too), `.stop()`.
- Persistence file `<outdir>/.jobs.json`, written on every status change and every ≥5 % progress step.

- [ ] **Step 1: Tests** (inject fake `downloader` callables, use temp dir; helper waits until status final, timeout 5 s):
  - `test_job_completes`: status `klar`, progress 100, filepath set.
  - `test_failed_job_does_not_block_queue`: first downloader raises `DownloadError("Unsupported URL")`, second succeeds → first `fel` with that error, second `klar`.
  - `test_jobs_run_one_at_a_time`: downloader records concurrent count; max == 1.
  - `test_reload_marks_interrupted`: write `.jobs.json` with one `klar` (file exists) and one `laddar` → new queue lists both; second is `fel`, error `"Avbruten vid omstart"`.
  - `test_reload_drops_klar_with_missing_file`.
  - `test_delete_removes_file_and_job`; `delete("nope")` → False.
  - `test_add_rejects_unknown_quality` → `ValueError`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement (`queue.Queue`, daemon thread, `threading.Lock` around jobs dict, ids `uuid4().hex[:10]`, atomic write via temp file + `os.replace`). Cookies path passed only if file exists.
- [ ] **Step 4:** PASS. **Step 5:** Commit `feat: job queue`.

### Task 3: HTTP server + API

**Files:** Create `app/server.py`, `tests/test_server.py`

**Interfaces — Consumes:** Task 1 `extract_url`, `probe`, `QUALITIES`; Task 2 `JobQueue`.
**Produces (routes):**
| Method | Path | Behaviour |
|---|---|---|
| GET | `/` and static files | from `app/static`, correct content types (`.webmanifest`/`manifest.json` → `application/manifest+json`, `sw.js` with `Service-Worker-Allowed: /`) |
| GET | `/share?title=&text=&url=` | extract URL from `url` then `text`; 303 → `/?url=<encoded>` (or `/?fel=ingen-lank`) |
| GET | `/api/qualities` | `[{"id","label"}]` in order best,1080,720,audio |
| POST | `/api/probe` `{"url"}` | 200 probe dict; 400 `{"error"}` on DownloadError / missing url |
| POST | `/api/jobs` `{"url","quality","title?","thumbnail?"}` | 201 job dict; 400 on bad input |
| GET | `/api/jobs` | list of job dicts |
| DELETE | `/api/jobs/<id>` | 204 / 404 |
| GET | `/files/<id>` | file of a `klar` job, `Content-Disposition: attachment; filename="<ascii fallback>"; filename*=UTF-8''<pct-encoded>`, streamed in 1 MiB chunks, `Content-Length`; else 404 |
| POST | `/api/cookies` (raw text body, ≤ 2 MB) | saves `<outdir>/.cookies.txt`, 204; DELETE removes it |
| GET | `/api/status` | `{"ytdlp_version", "cookies": bool, "free_bytes"}` |
- `make_server(port: int, outdir: str, static_dir: str, queue: JobQueue, probe_fn=probe) -> ThreadingHTTPServer`; `main()` reads env `PORT` (default 8089) and `DOWNLOAD_DIR` (default `/downloads`).

- [ ] **Step 1: Tests** (server on port 0 in thread, `urllib.request`, fake probe and fake downloader): one test per route row, plus `test_files_rejects_traversal` (`/files/../../etc/passwd`, `/files/%2e%2e%2fx`) → 404, `test_download_header_unicode` (filename `Ö 🎵 "x".mp4` → header parses, `filename*` round-trips), `test_share_text_only` (`text="Titta https://vm.tiktok.com/Z/"` → Location `/?url=https%3A%2F%2Fvm.tiktok.com%2FZ%2F`).
- [ ] **Step 2:** FAIL. **Step 3:** Implement with `BaseHTTPRequestHandler`; ids matched by regex `^[0-9a-f]{10}$`; JSON bodies limited to 64 KB. `ytdlp_version` from `yt-dlp --version` cached 1 h.
- [ ] **Step 4:** PASS. **Step 5:** Commit `feat: http api`.

### Task 4: PWA frontend

**Files:** Create everything in `app/static/`.

**Interfaces — Consumes:** Task 3 routes.

Behaviour (Swedish copy):
- Top: input "Klistra in länk" + button **Klistra in** (clipboard read) + **Hämta info**. If page opened with `?url=`, fill and auto-probe. `?fel=ingen-lank` → toast "Hittade ingen länk i det du delade".
- Probe card: thumbnail, title, site, duration `m:ss`; four quality buttons from `/api/qualities`; pressing one POSTs job, clears card, toast "Lagd i kön".
- List "Nedladdningar": polls `/api/jobs` every 1 s while any job `köad/laddar`, else every 10 s. Each row: thumbnail, title, status pill (Köad / Laddar 42 % with bar / Klar · 312 MB / Fel: <error>), buttons **Spara i mobilen** (`<a href="/files/id" download>`, only when klar) and **Radera** (confirm "Radera filen från servern?").
- Settings sheet (⚙): yt-dlp version, free space, cookies upload (`<input type=file>` → POST text) / "Ta bort cookies", short Swedish help text on exporting cookies.txt.
- Style: dark, rounded cards, large touch targets, matches Hemmet-panelen look (dark bg `#0f1115`, card `#1a1d24`, accent `#4f8cff`), system font, mobile-first.
- `manifest.json`: name "Nedladdare", `display: standalone`, `start_url: "/"`, icons 192/512, `share_target: {"action":"/share","method":"GET","params":{"title":"title","text":"text","url":"url"}}`.
- `sw.js`: minimal (cache app shell, network-first for `/api`), required for installability.

- [ ] **Step 1:** Implement files. **Step 2:** Verify: run server locally with fake yt-dlp, load page in headless Chromium (Playwright if present, else manual curl checks of each static file + manifest JSON validity). **Step 3:** Commit `feat: pwa frontend`.

### Task 5: Docker + auto-update + docs

**Files:** `docker/Dockerfile`, `docker/entrypoint.sh`, `compose.yml`, `README.md`, `.dockerignore`

- Dockerfile: `python:3.12-slim`, `apt-get install ffmpeg`, `pip install yt-dlp`, copy `app/`, `EXPOSE 8089`, entrypoint.
- entrypoint.sh: `pip install -U --no-cache-dir yt-dlp || true`; background loop `while sleep 86400; do pip install -U yt-dlp; done &`; `exec python -m app.server`.
- compose.yml: service `nedladdare`, `build: .` (or image from GHCR later), `ports: ["8089:8089"]`, volume `./downloads:/downloads` (README tells how to point it elsewhere for Glimt), `restart: unless-stopped`, env `TZ=Europe/Stockholm`.
- README (Swedish): deploy in Dockhand from Git repo, Tailscale HTTPS (`tailscale serve` for port 8089 on machine "hemmet"), install as app in Chrome → "Lägg till på startskärmen", then Dela-menyn.

- [ ] **Step 1:** Write files. **Step 2:** `docker build` if Docker daemon is available here, else `bash -n docker/entrypoint.sh` and YAML parse of compose. **Step 3:** Full test run `python -m unittest discover -s tests -v` → all PASS. **Step 4:** Commit `feat: docker packaging`.
