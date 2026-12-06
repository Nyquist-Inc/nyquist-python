"""``nyq admin …`` — the firm console from a terminal, on the same endpoints as the screen.

Every verb is one call to ``/api/firm/*`` with the caller's API key; there is no
second, privileged path. The key must belong to a user whose role is
``firm_admin`` — the gateway decides that from its own records, so a key from an
ordinary member is refused with 403 whatever this client sends. Output is a
plain table for people and ``--json`` (raw response) for scripts.

Parity with the screen is a tested contract: :data:`ADMIN_COMMANDS` is the
single list of ``(verb, HTTP method, path template)``, and the backend guard
``tests/unit/test_firm_admin_parity.py`` fails when a console endpoint has no
verb here, when a verb points at a missing endpoint, or when the portal calls an
endpoint the CLI cannot.

Secrets never travel on argv (shell history, ``ps``): ``sso set`` reads the OIDC
client secret from stdin (``--client-secret-stdin``) or from the environment
variable named by ``--client-secret-env``.

``invitation accept`` is the one verb that needs no key: the person being invited has no
account yet. It calls the public ``POST /api/auth/invite/accept`` without any key header;
the one-time code and the new password come from stdin or the environment, never argv.

Exit codes: 0 done · 1 the platform refused or failed (403, 404, 409, 503 …) ·
2 usage or config error.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from ._cli_table import cell as _cell
from ._cli_table import dump as _dump
from ._cli_table import table as _table
from .client import Nyquist, NyquistError, checked_base_url

if TYPE_CHECKING:
    import httpx

    from .cli import Settings

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


@dataclass(frozen=True)
class AdminCommand:
    """One console action: ``nyq admin <group> <verb>`` ⇄ ``METHOD path``."""

    group: str
    verb: str
    method: str
    path: str  # template: ``{name}`` segments are filled from arguments

    @property
    def name(self) -> str:
        return f"{self.group} {self.verb}"


#: The console, as endpoints. Order is the order of ``nyq admin --help``.
ADMIN_COMMANDS: tuple[AdminCommand, ...] = (
    AdminCommand("users", "list", "GET", "/api/firm/users"),
    AdminCommand("users", "invite", "POST", "/api/firm/users/invite"),
    AdminCommand("users", "disable", "POST", "/api/firm/users/{user_id}/disable"),
    AdminCommand("users", "enable", "POST", "/api/firm/users/{user_id}/enable"),
    AdminCommand("users", "role", "POST", "/api/firm/users/{user_id}/role"),
    AdminCommand("grants", "list", "GET", "/api/firm/grants"),
    AdminCommand("grants", "grant", "POST", "/api/firm/grants"),
    AdminCommand("grants", "revoke", "POST", "/api/firm/grants/revoke"),
    AdminCommand("workspaces", "list", "GET", "/api/firm/workspaces"),
    AdminCommand("workspaces", "publish", "POST", "/api/firm/workspaces/publish"),
    AdminCommand("workspaces", "unpublish", "POST", "/api/firm/workspaces/unpublish"),
    AdminCommand("workspaces", "default", "POST", "/api/firm/workspaces/default"),
    AdminCommand("contract", "show", "GET", "/api/firm/contract"),
    AdminCommand("usage", "show", "GET", "/api/firm/usage"),
    AdminCommand("usage", "export", "GET", "/api/firm/usage/export"),
    AdminCommand("policy", "show", "GET", "/api/firm/policy"),
    AdminCommand("policy", "set", "PUT", "/api/firm/policy"),
    AdminCommand("ai", "policy-show", "GET", "/api/firm/ai/policy"),
    AdminCommand("ai", "policy-set", "PUT", "/api/firm/ai/policy"),
    AdminCommand("ai", "cards", "GET", "/api/firm/ai/cards"),
    AdminCommand("ai", "attention", "GET", "/api/firm/ai/attention"),
    AdminCommand("ai", "log", "GET", "/api/firm/ai/log"),
    AdminCommand("ai", "log-export", "GET", "/api/firm/ai/log/export"),
    AdminCommand("audit", "list", "GET", "/api/firm/audit"),
    AdminCommand("audit", "export", "GET", "/api/firm/audit/export"),
    AdminCommand("sso", "show", "GET", "/api/firm/sso"),
    AdminCommand("sso", "set", "PUT", "/api/firm/sso/{protocol}"),
    AdminCommand("sso", "domains", "GET", "/api/firm/sso/domains"),
    AdminCommand("sso", "domain-add", "POST", "/api/firm/sso/domains"),
    AdminCommand("sso", "domain-verify", "POST", "/api/firm/sso/domains/verify"),
    AdminCommand("sso", "domain-remove", "POST", "/api/firm/sso/domains/remove"),
    AdminCommand("branding", "show", "GET", "/api/firm/branding"),
    AdminCommand("branding", "set", "PUT", "/api/firm/branding"),
    AdminCommand("branding", "remove", "DELETE", "/api/firm/branding"),
    AdminCommand("comms", "list", "GET", "/api/firm/comms-record"),
    AdminCommand("comms", "export", "GET", "/api/firm/comms-record/export"),
    AdminCommand("comms", "verify", "GET", "/api/firm/comms-record/verify"),
    AdminCommand("comms", "retention-show", "GET", "/api/firm/comms-record/retention"),
    AdminCommand("comms", "retention-set", "POST", "/api/firm/comms-record/retention"),
    AdminCommand("comms", "archive-show", "GET", "/api/firm/comms-record/archive"),
    AdminCommand("comms", "archive-set", "PUT", "/api/firm/comms-record/archive"),
    AdminCommand("comms", "archive-remove", "DELETE", "/api/firm/comms-record/archive"),
    AdminCommand("comms", "archive-run", "POST", "/api/firm/comms-record/archive/run"),
    AdminCommand("invitation", "accept", "POST", "/api/auth/invite/accept"),
)

#: Verbs that run without an API key (the caller has no account yet).
KEYLESS_COMMANDS = frozenset({"invitation accept"})

_BY_NAME = {c.name: c for c in ADMIN_COMMANDS}
ROLES = ("member", "firm_admin")
POLICY_PASSKEY = ("off", "passkey_or_totp", "passkey_required")


def _client(settings: Settings, transport: httpx.BaseTransport | None) -> Nyquist:
    return Nyquist(api_key=settings.api_key, base_url=settings.base_url, transport=transport)


def _public_client(settings: Settings, transport: httpx.BaseTransport | None) -> Nyquist:
    """A client with NO key header, for endpoints reached before the caller has an account."""
    import httpx  # noqa: PLC0415 — only this verb builds its own transport

    inner = httpx.Client(
        base_url=checked_base_url(settings.base_url),
        headers={"Accept": "application/json"}, timeout=30.0, transport=transport,
    )
    return Nyquist(api_key="not-used", base_url=settings.base_url, client=inner)


def _fill(command: AdminCommand, **segments: Any) -> str:
    return command.path.format(**{k: str(v) for k, v in segments.items()})


def _result(args, data: Any, out: IO[str], columns: tuple[str, ...] | None = None) -> int:
    if args.json or columns is None:
        _dump(data, out)
    elif isinstance(data, list):
        _table(data, columns, out)
    else:
        _table([data], columns, out)
    return EXIT_OK


_USER_COLUMNS = ("id", "username", "email", "role", "status", "second_factor")
_GRANT_COLUMNS = ("resource_kind", "resource_id", "subject", "role", "granted_by")


# ── users ────────────────────────────────────────────────────────────────────


def _users_list(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["users list"]
    data = nq._request(c.method, c.path, params={"limit": args.limit, "offset": args.offset})
    return _result(args, data, out, _USER_COLUMNS)


def _users_invite(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["users invite"]
    data = nq._request(c.method, c.path, json_body={"email": args.email, "role": args.role})
    code = data.get("invite_code") if isinstance(data, dict) else None
    if code and not args.json:
        print(f"e-mail was not delivered ({data.get('delivery')}); give this one-time code "
              f"to {args.email} yourself: {code}", file=err)
    return _result(args, data, out, _USER_COLUMNS)


def _user_action(name: str):
    def handler(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
        c = _BY_NAME[name]
        body = {"role": args.role} if name == "users role" else None
        data = nq._request(c.method, _fill(c, user_id=args.user_id), json_body=body)
        return _result(args, data, out, _USER_COLUMNS)

    return handler


# ── grants ───────────────────────────────────────────────────────────────────


def _resource(args) -> dict[str, str]:
    return {"kind": args.kind, "id": args.resource_id}


def _grants_list(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["grants list"]
    params = {"kind": args.kind, "resource_id": args.resource_id}
    data = nq._request(c.method, c.path, params=params)
    return _result(args, data, out, _GRANT_COLUMNS)


def _grants_grant(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["grants grant"]
    data = nq._request(c.method, c.path, json_body={
        "subject": str(args.user_id), "resource": _resource(args), "role": args.role})
    return _result(args, data, out, _GRANT_COLUMNS)


def _grants_revoke(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["grants revoke"]
    body: dict[str, Any] = {"subject": str(args.user_id), "resource": _resource(args)}
    if args.role:
        body["role"] = args.role
    data = nq._request(c.method, c.path, json_body=body)
    if not args.json and isinstance(data, dict) and data.get("revoked") == 0:
        print("nothing to revoke: the user held no such role on the resource", file=err)
    return _result(args, data, out, ("revoked",))


# ── workspaces published by the firm ─────────────────────────────────────────

_PUBLICATION_COLUMNS = ("workspace_id", "name", "revision", "audience", "team_name", "published_at")


def _audience(args) -> dict[str, str]:
    """``--team-id`` publishes to that team; without it, to the whole firm."""
    body = {"workspace_id": args.workspace_id, "audience": "team" if args.team_id else "firm"}
    if args.team_id:
        body["team_id"] = args.team_id
    return body


def _workspaces_list(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["workspaces list"]
    return _result(args, nq._request(c.method, c.path), out, _PUBLICATION_COLUMNS)


def _workspaces_publish(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["workspaces publish"]
    data = nq._request(c.method, c.path, json_body=_audience(args))
    return _result(args, data, out, _PUBLICATION_COLUMNS)


def _workspaces_default(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    """The audience's default workspace: opened for people who have no tabs of their own."""
    c = _BY_NAME["workspaces default"]
    data = nq._request(c.method, c.path, json_body={**_audience(args), "default": not args.off})
    return _result(args, data, out, _PUBLICATION_COLUMNS)


