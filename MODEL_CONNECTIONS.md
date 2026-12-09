# Model connections

Asrār can register and configure models through chat, the Models panel, or
the model API. Model registration uses supported adapters and connection
metadata; it does not generate or execute new Python provider code.

## Add models through chat

Examples:

> Add model openai/gpt-oss-20b using provider groq, with strengths fast_chat.

> Add https://openrouter.ai/anthropic/claude-haiku-4.5 through OpenRouter.

> Configure model claude-haiku to use native provider anthropic and model ID claude-haiku-4-5, then test it.

For a custom deployment, provide its exact model ID, API base, protocol, and
the **name** of its credential variable, for example `PRIVATE_AI_API_KEY`.
Enter the key value in the local `.env` file, not in chat.

The agent has four dedicated tools:

| Tool | Result |
|---|---|
| `list_models` | Registered models, credential presence, last validation, provider presets |
| `register_model` | Resolve/register connection, create missing empty credential placeholder, update routing strengths, test the connection |
| `configure_model` | Repair an existing ID, provider, endpoint, credential variable, protocol, or routing, then test |
| `test_model` | Check current credentials, model completion, and a streamed tool-result exchange |

Registration already tests the connection; the agent should not repeat the
test after a ready result. A test makes up to two small provider requests
under a 12-second overall deadline. The test tool itself cannot edit files
or run commands: its only permitted function returns a constant check result.

An existing matching connection is reused. Duplicate keys with different
settings require an explicit configuration update. Ambiguous catalog names
return candidates rather than registering the first substring match.

## Provider configuration

Supported protocols are `openai_compatible` (chat completions), `anthropic`
(Messages), and `google` (Generate Content). Presets include Anthropic,
Google, Groq, DeepSeek, Mistral, OpenRouter, Qwen, Kimi, Together, Cohere,
OpenAI, and xAI. A compatible new provider needs configuration rather than
a separate adapter module. Other API protocols still need an implemented
adapter; registration rejects invented protocol names.

Per-model connection fields are stored in `config/models.json`:

```json
{
  "id": "exact-provider-model-id",
  "provider": "private-ai",
  "protocol": "openai_compatible",
  "api_base": "https://your-provider.example/v1",
  "api_key_env": "PRIVATE_AI_API_KEY",
  "strengths": ["coding"],
  "priority": 5
}
```

## Reasoning effort and reply length

Two optional per-model fields tune each request:

| Field | Values | Effect |
|---|---|---|
| `reasoning_effort` | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | How much the model thinks before answering |
| `max_output_tokens` | a positive integer | Reply limit. By default this is 32,000 for Anthropic, 16,000 for Google and OpenAI, and 4,096 for other providers |

