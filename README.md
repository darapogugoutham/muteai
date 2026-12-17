# MuteAI

Monorepo with a FastAPI service, media processing worker, and Vite frontend.
The upload, review, render, and authentication API routes are available; the
frontend is still being built.

## Structure

- `backend/`: installable FastAPI package under `src/muteai_backend/`, with a startup test in `tests/`.
- `frontend/`: React + TypeScript + Vite workspace with a blank React entry point, ESLint, Prettier, and Vitest.
- `worker/`: installable Celery package under `src/muteai_worker/`, with the `muteai.process_job` analysis task and a Redis broker.
- `README.md` and `.env.example`: shared setup instructions and a non-secret configuration template; keep local values in ignored `.env`.
- `Makefile`, root package/configuration files, and `.gitignore`: shared development commands and exclusions for Python, Node, media, and local environment files.

## Local setup

Requirements: Python 3.11–3.13 for real-model transcription, Node.js 22 LTS,
npm, Make, and a running Redis server
at `localhost:6379` (or set `CELERY_BROKER_URL` to your broker).

Run from the repository root:

```sh 
python3 -m venv .venv
.venv/bin/python -m pip install -e ./backend -e ./worker --group dev
npm install
cp .env.example .env
.venv/bin/pre-commit install
make dev
```

`make dev` starts all three processes and stops the others if one exits. Stop
development with Ctrl+C. FastAPI serves at `http://localhost:8000` (built-in API
docs at `/docs`, health at `/health`); Vite normally serves at
`http://localhost:5173` and prints its actual URL. The frontend is intentionally
blank.

## Docker Compose development stack

Docker Compose starts the API, Celery worker, Redis, PostgreSQL, and the Vite
development server. The API and worker images include FFmpeg. PostgreSQL has a
persistent named volume; the application does not access the database yet.
Redis is the worker's message broker. Source directories are mounted so backend
and frontend changes appear during development.

Set the PostgreSQL variables in your local `.env` using `.env.example` as a
template. If `.env` already exists, add the new `POSTGRES_DB`, `POSTGRES_USER`,
and `POSTGRES_PASSWORD` lines rather than overwriting your values. The Compose
worker uses `redis://redis:6379/0` internally; `CELERY_BROKER_URL` in `.env`
is for `make dev` on the host. `API_PORT` and `FRONTEND_PORT` are optional host
port overrides. All required Compose variables are listed in `.env.example`.

```sh
docker compose up --build --wait -d
docker compose ps
curl -i http://localhost:8000/health
docker compose exec api ffmpeg -version
docker compose exec worker ffmpeg -version
```

The health request should return HTTP 200 with `{"status":"ok"}`. `docker
compose ps` should show all five services healthy. Open the Vite server at
`http://localhost:5173`. If you already run `make dev`, stop it first or change
`API_PORT` and `FRONTEND_PORT` in `.env` and use those ports in the URLs above.
Stop the stack with `docker compose down`; the PostgreSQL volume is retained.

The backend and worker load `.env` from the repository root. Frontend environment
variables belong in `frontend/.env.local`; only expose public values with Vite's
`VITE_` prefix. Never put secrets in frontend configuration.

## Shared commands

| Command | Purpose |
| --- | --- |
| `make dev` | Run FastAPI, Vite, and Celery together; requires Redis. |
| `make test` | Run Python pytest and frontend Vitest. |
| `make lint` | Check Python Ruff/mypy, TypeScript types, ESLint, and frontend formatting. |
| `make format` | Apply Python lint fixes and format Python/frontend source. |

The backend has a FastAPI startup smoke test. Vitest permits an empty frontend
suite during scaffolding. Add behavioral tests alongside future application
logic. The Python checks use `.venv/bin/python` by default; override with
`make PYTHON=/path/to/python test` if needed.

The pre-commit hooks run Ruff on Python files and Prettier on frontend files.
They use the locally installed `.venv` and `node_modules`. GitHub Actions runs
Python lint/tests and frontend lint/tests on every push and pull request.

## Database schema

SQLAlchemy models in `backend/src/muteai_backend/models.py` define four tables:

| Table | Purpose |
| --- | --- |
| `users` | Account ID, unique email, creation time. |
| `jobs` | Owner, prompt, processing status, timestamps, and failure message. |
| `detected_intervals` | Time ranges and optional matched text for a job. |
| `files` | Input/output file references, type, and optional size for a job. |

