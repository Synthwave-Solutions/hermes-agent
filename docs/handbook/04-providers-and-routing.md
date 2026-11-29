# 4. Model providers, routing, retries and failover

This chapter explains how the engine decides **where** a model call goes (runtime provider resolution),
how SynthPulse routes everything through one model gateway, and what happens when a call fails (error
classification, retries, credential rotation, fallback chain, auto-recovery).

Upstream long form: `website/docs/developer-guide/provider-runtime.md`,
`website/docs/developer-guide/adding-providers.md`, `website/docs/developer-guide/model-provider-plugin.md`.

## 4.1 Moving parts

| Concern | File |
|---|---|
| Runtime resolution ladder | `hermes_cli/runtime_provider.py::resolve_runtime_provider` (+ `runtime_provider_custom.py`, `runtime_provider_backends.py`) |
| Resolution-time fallback | `hermes_cli/runtime_provider.py::resolve_runtime_with_fallback` |
| Provider registry and auth | `hermes_cli/auth.py::resolve_provider`, `providers/` (`ProviderProfile`, `register_provider`, `get_provider_profile`) |
| Provider plugins | `plugins/model-providers/<name>/` (bundled), `$HERMES_HOME/plugins/model-providers/<name>/` (user, overrides bundled) |
| Fallback chain config | `hermes_cli/fallback_config.py::get_fallback_chain`, `scoped_fallback_chain` |
| Model gateway enforcement (SynthPulse) | `agent/model_gateway.py` |
| Automatic model routing (SynthPulse) | `agent/model_tiering.py`, `agent/SEMANTIC_ROUTING.md`, `agent/semantic_model_routing.py` |
| Error taxonomy | `agent/error_classifier.py` (`FailoverReason`, `ClassifiedError`, `classify_api_error`) |
| Error handling phase | `agent/turn_api_error.py::handle_api_error`, `agent/turn_recovery.py` |
| Runtime fallback | `agent/chat_completion_helpers.py::try_activate_fallback`, `agent/route_binding.py::bind_route_entry`, `agent/fallback_cooldown.py` |
| Routed failover compaction (fork) | `agent/routed_failover.py` |
| Credential pools | `agent/credential_pool.py` and siblings |
| Backoff | `agent/retry_utils.py`, `agent/turn_recovery.py::compute_error_backoff` |
| Post-exhaustion auto-recovery | `agent/turn_recovery_autorecover.py` |
| Auxiliary (side) model calls | `agent/auxiliary_client.py::_resolve_auto_route` |
| Context window metadata | `agent/model_metadata.py` and `model_metadata_*` siblings |

## 4.2 The resolution ladder

`resolve_runtime_provider(requested=None, explicit_api_key=None, explicit_base_url=None, target_model=None)`
returns a runtime dictionary with at least `provider`, `api_mode`, `base_url`, `api_key` and `source`.
The ladder is documented in the function docstring; order is behaviour, each rung returns or falls
through:

```mermaid
flowchart TD
    req["resolve_requested_provider(requested)"] --> gw{"model_gateway.enforced()?"}
    gw -->|yes| mg["_resolve_model_gateway_runtime: everything goes to the gateway"]
    gw -->|no| dis["1. disabled-provider guard: providers.NAME.enabled false"]
    dis --> sc["2. requested-name shortcuts: moa, anthropic at azure, azure-foundry, vertex"]
    sc --> nc["3. named custom provider, llamacpp alias, bare-custom alias"]
    nc --> lb["4. local-endpoint bypass: config base_url at a non-cloud host"]
    lb --> ex["5. auth.resolve_provider plus explicit api key or base url"]
    ex --> pool["6. credential pool"]
    pool --> oauth["7. OAuth stores, external-process, anthropic env, bedrock, registry api-key providers"]
    oauth --> orf["8. OpenRouter or bare-custom fallback (always yields)"]
    orf --> ovl["9. model.openai_runtime overlay may switch api_mode to codex_app_server"]
    mg --> out["runtime dict"]
    ovl --> out
```

Precedence for normal runs is: explicit CLI or runtime request, then `config.yaml` model and provider,
then environment variables, then provider defaults. The saved choice wins over a stale shell export.