Pick the effort from the **Thinking** menu on a model's card in the Models
panel, ask in chat ("configure model claude-haiku with reasoning effort
high"), or use `PATCH /models/{key}` (`{"reasoning_effort": "high"}`). An
empty `reasoning_effort` or a `max_output_tokens` of `0` restores the
default. Changing only these two fields keeps the model's last connection
test result. Any other change marks the model untested.

Each provider receives the effort in its own format:

- **Anthropic.** Claude 4.6 and later use adaptive thinking with an effort
  level, mapped to the nearest level the model accepts. Claude 3.7–4.5 use a
  thinking budget, from 2,048 tokens (`low`) to 32,000 (`max`). On Claude 5
  models thinking cannot be switched off, so `off` becomes `low`.
- **Google.** Gemini 3 uses `thinkingLevel`; Gemini 2.5 uses `thinkingBudget`.
- **OpenAI and Groq.** Sent as `reasoning_effort`; OpenRouter receives it as
  `reasoning.effort`.
- **Local llama.cpp or vLLM servers.** Sent as `enable_thinking`.
- **DeepSeek, Mistral, Kimi and Qwen.** These providers ignore the setting.

Requests are also clamped to each Claude model's own output limit. Sampling
settings and forced tool choice are left out for Claude models that reject
them.

**Prompt caching.** Asrār keeps each task's system prompt identical from
round to round. For Claude it also marks the tool list, the system prompt
and the newest message as cache breakpoints, so later rounds read the
conversation from the cache. Cached input tokens appear in each answer's
activity line, in eval reports, and as `cache_read_tokens` in usage data.
OpenAI-compatible providers that report cached tokens are counted the same
way.

## Credentials and endpoints

The credential value stays out of the registry, model tool arguments, and
model-list responses. Missing credential variables get an empty `.env`
placeholder without changing existing values. A process-provided secret is
preserved instead of being masked by a new empty placeholder.

HTTPS is required for remote connections; localhost HTTP is allowed for
compatible local servers. API bases cannot contain embedded credentials,
queries, or fragments. An optional `PROVIDER_API_BASE` setting overrides
that provider's saved endpoint. `api_key_env` can select distinct credentials
for different deployments.

Gateway IDs preserve the organization prefix. In particular,
`anthropic/claude-...` from OpenRouter uses **OpenRouter** authentication and
endpoint. A native Anthropic ID such as `claude-haiku-4-5` uses Anthropic.
A Claude-branded model can be served by different companies; their keys
are not interchangeable.

## Remote model on Kaggle

`remote-qwen` serves **Huihui Qwen3.5 9B abliterated** (Q4_K_M GGUF) from a free
Kaggle GPU session through llama.cpp's OpenAI-compatible server and a Cloudflare
quick tunnel. The notebook defaults to that model and lists a 4B (closer to a
3B model) and a Q6_K alternative in its settings cell.

One-time setup:

1. `venv/bin/python scripts/remote_model.py key` creates `REMOTE_QWEN_API_KEY`
   in `.env` and prints it.
2. In Kaggle, create a notebook with **File → Import Notebook** from
   `scripts/kaggle/asrar_remote_qwen.ipynb`. Add a secret named
   `REMOTE_QWEN_API_KEY` with that value (**Add-ons → Secrets**) and attach it.
3. Session options: **GPU T4 x2** and **Internet on** (phone-verified account).

Each session:

1. **Run All** in Kaggle. The notebook installs llama.cpp `b12776` from its
   official CUDA build, or builds it from source if the prebuilt binary cannot see the GPU. It then downloads
   the model and starts the server bound to localhost. It refuses to expose the
   server unless an unauthenticated request gets HTTP 401. Then it opens the tunnel.
   Each step prints progress and has a time limit, so a stalled download or build
   ends with an error instead of running forever. Interrupted downloads resume.
2. Run the printed command locally:
   `venv/bin/python scripts/remote_model.py url https://<name>.trycloudflare.com`.
   That stores `REMOTE_QWEN_API_BASE` in `.env`, checks the key and the endpoint,
   and runs the same connection test as **Settings → Models → (model) → Test connection**.
3. Choose **Qwen3.5 9B Abliterated (Kaggle GPU)** in the model picker. Keep
   the Kaggle tab open. The last cell never finishes, on purpose: it restarts a
   dropped tunnel and prints the new URL. Stopping that cell leaves the server
   running, and **Run All** reuses the running server and its URL. Stop the
   session when you're done, to save GPU quota.

Don't use **Save Version → Save & Run All**. A saved version runs in the
background, and because the last cell never ends, it would hold a GPU for up to
12 hours. The notebook stops at once in that mode; use **Quick Save** instead.
If the editor stays at "Draft Session Starting", other sessions are usually
using your GPU allowance. Stop them under **View Active Events** (the
bottom-left icon with a number), check that you have GPU hours left this week,
and start the session again.

`REMOTE_QWEN_API_BASE` overrides the placeholder `https://remote-qwen.invalid/v1`
saved in `config/models.json`, so per-session URLs never change the registry.
In automatic routing, `remote-qwen` ranks after the hosted API models, so a
stopped Kaggle session does not delay normal tasks. Raise its priority if you want it
picked first.

### Small-model profile

A registry entry with `"small_model": true` gets a compact agent profile: a
shorter system prompt, a reduced tool list, a short history, and recovery of
tool calls written as text. It also waits up to 60 seconds for the first streamed
token, instead of 15 seconds for hosted APIs. The flag applies to the whole
provider name. The Models panel lists these entries under **Self-hosted**.

## Credential changes and Claude diagnosis

Restart the backend once to load this code upgrade. Afterward, each new
provider connection reads current `.env` settings. A changed key replaces
stale credentials and resets the provider's circuit breaker. The local file
is authoritative over an older process environment value, including an
intentionally empty value. Removing a previously observed file key does not
resurrect its old dotenv value from the process environment.

Use **Test connection** on the model's page in **Settings → Models** after changing a key. A prior validation is marked
stale when the local settings file changes. Credential presence is shown
separately from successful authentication and tool use.

Claude's direct-endpoint checks returned `Provider HTTP 401: invalid x-api-key`
with the configuration read at test time. This authentication failure differs
from an insufficient-credit error. Check which provider issued the key: use
a native Anthropic key for native Anthropic, an OpenRouter key for OpenRouter,
or the issuing gateway's endpoint for a gateway key. The test errors are
redacted; never paste key values into chat.

## Routing and status

Registration inserts a model into the supplied task strengths. Higher
priority ranks first among those candidates; manual selection remains
available. Removing a model also removes its task-map references.

Validation statuses distinguish `ready`, `missing_credentials`, `failed`,
`timeout`, `tool_calling_unverified`, `untested`, and a displayed `stale`
result after settings edits. A failed/timed-out/tool-incompatible model is
excluded from automatic routing. Fix it and test again; manual selection
is still available for diagnosis. A configured key alone does not establish
credit, authentication, model availability, or native tool compatibility.

The Models panel supports provider selection, custom endpoints, and per-model
tests. Chat registration refreshes the model picker without requiring a view
change. Empty, truncated, and error-bearing compatible streams are treated
as failures rather than successful empty answers.

## API

| Endpoint | Purpose |
|---|---|
| `GET /models` | List connections and current configuration/validation state |
| `GET /models/providers` | Supported provider presets and protocols |
| `POST /models/lookup` | Register using `name_or_url` plus optional provider/connection fields |
| `POST /models` | Register an exact ID and configuration |
| `PATCH /models/{key}` | Update specified connection fields, including `reasoning_effort` and `max_output_tokens` |
| `POST /models/{key}/test` | Validate the current connection |

The registration endpoints validate by default. An API client can pass
`"validate": false` to save an untested connection. Raw `api_key` fields are
rejected; use `api_key_env`. A saved row is not reported as ready unless its
probe passes. Registry updates use atomic replacement and serialize writes
within the backend process.

## Repeatable validation

```bash
venv/bin/python -m unittest discover -s tests -v
venv/bin/python scripts/smoke_models.py
```

The live smoke test asks a real model to register GPT-OSS 20B through Groq.
It uses a temporary registry, private temporary credential file, and temporary
database, and restricts tools to that registration and its validation. It
does not add a test model to the live registry.

The final live run called `register_model`, passed completion plus streamed
tool-result validation, and returned `MODEL_REGISTRATION_OK` in 5.68 seconds.
That is one integration observation, not a model-quality benchmark or an SLA.

Provider reference checks: [Cohere compatibility API](https://docs.cohere.com/v2/docs/compatibility-api)
and [xAI REST API](https://docs.x.ai/developers/rest-api-reference/inference).
The presets supply connection defaults; each model's actual compatibility
still depends on its live probe.

Native OpenAI chat requests use `max_completion_tokens`, following the
[current Chat Completions reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).
Compatible services that use `max_tokens` retain that parameter. Responses-only
models need a Responses adapter and are not made compatible by changing a URL.
