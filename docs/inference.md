# Inference for the quarantined classifier

The quarantined classifier (ADR 0002) asks a model for several things about one item: topic, reply-needed, action-requested, deadline, item kind, urgency and, by kind, an invoice's amount and currency or an appointment request's proposed times. The gate does it with one chat completion on an OpenAI-compatible server. By default that server is a local runtime on the gateway host. The operator can name accounts whose items go to an external provider instead. Nothing else ever sends an item's text off the host. Alternatively, or together with it, a local decision model decides every item and the chat model is asked only for values (the hybrid, below). Ticket 12 and GLB-1.46; code in `src/glovebox/inference.py`, `src/glovebox/decision.py`, `src/glovebox/hybrid.py` and `src/glovebox/classifier_config.py`.

**Not yet run on the real model.** The tests use the canned inference stand-ins, which answer the same completion every time and say nothing about classification quality or resource use. The operator's acceptance run is below, and until it passes the classifier's fields are not to be relied on. How well the fields are filled is measured by a separate, repeatable evaluation (`docs/classification-quality.md`, ticket 21), whose results and observed resource use are recorded there; a wrong-but-valid classification stays possible and a semantic field never authorizes an action (ADR 0001, non-claim a).

## The local runtime, and why

The gate speaks `POST /v1/chat/completions` and nothing runtime-specific, so any maintained server with that endpoint works, and the choice is the operator's. Documented default: **Ollama**.