API keys are scoped to their own base URL (for example an OpenRouter key is only sent to OpenRouter
endpoints), see "OpenRouter, AI Gateway, and custom OpenAI-compatible base URLs" in the upstream
provider-runtime doc.

### API modes

| `api_mode` | Used for | Adapter |
|---|---|---|
| `chat_completions` | OpenAI-compatible endpoints (the default) | `openai.OpenAI` |
| `codex_responses` | OpenAI Responses API (Codex and Responses-only gateways) | `agent/codex_responses_adapter.py` |
| `anthropic_messages` | Native Anthropic Messages API | `agent/anthropic_adapter.py` |
| `codex_app_server` | Opt-in: the whole turn runs in the Codex app-server subprocess | `agent/transports/` |

Other native adapters exist for Bedrock, Gemini and Vertex (`agent/bedrock_adapter.py`,
`agent/gemini_native_adapter.py`, `agent/vertex_adapter.py`).

### Resolution-time fallback

`resolve_runtime_with_fallback(config, ...)` wraps the ladder for the gateway and oneshot paths. Only an
`AuthError` from the primary (missing or expired credentials, exhausted quota, cooled-down pool) walks
`get_fallback_chain(config)`. A `ValueError` (a typo such as an unknown provider) propagates unchanged so a
mistake is never silently rerouted. When every entry fails, the **primary** error is re-raised.

## 4.3 SynthPulse: one model gateway for everything

`agent/model_gateway.py` is the engine's single source of truth for the managed-service contract: every
model call of an installation goes through its one OpenAI-compatible model gateway (a router such as
OmniRoute) with the caller's own key, and is traced with organisation, installation, module and
principal.

- Configuration: the `model_gateway` block in `config.yaml` (defaults in
  `hermes_cli/config_defaults_synthpulse.py`: `base_url: ""`, `enforce: false`, `module: "engine"`,
  `user_field: "pseudonym"`, `session_header: "X-SP-Session"`) plus the installation env contract
  `SP_MODEL_GATEWAY_URL`, `SP_MODEL_GATEWAY_KEY_FILE`, `SP_MODEL_GATEWAY_ENFORCE`, `SP_AUDIT_ORG_SALT_FILE`.
- `enforced()` is consulted by model client entry points. With `model_gateway.enforce: false` (the
  default) and no base URL nothing changes. With enforcement on, every model client resolves to the
  gateway, a direct provider route raises `ModelGatewayRefused`, and an unusable gateway raises
  `ModelGatewayUnavailable` rather than paying for a direct lane.
- `tool_backend_allowed()` is the hook that speech, transcription, image and video tools call before
  picking a backend.