`jobs.status` is a PostgreSQL enum: `queued`, `transcribing`, `detecting`,
`awaiting_review`, `rendering`, `done`, or `failed`. Call `Job.transition_to()`
to follow that order; any active state can move to `failed` with a nonempty
error message. `done` and `failed` are terminal. The database also rejects a
failed job without an error message and invalid interval time ranges.

The initial Alembic revision creates the tables and indexes. Apply it to the
Compose PostgreSQL service after rebuilding the API image:

```sh
docker compose build api
docker compose run --rm api alembic -c /app/backend/alembic.ini upgrade head
```

Run `docker compose run --rm api alembic -c /app/backend/alembic.ini current`
to see the applied revision. For a separately managed PostgreSQL database,
export `DATABASE_URL` with a `postgresql+psycopg://` URL, then run
`.venv/bin/python -m alembic -c backend/alembic.ini upgrade head`. Compose
sets its internal URL automatically. Tests use SQLite to check migration
round-trips and state rules without requiring a running PostgreSQL server.

## Direct uploads and jobs

Set `MUTEAI_JWT_SECRET` in ignored `.env` to a unique value of at least 32
bytes (`openssl rand -hex 32` generates one). `POST /auth/register` accepts
`{"email":"you@example.com","password":"at least 12 characters"}` and returns a
15-minute JWT access token. `POST /auth/login` returns a new token for a valid
email and password. Passwords are stored as Argon2id hashes. Send
`Authorization: Bearer <access_token>` on every `/jobs` request. Job ownership
comes from that token; another user receives 404 for a job they do not own.
Existing users without a password hash cannot log in; they need an out-of-band
account migration because a password reset flow is not implemented. The API
limits each authenticated user to 10 valid job-creation attempts per hour using
a shared Redis counter; excess
requests receive 429 with `Retry-After`.

Set `MUTEAI_S3_BUCKET` to a private S3 bucket and provide AWS credentials to
the API (or use an IAM role). The signing identity needs permission to upload
objects and read their metadata. Rebuild the API image after dependency changes.
`POST /jobs` accepts JSON with `filename`, `content_type`, `size_bytes`, and
`prompt`; do not send a `user_id`. Supported pairs are `.mp4` /
`video/mp4`, `.mov` / `video/quicktime`, `.mkv` / `video/x-matroska`, and `.webm` /
`video/webm`. The declared size must be between 1 byte and 500 MiB.

The response contains the job ID and a presigned S3 **POST** `url` and `fields`.
Send all returned fields plus the file as a multipart form directly to that URL.
The form expires after 15 minutes and its signed policy limits the upload size
and content type. Once S3 reports a successful upload, call
`POST /jobs/{id}/start`. The API checks the S3 object's size and media type,
then sends `muteai.process_job` to Celery and records `enqueued_at` to reject
duplicate starts. The worker downloads the video to a temporary directory,
extracts and transcribes audio, detects intervals using local rules for
profanity or a single word and the configured LLM for broader prompts, then
saves matched intervals and sets the job to `awaiting_review`. It records a
failure message and removes temporary files if processing fails. Its own log
messages are single-line JSON with `job_id` on every line. Rebuild the worker
image to install its new database and S3 dependencies. The upload metadata
check does not inspect video bytes; FFmpeg validates media when the worker
extracts audio.

`GET /jobs/{id}` returns status, error, aligned transcript words, and detected
intervals. `PATCH /jobs/{id}/intervals` replaces the list with reviewed time
ranges and confirms the review; an empty list confirms that nothing should be
muted. `POST /jobs/{id}/render` accepts `{"mode":"mute"}` or
`{"mode":"beep"}` and returns 409 until review is confirmed. The render task
downloads the input, applies the reviewed intervals, uploads an MP4, and sets
the job to `done`. `GET /jobs/{id}/download` then returns an S3 download URL
valid for one hour. Apply the latest Alembic migration and rebuild both API
and worker images before using these routes.

## Transcription

`worker/src/muteai_worker/transcription.py` exposes `transcribe(wav_path)` and
returns `Word` values with text, start/end seconds, and an alignment score in
`confidence` when WhisperX provides one. Words that cannot be aligned to valid
timestamps are omitted. The score reflects alignment quality, not a calibrated
probability that the recognized text is correct.