| Option | Verdict |
|---|---|
| **Ollama** (default) | Maintained: stable v0.40.17 (10 Nov 2026), v0.40.16 (9 Nov) and v0.40.15 (3 Nov) in the [release feed](https://github.com/ollama/ollama/releases), checked 23 Nov 2026. The native macOS build supports Apple M-series CPU and GPU on macOS Sonoma 14 or later, with Metal acceleration ([macOS](https://docs.ollama.com/macos), [GPU](https://docs.ollama.com/gpu)). It pulls and stores models itself and binds `127.0.0.1:11434` by default. It documents the OpenAI-compatible `POST /v1/chat/completions` (including `response_format`, `temperature` and `max_tokens`) and `GET /v1/models` ([compatibility](https://docs.ollama.com/api/openai-compatibility)). `llama3.1:8b` is a downloadable local model, a Q4_K_M artifact of 4.9 GB ([library](https://ollama.com/library/llama3.1:8b)). |
| `llama-server` from llama.cpp | The engine under several runtimes; the same endpoint. More to configure by hand (model files, flags) for the same result. A fine choice if the operator wants it: set `inference.local.url` and `model`. |
| **oMLX** (the operator's runtime on the Mac mini) | An MLX-based server for Apple Silicon ([repository](https://github.com/jundot/omlx), linked from [omlx.ai](https://omlx.ai/)). Maintained: latest stable v0.8.4 (26 Nov 2026), after v0.8.3 (22 Nov) and v0.8.2 (21 Nov) in the [release feed](https://github.com/jundot/omlx/releases); upstream merged fixes on 30 Nov 2026 ([#5232](https://github.com/jundot/omlx/pull/5232), [#5748](https://github.com/jundot/omlx/pull/5748)). Checked 30 Nov 2026; v0.8.5.dev1 (28 Nov) calls itself a development release and is not the stable one. On the Mac mini it serves the OpenAI-compatible `POST /v1/chat/completions` and `GET /v1/models` on `127.0.0.1:8000`, keeps its models in a directory of the operator's choice (`/Volumes/NVME.M2/omlx` on the Mac mini), and **requires an API key** for inference (`auth.allow_unauthenticated_inference: false`). Set `inference.local.api_key_file` (below); do not turn its authentication off, which would open the models to every user on the host, agent users included. |
| LM Studio, other MLX-based servers | Also speak the endpoint on macOS. GUI-first or younger as services; not documented further here. |
| vLLM and similar | Built for GPU servers; no fit for the Mac mini. |

Ollama's maintenance state and platform support were checked on 23 Nov 2026 and oMLX's release activity on 30 Nov 2026, from the sources linked above; the other rows are not re-checked. The oMLX endpoint, port, key requirement and model directory in its row are the operator's setup on the Mac mini, not something checked against upstream's documentation. That is documented support, not an acceptance run on the gateway: API support establishes nothing about the quality of the fields, JSON validity, usable context, memory or latency, which the operator measures below before production uses the classifier. Re-check the releases when upgrading.

## Configuration

`GLOVEBOX_CLASSIFIER_CONFIG` names a JSON file (see `AGENTS.md`). Its `inference` section, all of it optional:

```json
{
  "topics": [{"id": "billing", "name": "Invoices", "description": "Money owed or paid."}],
  "inference": {
    "profile": "2026-11",
    "local": {
      "url": "http://127.0.0.1:8000",
      "model": "a-model-oMLX-serves",
      "api_key_file": "/Users/frogger/.config/glovebox/omlx.key"
    },
    "external": {
      "url": "https://inference.example.test",
      "model": "provider-model",
      "api_key_file": "/Users/frogger/.config/glovebox/provider.key",
      "accounts": ["work"]
    }
  }
}
```

- **No `inference` section: local inference** at the defaults above (`DEFAULT_LOCAL_URL`, `DEFAULT_LOCAL_MODEL`). Without a configuration file at all it is the same, with an empty topic list: the gate asks the runtime at `DEFAULT_LOCAL_URL`, and where none is listening every classification is `unavailable` and the log has one `local inference failed` line per item tried. Nothing leaves the host either way. To switch the classifier off, write the file with `"inference": {"backend": null}`.
- `local.url` must be on this host (`localhost` or a loopback address). The gate refuses anything else, so "local" cannot quietly mean another machine. The URL is the server's base: the gate adds `/v1/chat/completions` after any path prefix.
- `local.api_key_file` is optional, for a runtime that wants a key (oMLX): the same rules as `external.api_key_file`, a file only the gateway's user may read (mode `0600`, ADR 0004; the service refuses to start on a file open to group or others), whose contents are sent as `Authorization: Bearer` to the local URL and nowhere else, and never logged. With no `api_key_file` no `Authorization` header is sent. The key file is not part of what makes stored classifications stale: they depend on the backend's identity, its address and model, and a new key changes neither. The loopback rule for `local.url` is unchanged.
- **oMLX can serve cloud-backed models too**, so the loopback address and the key prove nothing about where a model runs (the point on Ollama's cloud models below applies as well). Confirm local execution before relying on the classifier: the model must be in oMLX's model list (`printf 'Authorization: Bearer %s\n' "$(cat KEYFILE)" | curl -s -H @- http://127.0.0.1:8000/v1/models`; `printf` is a shell builtin and curl reads the header from stdin, so the key never appears in any process's arguments, where every user on the host could read it) and oMLX's settings must show it served from the local model directory (`/Volumes/NVME.M2/omlx` on the Mac mini) and no remote or cloud provider configured for it. The operator reads those settings in oMLX itself; this repository has not checked their names. Then run step 4 of the acceptance below with oMLX's process in place of `ollama ps`. `scripts/classification_eval.py` builds its classifier from `inference.local`, so it sends the key too.
- `external` is used only for the accounts listed in `external.accounts`, by the operator's account name. It needs `model` and a `url` that is `https` (or loopback). `api_key_file` is optional: a file only the gateway's user may read (mode `0600`, as for credentials, ADR 0004), whose contents are sent as the bearer token. It goes to the external provider and nowhere else. A listed account that does not exist does nothing; every unlisted account stays local. There is no MCP tool, token operation or account setting that can change any of this.
- `backend: "stub"` is the deterministic test stand-in for a model; with it, `local` and `external` are refused. `backend: null` (written out) turns the classifier off, as it always has: every classification is `unavailable` and no model is asked. Leaving `backend` out is not the same thing: it means `local`.
- **No fallback in either direction.** An account has exactly one backend. When it is down, slow, answers with an error or with something that is not a chat completion, that item's fields are `unknown` with status `unavailable`, and nothing is sent to the other backend. Unavailable results are not cached, so the item is tried again on the next read.
- **Changing an account's inference settings makes its stored classifications stale**: its route (`local`, `external`), the `profile` label, and the address and model of the backend it uses. Another account's settings are not part of it, so moving `work` to external inference re-classifies `work` only. Use `profile` to force every account to re-classify when something changes that the gate cannot see (a model pulled again under the same name).
- The throwaway and test stacks set `GLOVEBOX_STANDIN_INFERENCE_LOCAL` and `GLOVEBOX_STANDIN_INFERENCE_EXTERNAL` to the stand-ins' addresses; when set, they replace the `url` of `local` and `external`. The local override also drops `local.api_key_file`, so the key never goes to an address other than the one written next to it (the file is still checked at start-up). A real deployment leaves them unset: an address from the environment is not held to the rules of one in the file, so a non-loopback value for the local variable would send text off the host as "local", and an `http` one for the external variable would send its key in clear.
- **A loopback address is not proof of local execution.** Ollama can forward the prompts of a cloud model through its local API, and the computation then happens on Ollama's servers. The gate refuses an `inference.local.model` ending in `cloud` (`name:cloud`, `name-cloud`), but it checks names, not what the runtime does with them. So: use the exact local tag (`llama3.1:8b`), disable the feature in the runtime's own service environment (`OLLAMA_NO_CLOUD=1`, or `disable_ollama_cloud: true` in its server config; both take effect after a restart; see the [cloud](https://docs.ollama.com/cloud) and [FAQ](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features) pages), and in the acceptance run check where the model is loaded (`ollama ps`) and that nothing left the host.

## The decision model (hybrid)

Ollama also serves decision models: `POST /v1/systemone` takes a `state` (the text) and a set of `questions` and answers each with one of the options the caller listed ([Ollama: decision models](https://ollama.com/blog/decision-models)). On the Mac mini the measured model is `tev1:4b`: 0.46 s median for the five questions of an item, against 9 s for a chat model that answers all fields, and it cannot return an invalid reply, only a listed option. It cannot write a value out (amount, currency, deadline, proposed times), so the gate pairs it with the chat model. The measurements are in `docs/classification-quality.md`; ADR 0002 has the guarantee.

- **Setup on the mini**: `ollama pull tev1:4b` (the exact local tag, never a cloud one), `OLLAMA_NO_CLOUD=1` in Ollama's service environment, then a restart; Ollama listens on loopback only (its default). Check `curl -s http://127.0.0.1:11434/v1/models` lists the model and that `ollama ps` shows it loaded on this host.
- **Configuration**: `inference.decision` (`url`, `model`) next to `inference.local`. The defaults are Ollama's address and `tev1:4b`. The address must be on this host and the gate refuses a model name ending in `cloud`; there is no `api_key_file` and no external decision backend. Either section can be left out:

```json
{
  "inference": {
    "decision": {"url": "http://127.0.0.1:11434", "model": "tev1:4b"},
    "local": {"url": "http://127.0.0.1:8000", "model": "a-model-oMLX-serves", "api_key_file": "/Users/frogger/.config/glovebox/omlx.key"}
  }
}
```

  - Both: the hybrid. The decision model decides every item; the chat model is asked only for the values the decision calls for (below).
  - `decision` only (a `decision` section and no `local` one, or `"local": null`): the decision model decides every item and the values only a chat model gives are `unknown` (the deadline always, an invoice's amount and currency, an appointment request's proposed times). That is not a failure: the status is `classified`. First reads are fast, and nothing is extracted.
  - `local` only, or neither (the default): the chat model alone, as before. `"local": null` without a `decision` section is refused.
- **What the chat model is asked**: the deadline when reply-needed or action-requested is `yes`; an invoice's amount and currency; an appointment request's proposed times; and urgency, whose answer replaces the decision model's whenever the chat model runs. The request names only those keys, and a value of more than 256 characters in its reply is dropped (no valid value is that long) so that it cannot cost the decision model's fields. For every other item there is no chat call, and urgency comes from the decision model (a `choice` question; the `score` type is not used).
- **A call that fails**: the decision model down, timing out, or answering with no answers at all makes the item `unavailable` (nothing is asked of the chat model); the chat model down leaves its values `unknown`, the decision model's urgency stands, and the status is `partial`. An answer that is not one of the options the gate listed is refused, the field is `unknown` and the status `partial`; if every answer is refused, nothing was decided, the chat model is not asked and the status is `invalid`. There is no fallback in either direction, and an account routed to `inference.external` is classified by the external model alone.
- **What is stale after a change**: the decision address and model are part of an account's digest, as the chat model's are, so changing either re-classifies. An operator with no `decision` section keeps the digests they had. `inference.profile` forces it as before.
- **What the decision call carries**: the item's text as `state`, and the gate's questions (the field definitions, the topics' names and descriptions, the option lists). No tool, no credential, no other item. Same transport as the chat call: no proxy, no redirect, one 60 second deadline in all. Logs: only `decision inference failed: HTTP 500` or an exception type, never the request or the reply (Ollama's error body, such as `{"error":"the model failed to generate a response"}`, is not read or logged). Its `confidence` is not used.
- **Confidence**: there is no cut-off. Ollama's confidence says how concentrated the answer is, not whether it is right; decide on a threshold only after measuring it on the evaluation set.
- **First read**: with the chat model alone the first read of about 850 items took about 2 hours under the read lock (GLB-1.45); the decision model for every item takes about 7 minutes by the measurement of `docs/classification-quality.md`. Time the first read of a real account on the mini after switching and write it there.

## What the model call carries

One system message (the instructions and the topic list, names and descriptions) and one user message (the item's text, cut at 16,000 characters). No tool definitions, no source credential, no other item. The request asks for a JSON object, temperature 0 and at most 384 reply tokens. It goes with no proxy and follows no redirect, whatever the environment says. The reply text is passed to the validation of `classification.py` exactly as it came, with no repair: prose, a fenced block or extra fields are `invalid` or `unknown`. A call has one deadline of 60 seconds in all, from connecting to the last byte of the reply, and the gate is back by then whatever the server does: one that answers slowly, sends a byte now and then (in a header, a chunk size or the body) or hangs in a connect is cut off, and the item is `unavailable`. A connect or name lookup that is still running when the call gives up ends on its own and is not waited for; if it completes after the call gave up, it sends nothing.

The model sees the item's text, so a model that reads it can be steered by it. That is the guarantee's second line, not its first: only the validated fields leave the gate (ADR 0001, 0002).

**Logs.** The request, the reply and any exception message are never logged, at any level. A failure is logged as the backend (`local` or `external`) and an HTTP status or the exception type, such as `local inference failed: URLError`. The gate uses no HTTP library that logs requests.

## Resource needs

Not prescribed, and not measured here. What to expect: the model's weights are held in memory while the runtime has it loaded (the 4.9 GB of `llama3.1:8b` is the size of the artifact to download, not the memory it needs: the context cache and the runtime come on top), and each item is one prompt of up to roughly 4,000 tokens plus a short reply, so latency is a few seconds per item on Apple Silicon, one after another. A first read of an account with a full 30-day window classifies each item once; after that only new and changed items. These are estimates, not measurements: take real numbers in the acceptance run and note them here, and the observed ones of the quality evaluation in `docs/classification-quality.md` (the evaluation prints the seconds per message; the memory in use is read from `ollama ps`).

The gate classifies while it answers a read, one item at a time. A runtime that hangs makes a read wait up to the deadline per item; a runtime that is simply not running fails at once.

## Operator: acceptance on the gateway host

At merge, on the Mac mini, with fictional messages only:

1. Install the runtime and pull the exact local tag: `ollama pull llama3.1:8b` (or the model chosen in `inference.local.model`; never a cloud tag). Set `OLLAMA_NO_CLOUD=1` in the runtime's service environment and restart it. Check `curl -s http://127.0.0.1:11434/v1/models` lists the model. The runtime must listen on loopback only (its default).
2. Write the production `classifier.json` (the topic list is the operator's call, not this repository's), set `GLOVEBOX_CLASSIFIER_CONFIG` in `~/.config/glovebox/gate.env` and redeploy as in the runbook of `docs/environments.md`.
3. Add a fixture-backed account with a handful of fictional messages (a question, a request with a deadline, an invoice, an announcement) and list its items. The semantic fields must be filled with sensible values and the status `classified`. Measure what the API's support does not establish: whether the fields are right, whether the replies are valid JSON (a share of `invalid` or `partial` items is a finding), whether the runtime's context window holds the instructions, the topic list, the longest item (16,000 characters) and the reply (a context window that is too small silently drops the start of the prompt: check the runtime's setting, for Ollama `OLLAMA_CONTEXT_LENGTH`), the memory in use and the time per item.
4. Confirm where it ran and that no request left the host: `ollama ps` must show the model loaded on this host, and a packet capture or the macOS firewall's connection log for the gate's and the runtime's processes during step 3 must show connections to loopback only.
5. Confirm the outage with **fresh** items: the classifications of step 3 are cached, so a stopped runtime would not show on them. Stop the runtime, then add or receive new fictional messages (or change `inference.profile`, which makes every stored classification stale), list the items, and expect `unavailable` with the gate opening no other connection. Start the runtime again and expect the next read to fill the fields.
6. Write the measurements from step 3 into the resource section above, and enable the classifier for production only if they hold.