- Identity: the OpenAI `user` field is a pseudonym (`u_` plus 12 hex characters of an HMAC over the
  person's e-mail with the organisation salt, `pseudonym()`), plus a session header
  (`identity_headers()`). The module never reads a provider key and never names a provider host.

When the gateway is reached as a **named custom provider** (`custom:omniroute`, configured under
`providers.omniroute` or `providers["custom:omniroute"]`), several fork notes apply:

- `docs/explicit-router-metadata.md`: no native LM Studio, Ollama, llama.cpp or vLLM hardware probes for
  the router, even on loopback.
- `docs/router-context-catalog.md`: context reconciliation reads the models catalog directly, not
  `/v1/models/{model}`.
- `docs/router-cached-context-recheck.md`: rechecking an already known context window uses 0.5 s timeouts.
- `docs/router-provider-wait-timeouts.md`: router requests use remote-provider stale limits (180 s
  streaming, 90 s non-streaming) instead of local-model patience. The WebUI must pass `requested_provider`
  so the named identity survives normalization to the compatible `custom` or `openai` client.
- `docs/background-review-provider-identity.md`: background review forks keep the named provider.
- `docs/endpoint-metadata-cache.md`: metadata caches are keyed on home, endpoint and credential.
- `docs/lmstudio-metadata-probe.md` and `docs/local-protocol-probe-latency.md`: cheaper local server
  detection during context reconciliation.

### Automatic model routing

For the `synthwave-auto` model alias, `model.routing` enables a bounded prompt classifier
(`agent/model_tiering.py`, documented in `agent/SEMANTIC_ROUTING.md`). It picks only from configured
`candidates`, may set the reasoning effort, writes only the outgoing request's model and reasoning, and
never changes the system prompt, tools or history. A turn is classified once and reassessed once after tool
work begins. Failure keeps the original request. `model.tiering: false` disables it.

## 4.4 Error classification

Every exception from a model call is classified by `agent/error_classifier.py::classify_api_error` into a
`ClassifiedError` with a `reason` and recovery hints (`retryable`, `should_compress`,
`should_rotate_credential`, `should_fallback`). The loop acts on the hints instead of re-parsing errors.

| Group | `FailoverReason` values | Typical action |
|---|---|---|
| Auth | `auth`, `auth_permanent` | refresh or rotate credential, then abort |
| Money and limits | `billing`, `rate_limit`, `upstream_rate_limit`, `model_entitlement` | backoff, rotate pool key, fall back |
| Provider health | `overloaded`, `server_error`, `timeout`, `upstream_blocked` | backoff and retry, rebuild client, fall back |
| Size | `context_overflow`, `payload_too_large`, `image_too_large`, `image_corrupt` | compress, shrink or strip images |
| Request shape | `format_error`, `role_alternation`, `invalid_encrypted_content`, `multimodal_tool_content_unsupported`, `reasoning_mandatory`, `llama_cpp_grammar_pattern` | repair the request and retry |
| Routing | `model_not_found`, `provider_policy_blocked`, `data_policy_denied` | fall back to another model |
| Content | `content_policy_blocked` | do not retry unchanged |
| Stuck output | `incomplete_response` | hand the turn to the next fallback |
| Provider specific | `thinking_signature`, `long_context_tier`, `oauth_long_context_beta_forbidden`, `ssl_cert_verification` | targeted repair or guidance |
| Unknown | `unknown` | retry with backoff |

## 4.5 The error handling phase

`agent/turn_api_error.py::handle_api_error` runs the recovery steps in a fixed order:

```mermaid
flowchart TD
    e["exception from model call"] --> pre["recover_before_classification: unicode, image size, transport credential repair"]
    pre -->|recovered| retry["continue: retry same request"]
    pre --> sd{"interpreter shutting down?"}
    sd -->|yes| abandon["return failed result"]
    sd --> cls["classify_api_error"]
    cls --> hook["api request error hook"]
    hook --> post["recover_after_classification: credential refresh, pool rotation, format repairs"]
    post -->|recovered| retry
    post --> cnt["retry_count += 1"]
    cnt --> intr{"interrupt requested?"}
    intr -->|redirect pending| restart["break: rebuild turn from correction"]
    intr -->|stop| abort["return aborted result"]
    intr --> route["route_classified_error: rate limit, fallback, non-retryable client errors"]
    route -->|handled| verdict["return, break or continue"]
    route --> ov["recover_from_overflow: compress and restart"]
    ov -->|handled| verdict
    ov --> settle["settle_unrecovered_error: backoff and retry, or give up"]
    settle --> verdict
```

Rules worth remembering:

- **Retries.** `agent.api_max_retries` (default 3) attempts per model call. Backoff respects
  `Retry-After` on every retryable error, capped at `RETRY_AFTER_CAP_S = 600` s; otherwise jittered
  backoff (base 2 s, max 60 s), replaced by an adaptive policy for rate limits
  (`compute_error_backoff`). Retry status lines are buffered and replayed only if every retry fails.
- **Every fallback activation leaves the retry loop** with `restart_with_rebuilt_messages` armed, so the
  pre-API preflight re-runs against the fallback's context window (docstring of `handle_api_error`).
- **Overflow is not a failover reason.** Context overflow compresses; it does not switch provider.

## 4.6 Runtime fallback chain

Configured with `fallback_providers` (a list of `{provider, model, base_url?, api_key?}` entries; the
legacy single `fallback_model` dict is still read). The CLI reads it through
`hermes_cli/fallback_config.get_fallback_chain()`, the gateway through
`gateway/run_config_loaders.py::_load_fallback_model()`, cron through
`cron/scheduler.py::_job_fallback_chain()`.

`agent/chat_completion_helpers.py::try_activate_fallback(agent, reason, reset_at)`:

1. may defer the switch when the provider declared a near reset (`fallback.min_switch_reset_seconds`,
   default 0 = off, `agent/fallback_cooldown.py::switch_deferred_by_reset`);
2. arms a rate-limit cooldown for the primary (`_arm_rate_limit_cooldown`) for rate limit and billing
   reasons;
3. walks `agent._fallback_chain` from `agent._fallback_index`, skipping unavailable entries;
4. binds the entry in place (`agent/route_binding.py::bind_route_entry`): client, model, provider,
   base URL and API mode are swapped on the live agent, and the prompt's model identity line is rewritten;
5. buffers a user-visible notice (`Model fallback: X via P unavailable (reason); using Y via Q.`), records
   a metric and resets the stale-stream streak.

Later, `restore_primary_runtime` (`agent/agent_runtime_helpers.py`) can return to the primary after its
cooldown.

```mermaid
sequenceDiagram
    participant L as turn loop
    participant H as handle_api_error
    participant F as try_activate_fallback
    participant B as bind_route_entry
    participant P as primary route
    participant Q as fallback route

    L->>P: model call
    P-->>L: 429 or 5xx after retries
    L->>H: classified error (should_fallback)
    H->>F: try_activate_fallback(reason, reset_at)
    F->>F: arm primary cooldown
    F->>B: next chain entry
    B-->>F: client and model swapped in place
    F-->>H: True
    H-->>L: break with restart_with_rebuilt_messages
    L->>L: preflight against fallback context window
    L->>Q: same turn, rebuilt request
    Q-->>L: response
```

### Who does not get the global chain

- A **pinned cron job** (own `provider`, `model` or `base_url`) gets no global chain
  (`_job_fallback_chain`).
- **Subagents** inherit the parent's runtime; pinned delegation children use
  `scoped_fallback_chain()` (see [chapter 6](06-subagents-and-delegation.md)).
- **Auxiliary tasks** use their own chains under `auxiliary.<task>` in `config.yaml`
  (`auxiliary.compression.fallback_chain` for example).

### Routed failover compaction (fork)

`agent/routed_failover.py`: a router drops combo targets whose context window is too small for a request
before dispatching. If a large-window primary target fails for a transient reason, the smaller fallbacks
were never tried and no overflow error is raised. With `compression.failover_context_length` set to the
fallback window, the loop compacts once to that window and retries so the router accepts the fallbacks
again. Unset (the default), nothing changes.

## 4.7 Credential pools

`agent/credential_pool.py` holds several keys for one provider. On rate limits and auth errors the loop can
rotate to another key of the same provider before falling back to another provider
(`should_rotate_credential`; `agent._auth_pool_refresh_counts` caps same-entry refreshes per turn). Cron
passes the pool only when it has credentials (`load_pool(provider)`, see
`website/docs/developer-guide/cron-internals.md` "Provider Recovery").

## 4.8 Auto-recovery after exhaustion

When retries **and** the fallback chain are spent on a transient outage, the bounded ladder in
`agent/turn_recovery_autorecover.py` waits and retries:

- eligible only for overloaded, server error and timeout classes, and only before any answer text reached
  the user;
- `agent.auto_recovery_cycles` (default 5, `0` disables), waits jittered with base 15 s and cap 60 s;
  a provider `Retry-After` overrides the wait up to a bound;
- an interrupt cancels the wait; a steer correction breaks out.

## 4.9 Auxiliary model calls

Side tasks (compression summaries, vision, title generation, session search summaries, curator, background
review) resolve through `agent/auxiliary_client.py::_resolve_auto_route`. Each task can pin its own
`provider`, `model`, `base_url` and `reasoning_effort` under `auxiliary:` in `config.yaml`. With provider
`main` it uses the same runtime as the chat. Every physical attempt emits `pre_auxiliary_call` and
`post_auxiliary_call` observer hooks (`agent/auxiliary_hooks.py`); the main-loop `pre_api_request` and
`post_api_request` hooks do not fire for auxiliary calls.