WhisperX uses faster-whisper to recognize speech, then selects a language-specific
wav2vec2 alignment model to place recognized words against the audio waveform.
The worker Docker image installs WhisperX. For a host installation with Python
3.11–3.13, install the optional extra with
`.venv/bin/python -m pip install -e './worker[asr]'`. The first real run downloads
model weights. Set `WHISPERX_MODEL_SIZE` to choose the recognition model (default
`small`); `WHISPERX_DEVICE` defaults to `cpu`, and `WHISPERX_COMPUTE_TYPE`
defaults to `int8`. Compose passes these settings to the worker from `.env`.

Normal `make test` runs mocked WhisperX tests without loading models. A short
synthetic speech clip is committed at `worker/tests/fixtures/known_speech.wav`.
To run the opt-in real-model check after installing the ASR extra, use
`.venv/bin/python -m pytest -m integration worker/tests/test_transcription.py`.

`worker/src/muteai_worker/targets.py` provides the pure `find_targets(words,
targets, duration=...)` matcher. Pass words or phrases such as `["hello", "shut
up"]`, or pass `"profanity"` to use the bundled list. Matching ignores case and
punctuation. Each match gains 100 ms on both sides, is clamped to the clip
duration, and overlaps are merged. If `duration` is omitted, the latest word end
is used as the limit; pass the full clip duration to include trailing silence.

`worker/src/muteai_worker/prompt_interpretation.py` provides
`interpret_prompt(prompt, transcript_segments)`. It accepts the `Word` list from
`transcribe` and uses the configured LLM to choose transcript word-index spans. The
JSON schema contains no timestamps: every returned interval is computed from
validated transcript word boundaries. Invalid or out-of-range model output is
retried once, then rejected. The optional `client=` argument supports mocked
tests without a network call. To use the real client outside Docker, install
`.venv/bin/python -m pip install -e './worker[llm]'`. Choose `openai` or `groq`
with `MUTEAI_LLM_PROVIDER` in ignored `.env`, then set that provider's key in
`OPENAI_API_KEY` or `GROQ_API_KEY`. The default model is `gpt-4o-mini` for
OpenAI and `openai/gpt-oss-20b` for Groq; `MUTEAI_LLM_MODEL` overrides it.
Compose installs the LLM extra in the worker image and passes these variables
to the worker. Groq has a limited free API tier, but its key cannot be used as
an OpenAI key. Groq's Responses API does not accept `store`, so that option is
sent only to OpenAI. No real provider call is made by the tests.

`worker/src/muteai_worker/render.py` provides `render(video_path, intervals,
mode="mute")` and `mode="beep"`. It creates a new MP4 beside the input video and
leaves the input untouched. Mute mode silences the selected audio ranges; beep
mode replaces them with a 1 kHz tone. Outside the intervals, audio passes through
the filter graph, though FFmpeg re-encodes the output audio to AAC. An empty
interval list produces a byte-for-byte copy. This renderer is not yet connected
to a Celery task, API endpoint, or frontend action.

## Video CLI

From the repository root, install the ASR extra on Python 3.11–3.13 and run:

```sh
.venv/bin/python -m pip install -e './worker[asr,llm]'
.venv/bin/python -m muteai input.mp4 --prompt "mute bad words" --mode beep --out clean.mp4
```

WhisperX does not support Python 3.14, so a `.venv` created with 3.14 cannot
run transcription. If you already built the worker Docker image, run the CLI
with its Python 3.11 environment instead:

```sh
docker compose run --rm -v "$PWD:/app/repo" -w /app/repo worker python -m muteai input.mp4 --prompt "mute bad words" --mode beep --out clean.mp4
```

`input.mp4` must exist in the repository root for these example commands. Use
a path to your own MP4 otherwise. The first model run can download weights.

The CLI extracts audio, transcribes it, prints each detected word and its
timestamps, shows the selected intervals, and asks before rendering. Pass
`--yes` to skip the confirmation. `mute bad words` uses the bundled profanity
list; `mute <word>` matches a single word locally. Broader requests use the
configured LLM provider and need its API key in `.env`. The CLI reads `.env`
from the repository root. It keeps the input unchanged and refuses to replace
an existing output file. Its temporary extracted WAV is removed after the run.
The fixture integration test runs the real FFmpeg stages with a mocked speech
model so it remains fast in CI; the opt-in transcription integration test uses
the real model.

Use `npm run build --workspace frontend` for a frontend production build.
Commit the root `package-lock.json` generated by the first `npm install` for
repeatable Node dependency installs. Python dependency ranges are declared in
each package; a Python dependency lock has not been generated yet.
