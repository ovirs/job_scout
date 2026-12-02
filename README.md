# Job Scout

Job Scout collects the Job Postings you find, evaluates each against your Career Profile and Deal Breakers, and helps you apply. See [GLOSSARY.md](GLOSSARY.md) for its language and [docs/adr/](docs/adr/) for its decisions.

The webapp lives in [webapp/](webapp/): a FastAPI backend with a Procrastinate background worker in [webapp/backend/](webapp/backend/), and a React single-page app in [webapp/frontend/](webapp/frontend/).

## Run the app

You need Docker with Compose.

```sh
docker compose up --build
```

Then open <http://localhost:5173>. Compose starts Postgres, applies the migrations, and runs the API (<http://localhost:8000/docs>), the background worker and the frontend.

Job Scout is a local, single-user app. It has no login, and it stores Provider keys unencrypted, so anyone who can reach it can use them. Compose publishes the API and the frontend on `127.0.0.1` only; do not expose them directly to a network or deploy the app as it is. To reach it from other devices, put it behind a reverse proxy that restricts who can reach it (see `FRONTEND_ALLOWED_HOSTS` below). The frontend container runs the Vite dev server, not a production build.

All configuration comes from environment variables, each with a default in [compose.yaml](compose.yaml): `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `API_PORT`, `FRONTEND_PORT` and `FRONTEND_ALLOWED_HOSTS`. Set them in your shell or in a `.env` file next to `compose.yaml`. The backend itself reads `DATABASE_URL`.

`FRONTEND_ALLOWED_HOSTS` is for running behind a reverse proxy that you control: a comma-separated list of hostnames (for example `job-scout.internal.example.com`) that the frontend accepts besides `localhost` and IP addresses. Vite otherwise answers any other `Host` with "Blocked request. This host is not allowed." Unset or empty keeps that default. It is not a way to expose the app publicly: the app still has no login, so the proxy must restrict who can reach it (for example to a few trusted devices on your LAN). The proxy must pass websockets through for hot reload to work.

On first run the app opens on a setup screen: add an API key for a Provider (Anthropic, OpenAI or Google) and the app checks it against the Provider before saving it, then pick the model (and effort, where the model has one) that every LLM step starts with. Keys live in the app's database, per owner and unencrypted ([ADR-0006](docs/adr/0006-provider-keys-are-stored-per-owner-unencrypted.md)); replace or remove them on the Settings page, without a restart. A key, model or effort left in an old `.env` is ignored.

The background worker makes every LLM call, with the model each run was queued with. A run you start (pasting a Clipping, retrying one, running an Evaluation again, generating or revising a Cover Letter) takes the model and effort picked beside its button, which starts at its step's default from Settings (reading a Clipping, evaluating a Job Posting, writing a Cover Letter), or, for a retry, at what the failed run used. A run that starts on its own (the Evaluation queued when you confirm a Clipping or start an Application) takes its step's default; if that can no longer be used (its key removed, its model hidden or no longer listed) it fails at once, pointing to Settings, and Settings warns about it. Each Evaluation and Cover Letter draft shows the Provider, model and effort it was made with. The only LLM setting in the environment is:

- `LLM_RETRY_WAIT_SECONDS`: how long a failed LLM call waits before the queue tries it again (default 30). After three failed attempts the reason is shown and the user retries by hand. An Evaluation whose answer fails a check (a quote not in the posting, a missing verdict, a score out of range, too many flags) counts as failed too. A request the Provider rejects as invalid (an effort the model does not take, an unknown model, a bad key) fails at once, without a retry.

Prompts live in `webapp/backend/src/job_scout/prompts/`, one file per step, each starting with a `version:` header that every LLM-produced record stores. Bump the version whenever you change a prompt's text.

## Test

The backend tests drive the HTTP API against a real Postgres, which they start in a throwaway container, so Docker must be running. Queued tasks run to completion inside the test. You need [uv](https://docs.astral.sh/uv/).

```sh
cd webapp/backend
uv run pytest          # tests
uv run mypy src tests  # type checks
uv run ruff check .    # lint
uv run lint-imports    # the backend's package order (also run by the tests)
```

The browser tests drive the React app in headless Chromium, against the API and the fake LLM: a smoke test that sets up a Provider and a default model on an empty database, then pastes, confirms and saves a posting, a test of the Settings page, and tests of the Markdown editor on the Document pages. They need the frontend's packages (`npm ci` in `webapp/frontend`) and Chromium (`uv run playwright install chromium` in `webapp/backend`, once). Leave them out with `uv run pytest -m "not browser"`.

Type-check the frontend with `npm run typecheck` in `webapp/frontend`.

## Develop

- **API client**: the frontend's client in `webapp/frontend/src/api` is generated from the backend's OpenAPI schema. After changing the HTTP API, run `npm run generate-api` in `webapp/frontend` (it needs uv) and commit the result.
- **Migrations**: after changing the models, create a migration with `DATABASE_URL=... uv run alembic revision --autogenerate -m "..."` in `webapp/backend` against a migrated database, review it, and apply it with `uv run python -m job_scout.migrations`.

## Backend layout

The backend in `webapp/backend/src/job_scout/` has one package per domain concept ([ADR-0004](docs/adr/0004-backend-code-is-one-package-per-domain-concept.md)). A change to one concept should stay inside its folder. Every package has the same four files, except that a package with no routes of its own (`triage`, `llm_runs`) has no `routes.py`:

- `routes.py`: the FastAPI routes. They parse the request, call the package and map its errors to HTTP. They hold no rules.
- `schemas.py`: the Pydantic request and response models.
- `models.py`: the package's SQLAlchemy tables.
- `domain.py`: the package's rules and queries.

Some packages have more modules: `prompt.py` (building an LLM prompt), `tasks.py` (a background task the worker runs), `extraction.py` (what the LLM returns) and `generation.py` (what a Cover Letter generation is written from and how its draft is stored, shared by `domain.py` and `tasks.py`).

A package imports only from the packages below it. From the top:

1. `posting_view`: how a Job Posting appears in lists and on its page
2. `notes`, `cover_letters`
3. `clippings`, `applications`
4. `triage`, `evaluations`
5. `posting_text`: a Job Posting as the LLM reads it, and the check that a quote is in it; `llm_runs`: the lifecycle of every background job that calls the LLM (queueing, status, retries, failures, and stuck runs), which each feature plugs into with a job in its `tasks.py`
6. `user_inputs`, `job_postings`, `settings`: how the owner has set the app up to run (their Provider keys; the models offered with them: each Provider's listing cached for a day, hidden models and the snapshots switch; and each step's default model choice), which every LLM run reads

Packages on the same line don't import each other. Above them all is the wiring that starts the app: `app` (the API), `worker`, `runtime`, `tables`, and the LLM adapters and model listings in `llm/` (`llm/providers.py` picks them by Provider; each Provider's filtering rules for its listing are in `llm/<provider>_models.py`; OpenAI's and Gemini's schema dialects are in `llm/openai_schema.py` and `llm/gemini_schema.py`, and what each adapter and listing share about connecting in `llm/openai_client.py` and `llm/gemini_client.py`). Below them all is what every package may use: `db`, `config`, `prompts`, `llm.interface`, the task `queue`, `owners`, and what routes share (`routing`, `fields`).

- **Coordinating several concepts:** code that does this goes in the highest package involved. It never goes in a lower package reaching up.
- **Shared code:** goes in a module named for a concept, never `utils` or `common`.
- **Exceptions:** a few are allowed, each listed with its reason in the `[tool.importlinter]` contract in `webapp/backend/pyproject.toml`.
  - Any route may return a Job Posting as `posting_view` shows it.
- **Foreign keys:** they name tables by string, so they need no imports. A `relationship()` to a higher package quotes the class name and imports it only under `TYPE_CHECKING`.

`uv run lint-imports` checks the order, and `tests/test_architecture.py` runs that same check.

- **Adding a package:** give it a line in the contract (the check fails until you do), and add its `models.py` to `job_scout/tables.py`. `tables.py` registers every table for SQLAlchemy and Alembic. A package missing from it is invisible to autogenerated migrations.

## License

[MIT](LICENSE)
