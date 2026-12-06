# Nyquist Python SDK and `nyq` CLI

The quantitative financial operating platform, from Python and the
terminal. Multi-asset valuation, factor risk decomposition, and pre-trade decision
support across 42 domains and 54 hubs. The same client reaches reconciled market
data, VaR, the bitemporal ontology of your book, and hundreds of governed tools.

> Nyquist is in closed beta, by invitation. API keys are issued in the portal
> at nyquist.pro/settings/api. Write to contact@nyquist.pro for access.
> Desk output is research, not investment advice.

```bash
pip install nyquist-sdk            # imports as `nyquist`, installs the `nyq` command
pip install 'nyquist-sdk[plot]'    # + matplotlib helpers
pip install 'nyquist-sdk[mcp]'     # + the MCP server for Claude, Cursor and other clients
```

Python 3.11+.

## From the terminal

```bash
nyq login                          # verify a key with the API, save it to ~/.nyquist/config.json (0600)
nyq attest verify checkpoint.json  # check both signatures (Ed25519 + ML-DSA-65) of a saved block offline;
                                   # no key, no network: pip install "nyquist-quant[verify]"
nyq desk NVDA                      # bull vs bear, streamed turn by turn, then the verdict
nyq desk NVDA --rounds 3 --json    # the whole debate as JSON
nyq quote NVDA                     # latest quote, JSON
nyq history NVDA --days 30 > nvda.csv
nyq tools search yield curve       # search the governed tool surface
nyq tools call api.zcyc.get        # run one tool, print its JSON
nyq doctor                         # health · tools · agents, each ok / fail / skipped with a reason
nyq mcp                            # serve the MCP tools over stdio (needs the [mcp] extra)
```

Configuration, first match wins: `--base-url` / `--api-key`, then
`NYQUIST_BASE_URL` / `NYQUIST_API_KEY`, then `~/.nyquist/config.json`.

Data goes to stdout (CSV or JSON, pipeable); commentary and refusals go to
stderr. Exit codes: `0` done · `1` the platform refused or returned nothing ·
`2` usage or configuration error · `3` (`doctor`) some checks skipped, none
failed. An empty answer is reported as empty — `nyq history` on a symbol with
no bars exits `1` instead of printing an empty CSV.

## From Python

```python
from nyquist import Nyquist

nq = Nyquist()                                  # reads NYQUIST_API_KEY

debate = nq.desk.debate("NVDA", rounds=2, on_turn=lambda t: print(t.side, t.text[:80]))
debate.verdict                                  # "" when the judge gave no ruling
debate.complete                                 # False in that case — never filled in

df = nq.marketdata.history("NVDA", days=365)    # date-indexed OHLCV DataFrame
var = nq.risk.symbol_var(["NVDA", "AAPL"], "2025-09-01", "2026-09-01",
                         weights=[0.6, 0.4], method="historical", confidence=0.99)

ans = nq.ontology.ask("Which counterparty carries our largest exposure?")
ans.answer, ans.rows                            # grounded answer + supporting objects

hits = nq.tools.search("zero coupon curve")
curve = nq.tools.execute(hits.results[0]["tool_id"])
```

