# Configuration Reference

Configuration uses YAML files and environment variables. A source checkout reads project-local files; installed deployments resolve paths from the installation settings. See [Configuration Files](#configuration-files) for path precedence.

## Environment Variables (`.env`)

### Production requirements

Set `FLASK_CONFIG=production` for production. Startup validation requires the secrets below and at least one valid, enabled LLM provider. Redis and a database must also be reachable, but local defaults are provided for development.

| Variable | Requirement | Description |
|----------|-------------|-------------|
| `SECRET_KEY` | Required | 64-character hexadecimal key for session signing |
| `ADMIN_PASSWORD` | Required | Supported Werkzeug password hash, not plaintext |
| `CELERY_TASK_SECRET` | Required | HMAC secret of at least 32 characters |

### Runtime endpoints

| Variable | Default or example | Description |
|----------|--------------------|-------------|
| `CELERY_BROKER_URL` | `redis://localhost:6379/0` | Redis URL used by Celery as its broker |
| `CELERY_RESULT_BACKEND` | `redis://localhost:6379/1` | Redis URL used for task results |
| `DATABASE_URL` | Production default: SQLite under `instance/prod.db` | SQLAlchemy database URL. Docker Compose sets its container path. |
| `FLASK_CONFIG` | `development` in `.env.example` | Set to `production` for a production deployment |

### Optional

| Variable | Default | Description |
|----------|---------|-------------|
| `SMTP_HOST` | `localhost` | SMTP server hostname |
| `SMTP_PORT` | `587` | SMTP port |
| `SMTP_USER` | | SMTP username |
| `SMTP_PASSWORD` | | SMTP password |
| `SMTP_FROM` | `noreply@ainews.dev` | Sender email address |
| `SMTP_USE_TLS` | `true` | Enable TLS for SMTP |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama API URL |
| `OPENAI_API_KEY` | | OpenAI API key |
| `ANTHROPIC_API_KEY` | | Anthropic API key |
| `GEMINI_API_KEY` | | Google Gemini API key |

Other provider API keys are listed in `.env.example`. Set a key only when an enabled provider references it.

### Generate a hashed admin password

Run the helper in a project environment with its dependencies installed. It prompts for the password without echoing it; avoid passing a password as a command-line argument because shell history and process listings may expose it.

```bash
uv run python scripts/hash_password.py
```

The helper requires at least 12 characters, including uppercase and lowercase letters, a digit, and a special character. It prints a Werkzeug `scrypt` hash for `ADMIN_PASSWORD`.

## Safe Fetch Configuration

Requests to untrusted source URLs use the SSRF-protected safe fetch client (`services/safe_fetch.py`). The following environment variables control its behavior:

| Variable | Default | Description |
|----------|---------|-------------|
| `SAFE_FETCH_MAX_REDIRECTS` | `5` | Maximum redirect hops before aborting |
| `SAFE_FETCH_MAX_BYTES` | `2000000` | Maximum response body size (bytes) |
| `SAFE_FETCH_CONNECT_TIMEOUT` | `5` | TCP connect timeout (seconds) |
| `SAFE_FETCH_READ_TIMEOUT` | `10` | Read timeout per chunk (seconds) |
| `SAFE_FETCH_TOTAL_TIMEOUT` | `20` | Total timeout including all redirects (seconds) |

**Production notes:**

- These values are read at process start and cached. Changing them requires a service restart.
- The fetch client falls back to defaults when it parses malformed values. Production startup also validates these settings and stops on malformed or out-of-range values, or when the total timeout is shorter than the connect and read timeouts combined.
- The byte limit prevents memory exhaustion when fetching untrusted content. Increase only if you have verified the source returns large but legitimate responses (e.g., full article HTML).
- The total timeout is a hard ceiling enforced before each redirect follow and each chunk read in the streaming loop. If `SAFE_FETCH_TOTAL_TIMEOUT` is less than `SAFE_FETCH_CONNECT_TIMEOUT + SAFE_FETCH_READ_TIMEOUT`, the connect timeout takes precedence.

## Theme Subsystem Configuration

The theme registry is built once at startup. The following environment variables
control its behavior:

| Variable | Default | Description |
|----------|---------|-------------|
| `THEMES_ENABLED` | `true` | Set `false` to disable the theme system; only the code-defined emergency theme remains. |
| `THEMES_CUSTOM_DIR` | empty | Directory of operator-provided Halloy-compatible `.toml` files. Empty disables external discovery. |
| `THEMES_ALLOW_CUSTOM` | `true` | When `false`, the custom directory is ignored even if configured. |
| `THEMES_DEFAULT` | empty | Fallback ID used before per-appearance defaults resolve. |
| `THEMES_DEFAULT_DARK` | `catppuccin-mocha` | Default theme for dark-mode requests. |
| `THEMES_DEFAULT_LIGHT` | `catppuccin-latte` | Default theme for light-mode requests. |
| `THEMES_MAX_FILE_BYTES` | `262144` | Per-file byte limit for external themes. Validated `1024..1048576`. |
| `THEMES_STRICT_CONTRAST` | `false` | When `true`, treats strict-promotable contrast warnings as errors during theme validation. Uses the same `STRICT_PROMOTABLE_CODES` classification as CLI `--strict`. |

**Production notes:**

- All values are read at process start; changes require a service restart.
- `THEMES_MAX_FILE_BYTES` outside the validated range blocks production startup (`_validate_themes()` in `config.py`).
- An invalid theme ID does not block startup; the registry falls back through `THEMES_DEFAULT` → `THEMES_DEFAULT_DARK` → `THEMES_DEFAULT_LIGHT` → the emergency theme (`__emergency__`).
- Setting `THEMES_CUSTOM_DIR` with `THEMES_ALLOW_CUSTOM=false` emits a warning at startup; the directory is otherwise ignored.
- See [`docs/halloy-theme-contract.md` §12](halloy-theme-contract.md) for the full contract (manifest format, external directory discovery rules, registry model, and restart semantics).

## Configuration Files

Configuration files are located via a 5-level precedence chain defined in `ainews_config/paths.py`. The CLI resolves paths at startup and reports provenance for each resolved path.

### Canonical Path Resolution

Each configuration file and directory is resolved through this precedence chain (highest priority first):

| Priority | Source | Example |
|----------|--------|---------|
| 1. Explicit | CLI option (`--config-dir`, etc.) | `ainews config path --config-dir /custom` |
| 2. Environment | `AINEWS_CONFIG_DIR`, `AINEWS_DATA_DIR`, etc. | `export AINEWS_CONFIG_DIR=/opt/ainews/config` |
| 3. Install metadata | `install-metadata.json` in config dir | Written by installer at setup time |
| 4. Platform default | OS canonical location | `~/.config/ainews/` on Linux |
| 5. Development | Repository-local fallback | `./config/` when `.git` is detected |

**Platform defaults:**

| Directory | Linux/macOS | Windows |
|-----------|-------------|---------|
| Config | `$XDG_CONFIG_HOME/ainews` (`~/.config/ainews`) | `%APPDATA%/ainews` |
| Data | `$XDG_DATA_HOME/ainews` (`~/.local/share/ainews`) | `%LOCALAPPDATA%/ainews` |
| State | `$XDG_STATE_HOME/ainews` (`~/.local/state/ainews`) | `%LOCALAPPDATA%/ainews` |

**Environment variables for path overrides:**

| Variable | Overrides |
|----------|-----------|
| `AINEWS_APP_DIR` | Application root directory |
| `AINEWS_CONFIG_DIR` | Configuration files directory |
| `AINEWS_DATA_DIR` | Data directory (database, backups) |
| `AINEWS_STATE_DIR` | State directory (transaction locks, staging) |
| `AINEWS_BACKUP_DIR` | Backup snapshots directory |
| `AINEWS_ENV_FILE` | `.env` file path |
| `AINEWS_PROVIDERS_FILE` | `providers.yaml` path |
| `AINEWS_PIPELINE_FILE` | `pipeline.yaml` path |
| `AINEWS_SOURCES_FILE` | `sources.yaml` path |
| `AINEWS_TOPICS_FILE` | `topics.yaml` path |
| `AINEWS_DATABASE_FILE` | SQLite database path |

Development mode is active when the CLI is run from a directory containing `.git` or `pyproject.toml`. In development mode, the repository root's `config/` and `instance/` directories are used as fallbacks before platform defaults.

Use `ainews config path` to see all resolved paths, their provenance, existence, and writability.

### Configuration Precedence

Values from different sources are merged with this precedence:

1. **Environment variables** (highest priority): override YAML values for any key
2. **YAML file values**: `providers.yaml`, `pipeline.yaml`, `sources.yaml`, `topics.yaml`
3. **Code defaults**: built-in defaults defined in the field registry

**Effective value resolution:**

- The `.env` file is loaded first and merged with the process environment. Process environment variables take precedence over `.env` values.
- YAML files support `${VAR}` interpolation: unresolved variables produce a diagnostic warning.
- CLI `config set` writes to the appropriate YAML file via atomic transaction with rollback.
- CLI `config unset` removes a YAML override, falling back to defaults.
- `config show` displays the effective value with provenance (where each value came from).

### Structured Diagnostics

The configuration system emits structured diagnostics during loading and validation. Each diagnostic has:

| Field | Description |
|-------|-------------|
| `severity` | `error` (blocks startup) or `warning` (informational) |
| `code` | Stable diagnostic code (e.g., `ROLE_PROVIDER_MISSING`) |
| `file` | Source file (`providers.yaml`, `pipeline.yaml`, `.env`, etc.) |
| `key` | Dotted configuration key (e.g., `pipeline.writer.provider`) |
| `message` | Human-readable description of the issue |
| `remediation` | Suggested fix (when available) |

**Common diagnostic codes:**

| Code | Severity | Meaning | Remediation |
|------|----------|---------|-------------|
| `PROVIDER_MISSING` | error | `default_provider` references a non-existent provider | Add the provider or change `default_provider` |
| `PROVIDER_DISABLED` | error | Default provider is disabled | Enable the provider or choose another |
| `ROLE_PROVIDER_MISSING` | error | Pipeline role references missing provider | Add the provider or reassign the role |
| `ROLE_PROVIDER_DISABLED` | error | Pipeline role references disabled provider | Enable the provider or reassign |
| `PROVIDER_DUPLICATE` | error | Duplicate provider ID in `providers.yaml` | Use unique provider IDs |
| `SOURCE_DUPLICATE` | error | Duplicate source ID in `sources.yaml` | Use unique source IDs |
| `SOURCE_TOPIC_MISSING` | error | Source references non-existent topic | Add the topic to `topics.yaml` or remove the reference |
| `TOPIC_DUPLICATE` | error | Duplicate topic ID in `topics.yaml` | Use unique topic IDs |
| `SCHEDULE_OUT_OF_RANGE` | error | Schedule or numeric value outside valid bounds | Set to a value within the documented range |
| `TIMEZONE_INVALID` | error | Newsletter timezone not in allowed list | Use a valid IANA timezone (e.g., `America/New_York`, `UTC`) |
| `SECRET_KEY_SHORT` | error | `SECRET_KEY` too short for production | Generate a 64-char hex key |
| `ADMIN_PASSWORD_PLAINTEXT` | error | `ADMIN_PASSWORD` is plaintext in production | Hash the password with `werkzeug` |
| `CELERY_SECRET_SHORT` | error | `CELERY_TASK_SECRET` too short for production | Generate a strong secret |
| `SAFE_FETCH_OUT_OF_RANGE` | error | Safe fetch env var outside valid range | Set to an integer within the documented bounds |
| `THEME_CONFIG_INVALID` | error | Theme env var is invalid or out of range | Set to a valid value per the theme configuration docs |
| `DOTENV_MALFORMED_LINE` | error | `.env` line missing `=` separator | Use `KEY=value` format |
| `YAML_PARSE_ERROR` | error | YAML syntax error | Fix YAML syntax |
| `ENV_VAR_UNRESOLVED` | warning | `${VAR}` in YAML not found in environment | Set the variable in `.env` or environment |
| `REDIS_URL_INVALID` | error | Redis broker or result backend URL cannot be parsed | Fix the URL syntax, host, or port |
| `REDIS_URL_MISMATCH` | warning | Broker and backend Redis URLs mismatched | Use consistent Redis URLs |

**Interpreting `config check` output:**

```bash
# Check configuration offline
ainews config check

# Include production-specific checks
ainews config check --production

# Machine-readable JSON output
ainews config check --json
```

The command reports errors and warnings. Exit code `0` means valid; exit code `3` means validation errors were found. Each diagnostic includes the source file, key, and remediation when available.

### `pipeline.yaml`: Processing Pipeline

Controls the AI processing stages: selector, researcher, writer, editor.

```yaml
pipeline:
  selector:
    enabled: true
    provider: ollama-local        # Provider ID from providers.yaml
    model: qwen3:8b
    max_tokens: 1024
    temperature: 0.2
    concurrency: 4
    timeout_seconds: 60
    min_score: 6                   # Minimum score (1-10) to select an article
    system_prompt: |               # Custom system prompt (optional)
      You are a news editor...

  researcher:
    enabled: true
    provider: ollama-local
    model: qwen3:8b
    max_tokens: 8192
    temperature: 0.0
    concurrency: 2
    timeout_seconds: 180
    web_search: true
    web_search_max_results: 5
    db_related_max: 5
    max_article_text_length: 6000

  writer:
    enabled: true
    provider: ollama-local
    model: qwen3:8b
    max_tokens: 4096
    temperature: 0.3
    concurrency: 1
    timeout_seconds: 180
    max_key_points: 5

  editor:
    enabled: true
    provider: ollama-local
    model: qwen3:8b
    max_tokens: 4096
    temperature: 0.0
    concurrency: 2
    timeout_seconds: 120
    max_tags: 3

newsletter:
  max_articles: 10
  send_time: "08:00"
  timezone: "America/New_York"
  site_url: "https://ainews.dev"

newsletter_pipeline:
  reader: { ... }   # Same structure as pipeline roles
  writer: { ... }
  editor: { ... }
```

**Role parameters:**

| Parameter | Description |
|-----------|-------------|
| `enabled` | Set `false` to skip this stage entirely |
| `provider` | Provider ID from `providers.yaml` |
| `model` | Model name to use |
| `max_tokens` | Max output tokens |
| `temperature` | Sampling temperature (0.0 = deterministic) |
| `concurrency` | Max parallel requests |
| `timeout_seconds` | Request timeout |
| `system_prompt` | Custom system prompt (uses built-in default if omitted) |

### `sources.yaml`: RSS/API Sources

```yaml
sources:
  - id: hackernews
    name: "Hacker News"
    type: api                          # rss, api, or web
    enabled: true
    schedule_minutes: 30
    config:
      list_url: "https://hacker-news.firebaseio.com/v0/topstories.json"
      list_method: "json_array"
      max_items: 30
      item_url: "https://hacker-news.firebaseio.com/v0/item/{id}.json"
      item_method: "json_object"
      fields:
        external_id: "$.id"
        title: "$.title"
        url: "$.url"
        author: "$.by"
        published_at: "$.time"
        published_at_format: "unix"
        text_content: "$.text"
        raw_score: "$.score"
      filters:
        - field: "$.type"
          equals: "story"
        - field: "$.score"
          min: 20
    topics:
      match_mode: keyword              # keyword or contextual
      include: [ai, privacy, security, programming, hardware]

  - id: techcrunch
    name: "TechCrunch"
    type: rss
    enabled: true
    schedule_minutes: 60
    config:
      feed_url: "https://techcrunch.com/feed/"
      max_items: 50
    topics:
      match_mode: contextual
      include: [ai, security, programming]
```

**Source types:**

| Type | Description |
|------|-------------|
| `rss` | RSS/Atom feed. Requires `feed_url` in config. |
| `api` | JSON API. Requires `list_url`, `item_url`, `fields`. |
| `web` | Web scraping. Requires `base_url`, `listing_url`, CSS selectors. |

### `topics.yaml`: Topic Categories

```yaml
topics:
  ai:
    display_name: "AI & Machine Learning"
    description: "Large language models, neural networks, AI safety..."
    color: purple
    icon: "svg/ai.svg"

  privacy:
    display_name: "Privacy"
    description: "Data protection, surveillance, encryption, GDPR..."
    color: orange
    icon: "svg/privacy.svg"

  security:
    display_name: "Security"
    description: "Vulnerabilities, CVEs, exploits, malware..."
    color: red
    icon: "svg/security.svg"

  programming:
    display_name: "Programming"
    description: "Languages, compilers, open source, developer tools..."
    color: green

  hardware:
    display_name: "Hardware"
    description: "GPUs, chips, semiconductors, processors..."
    color: blue
```

### `providers.yaml`: LLM Providers

```yaml
# Bare-metal Ollama (app runs on same host as Ollama):
providers:
  - id: ollama-local
    type: ollama
    enabled: true
    config:
      host: "http://localhost:11434"
      model: "qwen3:8b"

  - id: openai
    type: openai
    enabled: false
    config:
      api_key: "${OPENAI_API_KEY}"
      model: "gpt-4o-mini"

  - id: anthropic
    type: anthropic
    enabled: false
    config:
      api_key: "${ANTHROPIC_API_KEY}"
      model: "claude-sonnet-4-5-20250929"

  - id: minimax
    type: openai
    enabled: false
    config:
      api_key: "${MINIMAX_API_KEY}"
      base_url: "https://api.minimax.io/v1"
      model: "MiniMax-M2.5"

  - id: deepseek
    type: openai
    enabled: false
    config:
      api_key: "${DEEPSEEK_API_KEY}"
      base_url: "https://api.deepseek.com/v1"
      model: "deepseek-chat"

default_provider: ollama-local
```

**Provider types:**

| Type | Config keys |
|------|-------------|
| `ollama` | `host`, `model`, `max_tokens` |
| `openai` | `api_key`, `base_url`, `model`, `max_tokens` |
| `anthropic` | `api_key`, `model`, `max_tokens` |
| `gemini` | `api_key`, `model`, `max_tokens` |

Any `openai`-type provider is handled by the OpenAI-compatible adapter and works with MiniMax, DeepSeek, Zai (BigModel.cn), Groq, TogetherAI, and similar providers.

**Docker Ollama host values:**

| Deployment | Ollama `host` value |
|------------|---------------------|
| Bare metal | `http://localhost:11434` |
| Docker Compose Ollama service | `http://ollama:11434` |
| Host Ollama from container | `http://host.docker.internal:11434` |

> **Warning:** `localhost` inside a Docker container refers to the container itself, not the host. Using `http://localhost:11434` from Docker containers will silently fail at LLM call time. See [Deployment Guide](deployment.md#ollama-options).

**Production validation:** In production (`FLASK_CONFIG=production`), provider config is validated at startup:
- At least one provider must be enabled
- `default_provider` must point to an existing, enabled provider with valid configuration
- Enabled cloud providers (`openai`, `anthropic`, `gemini`) must have valid `api_key` (non-empty, resolved from env vars)
- Unknown provider types are rejected (must be `ollama`, `openai`, `anthropic`, or `gemini`)
- Disabled providers with placeholder keys are silently skipped
- Validation errors raise `RuntimeError` and prevent startup (fail-closed)

### `subagent:`: Subagent Configuration

Subagents are lightweight AI tasks that run within pipeline stages. Configuration lives under `subagent:` in `pipeline.yaml`:

```yaml
subagent:
  default:
    enabled: false
    provider: ollama-local
    model: qwen3:8b
    max_tokens: 2048
    temperature: 0.0
    timeout_seconds: 120
    max_retries: 1
    retry_delay: 5.0
  research:
    enabled: true
    tools:
      - web_search
      - context_notes
      - related_articles
  edit:
    enabled: true
    tools:
      - context_notes
      - related_articles
      - trend_memory
```

The `tools:` list controls which subagent tools are available for each stage. Available tools: `web_search`, `context_notes`, `related_articles`, `trend_memory`.

### `memory:`: Trend Memory Configuration

Tiered, LLM-judged memory for the editor. After each article is finalized, the LLM extracts 0–3 high-signal memory entries. The system is configurable:

```yaml
memory:
  ttl_days_low: 7              # Low-importance entries expire after 7 days
  ttl_days_medium: 30           # Medium-importance entries expire after 30 days
  ttl_days_high: 0              # High-importance entries never expire
  consolidation_cooldown_hours: 24      # Don't re-consolidate a topic within 24h
  max_entries_per_propose: 3     # LLM extracts max 3 entries per article
  consolidation_merge_window_hours: 72  # Low entries within 72h of a high entry get promoted
```

**Importance tiers:**
- `1` (low): Short-lived observations, expires in 7 days unless consolidated
- `2` (medium): Valid observations promoted by consolidation, expires in 30 days
- `3` (high): Major developments, no expiry: triggers consolidation of overlapping low entries

**How it works:**
1. After an article is finalized (`DONE`), `propose_trend_memory()` asks the LLM to extract 0–3 entries and stores them with tier-based TTL
2. The `edit_contextualization` subagent receives `{trend_memory}` in its prompt, letting the editor see prior patterns
3. Nightly at 3:30 AM, `consolidate_trend_memory` promotes low-importance entries to medium when a high-importance entry exists for the same topic, and purges expired entries

## Pipeline Stages

Articles flow through these stages:

```
crawl → extract → select → research → write → edit → done
```

| Stage | Description | Skippable |
|-------|-------------|-----------|
| `crawl` | Fetch RSS/API items from sources | No |
| `extract` | Extract full text from article URLs | No |
| `select` | LLM evaluates newsworthiness (score 1-10) | Yes: set `enabled: false` |
| `research` | LLM compiles research brief with external sources | Yes |
| `write` | LLM drafts condensed article | Yes |
| `edit` | LLM reviews and polishes draft, assigns tags | Yes |

If a stage is skipped, the article advances to the next stage with default content. If a stage fails after retries, it degrades gracefully and continues.

## Celery Beat Schedule

Scheduled tasks run via Celery Beat:

```python
Config.get_beat_schedule()  # reads from pipeline.yaml schedule: section
```

| Task | Default Schedule | Purpose |
|------|-----------------|---------|
| `run-all-sources` | Every 30 min | Crawl all active RSS/API sources |
| `retry-stuck-articles` | Every 60 min | Retry articles stuck in pipeline |
| `generate-newsletters` | Daily 8:00 AM | Generate and send newsletters |
| `cleanup-old-logs` | Daily 3:00 AM | Purge old pipeline logs |
| `cleanup-expired-verifications` | Every 15 min | Clean expired subscriber tokens |
| `cleanup-stale-limiter-slots` | Every 5 min | Release stale rate limiter slots |
| `consolidate-trend-memory` | Daily 3:30 AM | Promote low-importance memory |
| `cleanup-old-article-versions` | Daily 3:45 AM | Purge old article versions |
| `publish-scheduled-articles` | Every 5 min | Publish time-scheduled articles |
| `backfill-embeddings` | Daily 2:00 AM | Backfill missing article embeddings |
| `retry-failed-newsletter-deliveries` | Every 2 hours | Retry permanently failed newsletter emails |
| `recalculate-impact-scores` | Daily 4:00 AM | Recalculate article impact scores |
| `cleanup-inactive-subscribers` | Daily 1:00 AM | Remove inactive subscribers |
| `reconcile-narration-jobs` | Every 5 min | Recover recent missed publication hooks and expired TTS claims |
| `cleanup-tts-storage` | Daily 3:55 AM | Retain current audio and remove expired private files |

### Reloading Schedule

After modifying `pipeline.yaml`, call:

```python
from config import Config
from celery_app import celery_app
Config.reload_beat_schedule(celery_app)
```

Or via the admin API:

```bash
curl -X POST http://localhost:5000/admin/api/config/reload \
  -H "X-CSRFToken: ..."
```

All schedules are configurable via the `schedule:` section in `pipeline.yaml`.

### Optional TTS

Local narration is default-off and is configured in **Admin → Settings → Audio / TTS**. Its settings are database-backed and versioned; an operator can separately enable articles, immutable newsletter editions and bounded manual backfill. The native Apple Silicon worker runs in its own virtual environment and uses a hashed, revocable worker credential. Model licensing and setup are documented in [Optional narration](tts.md). No TTS setting installs MLX into the web or normal Celery environments.

### Schedule Configuration

```yaml
schedule:
  crawl_interval_minutes: 30
  retry_stuck_interval_minutes: 60
  generate_newsletters_hour: 8
  cleanup_old_logs_hour: 3
  cleanup_old_versions_hour: 3
  cleanup_old_versions_days_to_keep: 90
  cleanup_expired_verifications_interval_minutes: 15
  publish_scheduled_interval_minutes: 5
  cleanup_stale_limiter_interval_minutes: 5
  consolidate_trend_memory_hour: 3
  cleanup_old_versions_minute: 45
  backfill_embeddings_hour: 2
  retry_failed_newsletter_interval_hours: 2
  recalculate_impact_scores_hour: 4
  cleanup_inactive_subscribers_hour: 1
```