def _workspaces_unpublish(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["workspaces unpublish"]
    data = nq._request(c.method, c.path, json_body=_audience(args))
    if not args.json and isinstance(data, dict) and data.get("removed") == 0:
        print("nothing to withdraw: the workspace was not published to that audience", file=err)
    return _result(args, data, out, ("removed",))


# ── policy ───────────────────────────────────────────────────────────────────

_POLICY_COLUMNS = ("require_2fa", "passkey_policy", "session_max_minutes", "login_methods",
                   "alert_channels", "distribute_signed_only", "bi_office_blocked",
                   "cards_links_only",
                   "watermark_required", "brief_retention_months")


#: Firm output policy: the same flags as the Policy screen of the console.
_OUTPUT_FLAGS = ("bi_office_blocked", "cards_links_only", "watermark_required")


def _policy_show(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["policy show"]
    return _result(args, nq._request(c.method, c.path), out, _POLICY_COLUMNS)


def _policy_set(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    body: dict[str, Any] = {}
    if args.require_2fa is not None:
        body["require_2fa"] = args.require_2fa == "on"
    if args.passkey_policy:
        body["passkey_policy"] = args.passkey_policy
    if args.distribute_signed_only is not None:
        body["distribute_signed_only"] = args.distribute_signed_only == "on"
    for flag in _OUTPUT_FLAGS:
        value = getattr(args, flag)
        if value is not None:
            body[flag] = value == "on"
    if args.brief_retention_months is not None:
        body["brief_retention_months"] = args.brief_retention_months
    if args.brief_retention_forever:
        body["brief_retention_forever"] = True
    if args.session_max_minutes is not None:
        body["session_max_minutes"] = args.session_max_minutes
    if args.clear_session_max:
        body["clear_session_max"] = True
    if args.login_methods:
        body["login_methods"] = [m.strip() for m in args.login_methods.split(",") if m.strip()]
    if args.alert_channels is not None:
        body["alert_channels"] = [m.strip() for m in args.alert_channels.split(",") if m.strip()]
    if not body:
        print("nothing to set: pass at least one policy option (see --help)", file=err)
        return EXIT_USAGE
    c = _BY_NAME["policy set"]
    return _result(args, nq._request(c.method, c.path, json_body=body), out, _POLICY_COLUMNS)


# ── contract ─────────────────────────────────────────────────────────────────

_SEAT_COLUMNS = ("limit", "used", "free", "over_limit")


def _contract_show(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    """The firm contract, set by the platform operator: seats, included hubs, term."""
    c = _BY_NAME["contract show"]
    data = nq._request(c.method, c.path)
    if args.json:
        return _result(args, data, out)
    contract = data.get("contract")
    if contract is None:
        print("no contract is recorded for this firm: every hub is open, seats are not limited",
              file=out)
    else:
        print(f"mode={contract['mode']} seats={_cell(contract.get('seats'))} "
              f"from={_cell(contract.get('starts_on'))} until={_cell(contract.get('ends_on'))}"
              f"{' (ended)' if contract.get('expired') else ''}", file=out)
    _table([data["seats"]], _SEAT_COLUMNS, out)
    locked = [h["id"] for h in data["hubs"] if not h["included"]]
    print(f"hubs not in the contract: {', '.join(locked) or '-'}", file=out)
    print(f"contact: {data['contact']}", file=out)
    return EXIT_OK


# ── usage ────────────────────────────────────────────────────────────────────

_USAGE_DAY_COLUMNS = ("date", "sign_ins", "signed_in_users", "runs", "exports")
_USAGE_PEOPLE_COLUMNS = ("name", "sign_ins", "last_sign_in", "runs", "exports")


def _usage_period(args) -> dict[str, Any]:
    return {"since": args.since, "until": args.until}


def _usage_show(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    """Sign-ins, runs and exports per day and per person, from the firm's own records."""
    c = _BY_NAME["usage show"]
    data = nq._request(c.method, c.path, params=_usage_period(args))
    if args.json:
        return _result(args, data, out)
    _table(data["days"], _USAGE_DAY_COLUMNS, out)
    print("", file=out)
    _table(data["people"], _USAGE_PEOPLE_COLUMNS, out)
    if data["sources"]["runs"]["status"] != "ok":
        print("runs: unavailable (the run store did not answer)", file=err)
    not_counted = ", ".join(n["metric"] for n in data["not_counted"])
    print(f"not counted: {not_counted} (the server does not record visits)", file=err)
    return EXIT_OK


def _usage_export(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["usage export"]
    body = nq._request(c.method, c.path, params={**_usage_period(args), "view": args.view})
    text = body if isinstance(body, str) else json.dumps(body)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {len(text.splitlines())} line(s) to {args.out}", file=err)
    else:
        out.write(text if text.endswith("\n") or not text else text + "\n")
    return EXIT_OK


# ── ai ───────────────────────────────────────────────────────────────────────

_AI_POLICY_COLUMNS = ("enabled", "providers", "client_data_to_hosted", "assistant", "nl_query",
                      "question_plan", "narratives", "log_retention_days", "is_default")
_AI_CARD_COLUMNS = ("function", "enabled", "allowed_by_policy", "carries_client_data", "models",
                    "providers", "evaluation")
_AI_ATTENTION_COLUMNS = ("rule", "shown", "explained", "noise", "handled_elsewhere",
    "dismissed_elsewhere",
                         "noise_per_shown")
_AI_LOG_COLUMNS = ("at", "event", "user", "function", "provider", "model_id", "prompt_tokens",
                   "completion_tokens", "outcome", "reason")


def _on_off(value: str | None) -> bool | None:
    return None if value is None else value == "on"


def _ai_policy_show(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["ai policy-show"]
    return _result(args, nq._request(c.method, c.path), out, _AI_POLICY_COLUMNS)


def _ai_policy_set(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    flags = {
        "enabled": args.enabled, "client_data_to_hosted": args.client_data_to_hosted,
        "assistant": args.assistant, "nl_query": args.nl_query,
        "question_plan": args.question_plan, "narratives": args.narratives,
    }
    body: dict[str, Any] = {k: _on_off(v) for k, v in flags.items() if v is not None}
    if args.providers:
        body["providers"] = [p.strip() for p in args.providers.split(",") if p.strip()]
    if args.any_provider:
        body["clear_providers"] = True
    if args.log_retention_days is not None:
        body["log_retention_days"] = args.log_retention_days
    if not body:
        print("nothing to set: pass at least one AI policy option (see --help)", file=err)
        return EXIT_USAGE
    c = _BY_NAME["ai policy-set"]
    return _result(args, nq._request(c.method, c.path, json_body=body), out, _AI_POLICY_COLUMNS)


def _ai_cards(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["ai cards"]
    return _result(args, nq._request(c.method, c.path), out, _AI_CARD_COLUMNS)


def _ai_attention(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    """Alert digest quality of the firm: totals, then one row per rule family, noisiest first.

    ``handled_elsewhere`` and ``dismissed_elsewhere`` count entries the digest showed and the user
    then read, acknowledged, snoozed or dismissed in the notification centre.
    """
    c = _BY_NAME["ai attention"]
    data = nq._request(c.method, c.path, params={"days": args.days})
    if args.json:
        return _result(args, data, out)
    totals = ("shown", "explained", "noise", "handled_elsewhere", "dismissed_elsewhere",
        "noise_per_shown")
    print(" ".join(f"{k}={_cell(data.get(k))}" for k in totals), file=out)
    return _result(args, data.get("by_rule", []), out, _AI_ATTENTION_COLUMNS)


def _ai_log_filters(args) -> dict[str, Any]:
    return {"since": args.since, "until": args.until, "user_id": args.user_id,
            "function": args.function, "event": args.event, "limit": args.limit}


def _ai_log(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["ai log"]
    return _result(args, nq._request(c.method, c.path, params=_ai_log_filters(args)), out,
        _AI_LOG_COLUMNS)


def _ai_log_export(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["ai log-export"]
    body = nq._request(c.method, c.path, params={**_ai_log_filters(args), "format": args.format})
    text = body if isinstance(body, str) else json.dumps(body)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {len(text.splitlines())} line(s) to {args.out}", file=err)
    else:
        out.write(text if text.endswith("\n") or not text else text + "\n")
    return EXIT_OK


# ── audit ────────────────────────────────────────────────────────────────────

_AUDIT_COLUMNS = ("at", "actor_name", "action", "outcome", "method", "object")


def _audit_filters(args) -> dict[str, Any]:
    return {"since": args.since, "until": args.until, "user": args.user,
            "action": args.action, "category": args.category, "limit": args.limit}


def _audit_list(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["audit list"]
    data = nq._request(c.method, c.path, params=_audit_filters(args))
    return _result(args, data, out, _AUDIT_COLUMNS)


def _audit_export(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["audit export"]
    body = nq._request(c.method, c.path, params={**_audit_filters(args), "format": args.format})
    text = body if isinstance(body, str) else json.dumps(body)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {len(text.splitlines())} line(s) to {args.out}", file=err)
    else:
        out.write(text if text.endswith("\n") or not text else text + "\n")
    return EXIT_OK


# ── sso ──────────────────────────────────────────────────────────────────────

_SSO_COLUMNS = ("id", "protocol", "enabled", "display_name", "jit_enabled", "email_domains",
                "has_client_secret")


def _sso_show(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["sso show"]
    return _result(args, nq._request(c.method, c.path), out, _SSO_COLUMNS)


def _read_secret(args, err: IO[str]) -> str | None | bool:
    """The client secret, ``None`` if not given, ``False`` after a refusal."""
    if args.client_secret_stdin and args.client_secret_env:
        print("use either --client-secret-stdin or --client-secret-env, not both", file=err)
        return False
    if args.client_secret_stdin:
        value = sys.stdin.readline().rstrip("\r\n")
    elif args.client_secret_env:
        value = os.environ.get(args.client_secret_env, "")
    else:
        return None
    if not value:
        print("the client secret is empty", file=err)
        return False
    return value


def _kv_config(args, err: IO[str]) -> dict[str, str] | None:
    """Settings from ``--config-file`` (a JSON object), then ``--set key=value``.

    ``None`` after a refusal.
    """
    config: dict[str, str] = {}
    if args.config_file:
        try:
            loaded = json.loads(Path(args.config_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"cannot read {args.config_file}: {exc}", file=err)
            return None
        if not isinstance(loaded, dict):
            print("the config file must be a JSON object", file=err)
            return None
        config = {str(k): str(v) for k, v in loaded.items()}
    for item in args.set or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            print(f"--set expects key=value, got {item!r}", file=err)
            return None
        config[key] = value
    return config


def _sso_config(args, err: IO[str]) -> dict[str, str] | None:
    config = _kv_config(args, err)
    if config is None:
        return None
    if args.certificate_file:
        try:
            config["idp_certificate_pem"] = Path(args.certificate_file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"cannot read {args.certificate_file}: {exc}", file=err)
            return None
    return config


def _sso_set(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    config = _sso_config(args, err)
    secret = _read_secret(args, err)
    if config is None or secret is False:
        return EXIT_USAGE
    body: dict[str, Any] = {
        "enabled": args.enable, "display_name": args.name or "", "jit_enabled": args.jit,
        "email_domains": [d for d in (args.domains or "").split(",") if d.strip()],
        "config": config,
    }
    if secret:
        body["client_secret"] = secret
    c = _BY_NAME["sso set"]
    data = nq._request(c.method, _fill(c, protocol=args.protocol), json_body=body)
    return _result(args, data, out, _SSO_COLUMNS)


# ── sso domains: proof of ownership by a DNS TXT record ──────────────────────

_DOMAIN_COLUMNS = ("domain", "status", "last_check", "record_value")


def _sso_domains(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["sso domains"]
    return _result(args, nq._request(c.method, c.path), out, _DOMAIN_COLUMNS)


def _domain_call(name: str, args, nq: Nyquist) -> Any:
    c = _BY_NAME[name]
    return nq._request(c.method, c.path, json_body={"domain": args.domain})


def _sso_domain_add(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    data = _domain_call("sso domain-add", args, nq)
    if not args.json and isinstance(data, dict) and data.get("status") == "pending":
        print(f"add a {data['record_type']} record at {data['record_name']} with the value "
              f"{data['record_value']}, then run: nyq admin sso domain-verify {data['domain']}",
              file=err)
    return _result(args, data, out, _DOMAIN_COLUMNS)


def _sso_domain_verify(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    # The platform answers 409 (record missing or wrong) and 503 (DNS did not answer) with
    # the reason; both reach the caller as exit code 1 and that reason on stderr.
    return _result(args, _domain_call("sso domain-verify", args, nq), out, _DOMAIN_COLUMNS)


def _sso_domain_remove(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    return _result(args, _domain_call("sso domain-remove", args, nq), out, ("removed",))


# ── invitation ───────────────────────────────────────────────────────────────


def _invitation_secrets(args, err: IO[str]) -> tuple[str, str] | None:
    """The one-time code and the new password, from stdin or named variables only."""
    if args.stdin and (args.code_env or args.password_env):
        print("use either --stdin or --code-env/--password-env, not both", file=err)
        return None
    if args.stdin:
        code = sys.stdin.readline().rstrip("\r\n")
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        code = os.environ.get(args.code_env or "", "")
        password = os.environ.get(args.password_env or "", "")
    if not code or not password:
        print("give the code and the password: --stdin (two lines: code, then password) "
              "or --code-env VAR --password-env VAR", file=err)
        return None
    return code, password


def _invitation_accept(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    given = _invitation_secrets(args, err)
    if given is None:
        return EXIT_USAGE
    code, password = given
    c = _BY_NAME["invitation accept"]
    data = nq._request(
        c.method, c.path, json_body={"code": code, "username": args.username, "password": password}
    )
    return _result(args, data, out, ("username", "status"))


# ── branding: firm name and logo on exported documents (package 84) ──────────


def _branding_set(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    if args.logo_file and args.remove_logo:
        print("use either --logo-file or --remove-logo, not both", file=err)
        return EXIT_USAGE
    logo = None
    if args.logo_file:
        try:
            logo = base64.b64encode(Path(args.logo_file).read_bytes()).decode()
        except OSError as exc:
            print(f"cannot read {args.logo_file}: {exc}", file=err)
            return EXIT_USAGE
    c = _BY_NAME["branding set"]
    body = {"display_name": args.name, "logo_base64": logo, "remove_logo": args.remove_logo}
    return _result(args, nq._request(c.method, c.path, json_body=body), out, None)


# ── comms: the firm's communications record (package 105) ─────────────────────

_COMMS_COLUMNS = ("seq", "occurred_at", "channel", "event", "actor", "subject")
_RUN_COLUMNS = ("day", "status", "reason", "bytes", "destination", "trigger")


def _comms_list(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["comms list"]
    data = nq._request(c.method, c.path, params={"day": args.day})
    if args.json:
        return _result(args, data, out)
    return _result(args, data.get("entries", []), out, _COMMS_COLUMNS)


def _comms_export(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["comms export"]
    if args.format == "eml" and not args.out:
        print("an EML export is a ZIP file: pass --out FILE", file=err)
        return EXIT_USAGE
    # Raw bytes off the httpx client: ``_request`` decodes text and would mangle the ZIP.
    params = {k: v for k, v in (("day", args.day), ("format", args.format)) if v}
    resp = nq._client.request(c.method, c.path, params=params)
    if resp.status_code >= 400:
        raise NyquistError(resp.status_code, resp.text or resp.reason_phrase)
    if args.out:
        Path(args.out).write_bytes(resp.content)
        print(f"wrote {len(resp.content)} byte(s) to {args.out}", file=err)
    else:
        text = resp.text
        out.write(text if text.endswith("\n") or not text else text + "\n")
    return EXIT_OK


def _comms_plain(name: str, columns: tuple[str, ...] | None = None):
    def handler(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
        c = _BY_NAME[name]
        return _result(args, nq._request(c.method, c.path), out, columns)

    return handler


def _comms_retention_set(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    # The server reads a missing ``legal_hold`` as "off": an unflagged extension would lift a hold
    # silently, so the current hold is read and kept unless the caller names it.
    hold = {"on": True, "off": False}.get(args.legal_hold or "")
    if hold is None:
        current = _BY_NAME["comms retention-show"]
        hold = bool(nq._request(current.method, current.path).get("legal_hold"))
    c = _BY_NAME["comms retention-set"]
    body = {"retention_years": args.years, "legal_hold": hold, "reason": args.reason}
    return _result(args, nq._request(c.method, c.path, json_body=body), out, None)


def _comms_credentials(args, err: IO[str]) -> dict[str, Any] | None | bool:
    """Credentials JSON from stdin or a variable (never argv); ``None`` keeps the stored ones."""
    if args.credentials_stdin and args.credentials_env:
        print("use either --credentials-stdin or --credentials-env, not both", file=err)
        return False
    if args.credentials_stdin:
        raw = sys.stdin.readline()
    elif args.credentials_env:
        raw = os.environ.get(args.credentials_env, "")
    else:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, dict) or not value:
        print("the credentials must be a non-empty JSON object", file=err)
        return False
    return value


def _comms_archive_config(args, err: IO[str]) -> dict[str, Any] | None:
    config = _kv_config(args, err)
    if config is None:
        return None
    port = config.get("port")
    return {**config, "port": int(port)} if isinstance(port, str) and port.isdigit() else config


def _comms_archive_set(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    config = _comms_archive_config(args, err)
    credentials = _comms_credentials(args, err)
    if config is None or credentials is False:
        return EXIT_USAGE
    c = _BY_NAME["comms archive-set"]
    body = {"kind": args.kind, "config": config, "credentials": credentials,
            "enabled": not args.disable}
    data = nq._request(c.method, c.path, json_body=body)
    return _result(args, data, out, None)


def _comms_archive_run(args, nq: Nyquist, out: IO[str], err: IO[str]) -> int:
    c = _BY_NAME["comms archive-run"]
    data = nq._request(c.method, c.path, params={"day": args.day})
    if args.json:
        return _result(args, data, out)
    return _result(args, data.get("run") or data, out, _RUN_COLUMNS)


HANDLERS = {
    "users list": _users_list, "users invite": _users_invite,
    "users disable": _user_action("users disable"), "users enable": _user_action("users enable"),
    "users role": _user_action("users role"),
    "grants list": _grants_list, "grants grant": _grants_grant, "grants revoke": _grants_revoke,
    "workspaces list": _workspaces_list, "workspaces publish": _workspaces_publish,
    "workspaces unpublish": _workspaces_unpublish, "workspaces default": _workspaces_default,
    "policy show": _policy_show, "policy set": _policy_set,
    "ai policy-show": _ai_policy_show, "ai policy-set": _ai_policy_set, "ai cards": _ai_cards,
    "ai log": _ai_log, "ai log-export": _ai_log_export, "ai attention": _ai_attention,
    "audit list": _audit_list, "audit export": _audit_export,
    "sso show": _sso_show, "sso set": _sso_set,
    "sso domains": _sso_domains, "sso domain-add": _sso_domain_add,
    "sso domain-verify": _sso_domain_verify, "sso domain-remove": _sso_domain_remove,
    "invitation accept": _invitation_accept,
    "contract show": _contract_show,
    "usage show": _usage_show,
    "usage export": _usage_export,
    "branding show": _comms_plain("branding show"), "branding set": _branding_set,
    "branding remove": _comms_plain("branding remove"),
    "comms list": _comms_list, "comms export": _comms_export,
    "comms verify": _comms_plain("comms verify"),
    "comms retention-show": _comms_plain("comms retention-show"),
    "comms retention-set": _comms_retention_set,
    "comms archive-show": _comms_plain("comms archive-show"),
    "comms archive-set": _comms_archive_set,
    "comms archive-remove": _comms_plain("comms archive-remove"),
    "comms archive-run": _comms_archive_run,
}


def _run(name: str):
    handler = HANDLERS[name]

    def cmd(args, settings: Settings, transport, out: IO[str], err: IO[str]) -> int:
        make = _public_client if name in KEYLESS_COMMANDS else _client
        with make(settings, transport) as nq:
            return handler(args, nq, out, err)

    return cmd


# ── parser ───────────────────────────────────────────────────────────────────


def _json_flag(p) -> None:
    p.add_argument("--json", action="store_true", help="print the raw response (for scripts)")


def _resource_args(p) -> None:
    p.add_argument("--kind", default="portfolio", help="resource kind (default: portfolio)")
    p.add_argument("--resource-id", required=True, help="resource id (portfolio UUID)")


def _add_verbs(sub, group: str, parsers: dict[str, Any]) -> None:
    for command in (c for c in ADMIN_COMMANDS if c.group == group):
        endpoint = f"{command.method} {command.path}"
        parsers[command.name] = sub.add_parser(command.verb, help=endpoint, description=endpoint)
        parsers[command.name].set_defaults(handler=_run(command.name))
        _json_flag(parsers[command.name])


def add_admin_commands(sub) -> None:
    """Register ``nyq admin`` on the top-level subparsers."""
    admin = sub.add_parser(
        "admin",
        help="firm console: users, grants, workspaces, policy, AI, audit, SSO,"
        " communications record (firm_admin)",
    )
    groups = admin.add_subparsers(dest="admin_group", required=True)
    parsers: dict[str, Any] = {}

    users = groups.add_parser("users", help="people in your firm")
    users_sub = users.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(users_sub, "users", parsers)
    parsers["users list"].add_argument("--limit", type=int, default=200)
    parsers["users list"].add_argument("--offset", type=int, default=0)
    parsers["users invite"].add_argument("email")
    parsers["users invite"].add_argument("--role", choices=ROLES, default="member")
    for verb in ("disable", "enable", "role"):
        parsers[f"users {verb}"].add_argument("user_id", type=int)
    parsers["users role"].add_argument("role", choices=ROLES)

    grants = groups.add_parser("grants", help="roles on portfolios and books")
    grants_sub = grants.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(grants_sub, "grants", parsers)
    parsers["grants list"].add_argument("--kind")
    parsers["grants list"].add_argument("--resource-id")
    for verb in ("grant", "revoke"):
        _resource_args(parsers[f"grants {verb}"])
        parsers[f"grants {verb}"].add_argument("--user-id", type=int, required=True)
    parsers["grants grant"].add_argument(
        "--role", required=True, choices=("viewer", "operator", "approver", "owner"))
    parsers["grants revoke"].add_argument("--role", help="omit to remove every role of the user")

    workspaces = groups.add_parser(
        "workspaces", help="your own workspaces published read-only to the firm or a team"
    )
    workspaces_sub = workspaces.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(workspaces_sub, "workspaces", parsers)
    for verb in ("publish", "unpublish", "default"):
        parsers[f"workspaces {verb}"].add_argument("workspace_id", help="id of a workspace you own")
        parsers[f"workspaces {verb}"].add_argument(
            "--team-id", help="a team of your firm; omit for the whole firm"
        )

    parsers["workspaces default"].add_argument(
        "--off", action="store_true", help="clear the default instead of setting it")

    contract = groups.add_parser("contract", help="seats, hubs and term of your firm contract")
    contract_sub = contract.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(contract_sub, "contract", parsers)

    usage = groups.add_parser("usage", help="sign-ins, runs and exports of your firm, by day")
    usage_sub = usage.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(usage_sub, "usage", parsers)
    for name in ("usage show", "usage export"):
        parsers[name].add_argument("--since", help="first day, YYYY-MM-DD (default: 29 days ago)")
        parsers[name].add_argument("--until", help="last day, inclusive (default: today)")
    parsers["usage export"].add_argument("--view", choices=("days", "people"), default="days")
    parsers["usage export"].add_argument("--out", help="write to a file instead of stdout")

    policy = groups.add_parser("policy", help="firm-wide sign-in and session rules")
    policy_sub = policy.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(policy_sub, "policy", parsers)
    ps = parsers["policy set"]
    ps.add_argument("--require-2fa", choices=("on", "off"))
    ps.add_argument("--passkey-policy", choices=POLICY_PASSKEY)
    ps.add_argument("--distribute-signed-only", choices=("on", "off"),
                    help="send scheduled reports only while their current version is signed off")
    ps.add_argument("--bi-office-blocked", dest="bi_office_blocked", choices=("on", "off"),
                    help="switch off the BI feed and Office live links for the whole firm (issued "
                         "keys stay)")
    ps.add_argument("--cards-links-only", dest="cards_links_only", choices=("on", "off"),
                    help="chat cards (Teams, Slack) carry a link only, never figures, for the "
                         "whole firm")
    ps.add_argument("--watermark-required", dest="watermark_required", choices=("on", "off"),
                    help="presentation mode is on for everyone in the firm and cannot be switched "
                         "off")
    ps.add_argument("--brief-retention-months", type=int,
                    help="how long morning book briefs are kept, in months (13 or more; default "
                         "13)")
    ps.add_argument("--brief-retention-forever", action="store_true",
        help="keep morning book briefs indefinitely")
    ps.add_argument("--session-max-minutes", type=int)
    ps.add_argument("--clear-session-max", action="store_true")
    ps.add_argument("--login-methods", help="comma list of password,passkey,sso")
    ps.add_argument("--alert-channels", help="telegram,slack,email (empty = no limit)")

    ai = groups.add_parser("ai", help="AI policy of your firm, model cards, call log")
    ai_sub = ai.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(ai_sub, "ai", parsers)
    aps = parsers["ai policy-set"]
    for flag in ("enabled", "client-data-to-hosted", "assistant", "nl-query", "question-plan",
    "narratives"):
        aps.add_argument(f"--{flag}", dest=flag.replace("-", "_"), choices=("on", "off"))
    aps.add_argument("--providers", help="comma list of nvidia,cerebras,openrouter")
    aps.add_argument("--any-provider", action="store_true", help="allow every provider again")
    aps.add_argument("--log-retention-days", type=int, help="call log retention, at least 183")
    parsers["ai attention"].add_argument(
        "--days", type=int, default=30, help="UTC days, today included (1-90)")
    for name in ("ai log", "ai log-export"):
        p = parsers[name]
        p.add_argument("--since", help="ISO timestamp, inclusive")
        p.add_argument("--until", help="ISO timestamp, exclusive")
        p.add_argument("--user-id", type=int)
        p.add_argument("--function", choices=("assistant", "nl_query", "question_plan",
            "narratives"))
        p.add_argument("--event", choices=("call", "denied", "grounding"))
    parsers["ai log"].add_argument("--limit", type=int, default=200)
    parsers["ai log-export"].add_argument("--limit", type=int, default=5000)
    parsers["ai log-export"].add_argument("--format", choices=("csv", "ndjson"), default="csv")
    parsers["ai log-export"].add_argument("--out", help="write to a file instead of stdout")

    audit = groups.add_parser("audit", help="what your people did")
    audit_sub = audit.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(audit_sub, "audit", parsers)
    for name in ("audit list", "audit export"):
        p = parsers[name]
        p.add_argument("--since", help="ISO timestamp, inclusive")
        p.add_argument("--until", help="ISO timestamp, exclusive")
        p.add_argument("--user", help="actor user id")
        p.add_argument("--action", help="exact action, e.g. user.invite")
        p.add_argument("--category")
    parsers["audit list"].add_argument("--limit", type=int, default=200)
    parsers["audit export"].add_argument("--limit", type=int, default=5000)
    parsers["audit export"].add_argument("--format", choices=("csv", "ndjson"), default="csv")
    parsers["audit export"].add_argument("--out", help="write to a file instead of stdout")

    sso = groups.add_parser("sso", help="single sign-on connections (OIDC, SAML)")
    sso_sub = sso.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(sso_sub, "sso", parsers)
    ss = parsers["sso set"]
    ss.add_argument("protocol", choices=("oidc", "saml"))
    ss.add_argument("--enable", action="store_true", help="switch the connection on")
    ss.add_argument("--name", help="label shown on the sign-in page")
    ss.add_argument("--jit", action="store_true", help="create accounts on first sign-in")
    ss.add_argument("--domains", help="comma list of e-mail domains allowed for new accounts")
    ss.add_argument("--config-file", help="JSON object with the protocol settings")
    ss.add_argument("--set", action="append", metavar="KEY=VALUE", help="one protocol setting")
    ss.add_argument("--certificate-file", help="SAML: IdP signing certificate (PEM)")
    ss.add_argument("--client-secret-stdin", action="store_true",
                    help="OIDC: read the client secret from the first line of stdin")
    ss.add_argument("--client-secret-env", metavar="VAR",
                    help="OIDC: read the client secret from this environment variable")

    for verb in ("domain-add", "domain-verify", "domain-remove"):
        parsers[f"sso {verb}"].add_argument("domain", help="e-mail domain, e.g. fund.example")

    brand = groups.add_parser("branding", help="firm name and logo on exported documents")
    brand_sub = brand.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(brand_sub, "branding", parsers)
    bs = parsers["branding set"]
    bs.add_argument("--name", help="firm name on the document header (omit to clear)")
    bs.add_argument("--logo-file", help="PNG or JPEG, at most 256 KB")
    bs.add_argument("--remove-logo", action="store_true", help="drop the stored logo")

    comms = groups.add_parser(
        "comms",
        help="communications record of your firm: day, export, chain check, retention, archive",
    )
    comms_sub = comms.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(comms_sub, "comms", parsers)
    for name in ("comms list", "comms export"):
        parsers[name].add_argument("--day", help="UTC day, YYYY-MM-DD (default: today)")
    parsers["comms export"].add_argument("--format", choices=("json", "eml"), default="json",
                                         help="json - manifest and entries; eml - ZIP of messages")
    parsers["comms export"].add_argument("--out", help="write to a file (required for eml)")
    rs = parsers["comms retention-set"]
    rs.add_argument("--years", type=int, required=True, help="retention in years; it can only grow")
    rs.add_argument("--legal-hold", choices=("on", "off"), help="omit to keep the current hold")
    rs.add_argument("--reason", required=True, help="why the policy changes (kept in the record)")
    sa = parsers["comms archive-set"]
    sa.add_argument("kind", choices=("sftp", "s3"))
    sa.add_argument("--config-file", help="JSON object: host, port, directory, host_key_sha256 "
                                          "| endpoint, bucket, prefix, region")
    sa.add_argument("--set", action="append", metavar="KEY=VALUE", help="one destination setting")
    sa.add_argument("--credentials-stdin", action="store_true",
                    help="read the credentials JSON object from the first line of stdin")
    sa.add_argument("--credentials-env", metavar="VAR",
                    help="read the credentials JSON from this variable")
    sa.add_argument("--disable", action="store_true",
                    help="keep the destination but stop nightly delivery")
    parsers["comms archive-run"].add_argument(
        "--day", help="UTC day, YYYY-MM-DD (default: yesterday)")

    invitation = groups.add_parser(
        "invitation", help="accept an invitation to a firm (no API key needed)"
    )
    invitation_sub = invitation.add_subparsers(dest="admin_verb", required=True)
    _add_verbs(invitation_sub, "invitation", parsers)
    ia = parsers["invitation accept"]
    ia.add_argument("--username", required=True, help="the username you choose")
    ia.add_argument("--stdin", action="store_true",
                    help="read the code (line 1) and the new password (line 2) from stdin")
    ia.add_argument("--code-env", metavar="VAR", help="read the one-time code from this variable")
    ia.add_argument("--password-env", metavar="VAR",
                    help="read the new password from this variable")


__all__ = ["ADMIN_COMMANDS", "KEYLESS_COMMANDS", "AdminCommand", "add_admin_commands"]