| Call | Wraps | Returns |
|------|-------|---------|
| `nq.desk.debate(instrument, rounds=2, language="en", on_turn=None)` | `POST /api/agents/committee/bull-bear` (streamed) | `Debate` (`.turns`, `.verdict`, `.complete`) |
| `nq.marketdata.history(ticker, days=365, source=None)` | `GET /api/market-data/history/{ticker}` | date-indexed OHLCV `DataFrame` |
| `nq.marketdata.price(ticker)` | `GET /api/market-data/stock/{ticker}` | `dict` |
| `nq.marketdata.fx(base, quote="USD")` | `GET /api/market-data/currency/{base}/{quote}` | `dict` |
| `nq.risk.var(returns, method=..., ...)` | `POST /api/risk/var` | `dict` |
| `nq.risk.portfolio_var(tickers, weights, returns_data, ...)` | `POST /api/risk/portfolio-var` | `dict` |
| `nq.risk.symbol_var(symbols, start_date, end_date, ...)` | `POST /api/risk/symbol/var` | `dict` |
| `nq.portfolio.list(portfolio_id=None)` | `GET /api/portfolio/plans` | `DataFrame` |
| `nq.portfolio.get(plan_id)` | `GET /api/portfolio/plans/{plan_id}` | `dict` |
| `nq.ontology.ask(query, language="en")` | `POST /api/ontology/query/ask` | `AskResult` (`.answer`, `.rows`) |
| `nq.ontology.search(query, k=10, kind=None)` | `POST /api/ontology/search/semantic` | `DataFrame` (object + `distance`) |
| `nq.tools.search(words, limit=20)` | `GET /api/ontology/tools/search` | `ToolSearch` (iterable, `.enabled`) |
| `nq.tools.get(tool_id)` | `GET /api/ontology/tools/{tool_id}` | `dict` (path, method, schema, `requires`) |
| `nq.tools.execute(tool_id, params)` | `POST /api/ontology/tools/{tool_id}/execute` | the tool's result |
| `nq.tools.governance()` | `GET /api/ontology/tools/governance` | `dict` (`enabled`, counts) |
| `nq.webhooks.create(url, events, description=None)` | `POST /api/webhooks/subscriptions` (firm administrator) | `dict` (the signing `secret`, shown once) |
| `nq.webhooks.list()` / `.events()` | `GET /api/webhooks/subscriptions`, `GET /api/webhooks/events` | `list[dict]` |
| `nq.webhooks.update(id, ...)` / `.delete(id)` / `.rotate_secret(id)` / `.ping(id)` | `PATCH`, `DELETE`, `POST …/rotate-secret`, `POST …/ping` on `/api/webhooks/subscriptions/{id}` | `dict` |
| `nq.webhooks.attempts(id, limit=100)` | `GET /api/webhooks/subscriptions/{id}/attempts` | `list[dict]` (status code and outcome of every try) |
| `nq.stream.alerts(after=None)` | `GET /api/alerts/stream` (SSE) | iterator of `StreamEvent`, reconnecting; a drop is a `disconnected` event |
| `nq.stream.prices(symbols)` | `GET /api/v1/stream/sse?topics=market:…` (SSE) | iterator of `StreamEvent` |
| `nq.get(path, **params)` / `nq.post(path, json=...)` | any endpoint your key reaches | parsed JSON |
| `nq.request(method, path, params=..., json=...)` | any verb, any endpoint your key reaches (the portal's «Copy as SDK code» snippet uses it) | parsed JSON |
| `nq.handoffs.get(id)` | `GET /api/studio/sdk/handoffs/{id}` (yours alone) | `dict` (the leaf's calls and the `notebook`) |
| `nq.handoffs.use(id)` / `.pull(id, dir)` / `.run_url(run_id)` | tags later requests with the handoff / writes the notebook / links a run in My Runs | id / `Path` / URL |
| `nq.last_run_id` | the `X-Nyquist-Run-Id` of the latest answer | `str \| None` |
| `nq.runs.get(run_id=None)` | `GET /api/ontology/runs/{run_id}` (your own runs, your firm only; no id = the latest call) | `dict` (the run card) |
| `nq.runs.list(status=, label=, since=, until=, limit=, offset=)` | `GET /api/ontology/runs` | `dict` (`results`, `total` of the page) |
| `nq.runs.lineage(run_id=None, depth=, kind=)` / `.compare(a, b)` | `GET /api/ontology/runs/{run_id}/lineage`, `GET /api/ontology/runs/diff` | `dict` |

### From a leaf to a notebook and back

The portal's **Open in Studio** hands a leaf's view and its calculation request to Studio.
In a Studio terminal run `nyq handoff pull <id>`; the notebook repeats the leaf's request with
`nq.request(...)`, so the calculation runs on the server exactly as on the leaf. Each run leaves
a card in **My Runs** (ANL-28). A run whose inputs equal the leaf's own opens back on that leaf
(**Open on its page**); edit the inputs in the notebook and the card keeps its origin but says
the inputs changed, instead of putting your numbers into the wrong field.

Every failure raises `NyquistError` with `.status_code` and the server's
`.detail`. The SDK never fabricates data: no data comes back as an empty
frame, a refusal as an exception.

## Authentication

Requests carry your API key in the `X-API-Key` header. Keys look like
`nyquist_<random>` and are minted in the portal at **nyquist.pro/settings/api**.

## Governed tools — bring your own model

`nq.tools`, `nyq tools` and the MCP server's search/describe/call tools all
reach one surface: every read-or-compute endpoint a deny-first policy admits
(no writes, no admin, no streams), discovered by search and executed **as
you** — your key is forwarded, so a tool reads exactly what you can read.

When a deployment has the surface switched off, `search` returns an empty
`ToolSearch` with `enabled=False`, `nyq tools search` says so and exits `1`,
and `nyq doctor` reports `fail tools`. That is a statement about the
deployment, not "no such tool".

Typed shapes of every ontology object kind ship as `nyquist.ontology_types`
(`ObjectKind`, `LinkKind`, one `TypedDict` per kind). The module is generated
from the platform's metadata layer — do not edit it by hand.

## Changes

### 0.6.0 — breaking

- **Removed `nq.stress.submit`, `nq.stress.job` and `nq.stress.run`.** They
  queued a job on `POST /api/stress/submit`, which never had a computation
  behind it: the job ended as `completed` with an acknowledgement and no result.
  The endpoint now answers `400` and names the working one, so the methods are
  gone instead of pointing at a refusal.
- **Added `nq.stress.test(payload)`** for `POST /api/stress/test` (returns and
  covariance supplied by you) and **`nq.stress.symbol_test(payload)`** for
  `POST /api/stress/symbol/test` (tickers; returns and covariance come from the
  Golden Record). Pass `weights` for the held book. `nq.stress.scenarios()` is
  unchanged.
- `nyquist-mcp` moves with the SDK to 0.6.0 (the release tag, both packages and
  `server.json` carry one version); the `mcp` extra now pins
  `nyquist-mcp>=0.6,<0.7`.
- Migration: replace `nq.stress.run(...)` by `nq.stress.test(...)` or
  `nq.stress.symbol_test(...)`. `nq.backtest` is unchanged.

## Working from the source repository

The repository copy also carries a VS Code dev container and example
notebooks (`notebooks/`: quickstart, yield curve, portfolio VaR, asking the
ontology, research loop). They ship with empty outputs and run live against
the API.

```bash
pip install -e '.[plot,dev]'
ruff check nyquist/
python -m pytest tests/ -q       # hermetic — httpx MockTransport, no network
```

## License

Apache-2.0 — see `LICENSE` and `NOTICE`.
