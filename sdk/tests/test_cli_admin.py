"""``nyq admin …`` — every verb is one call to ``/api/firm/*`` (hermetic MockTransport)."""
from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest

from nyquist import cli
from nyquist.cli_admin import ADMIN_COMMANDS

_NO_CONFIG = Path("/nonexistent/nyquist/config.json")
_ENV = {"NYQUIST_API_KEY": "nyquist_k", "NYQUIST_BASE_URL": "https://api.test"}


def _run(argv, handler, env=None, stdin: str | None = None, monkeypatch=None):
    out, err = io.StringIO(), io.StringIO()
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = cli.main(argv, transport=httpx.MockTransport(handler), env=_ENV if env is None else env,
                    stdout=out, stderr=err, config_path=_NO_CONFIG)
    return code, out.getvalue(), err.getvalue()


def _echo(seen: dict, payload=None, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        seen["key"] = request.headers.get("x-api-key")
        seen["body"] = json.loads(request.content) if request.content else None
        return httpx.Response(status, json=payload if payload is not None else {})

    return handler


_USER = {"id": 7, "username": "ann", "email": "ann@fund.example", "role": "member",
         "status": "active", "second_factor": {"totp": True, "passkeys": 1}}


def test_users_list_prints_a_table_and_sends_the_key():
    seen: dict = {}
    code, out, _ = _run(["admin", "users", "list"], _echo(seen, [_USER]))
    assert code == 0
    assert (seen["method"], seen["path"], seen["key"]) == ("GET", "/api/firm/users", "nyquist_k")
    assert "ann@fund.example" in out and "totp=yes passkeys=1" in out
    assert out.splitlines()[0].startswith("ID")


def test_json_flag_prints_the_raw_response_for_scripts():
    code, out, _ = _run(["admin", "users", "list", "--json"], _echo({}, [_USER]))
    assert code == 0 and json.loads(out) == [_USER]


def test_invite_posts_email_and_role_and_prints_a_code_that_was_not_mailed():
    seen: dict = {}
    reply = {**_USER, "status": "invited", "delivery": "not_configured",
             "invite_code": "ABCD1234EFGH5678"}
    code, out, err = _run(
        ["admin", "users", "invite", "x@fund.example", "--role", "firm_admin"], _echo(seen, reply))
    assert code == 0
    assert seen["body"] == {"email": "x@fund.example", "role": "firm_admin"}
    assert "ABCD1234EFGH5678" in err and "ABCD1234EFGH5678" not in out.replace("invite_code", "")


@pytest.mark.parametrize("verb,path,body", [
    ("disable", "/api/firm/users/7/disable", None),
    ("enable", "/api/firm/users/7/enable", None),
])
def test_disable_and_enable_hit_the_user_path(verb, path, body):
    seen: dict = {}
    code, _, _ = _run(["admin", "users", verb, "7"], _echo(seen, _USER))
    assert code == 0 and (seen["method"], seen["path"], seen["body"]) == ("POST", path, body)


def test_role_sends_the_role():
    seen: dict = {}
    _run(["admin", "users", "role", "7", "firm_admin"], _echo(seen, _USER))
    assert seen["path"] == "/api/firm/users/7/role" and seen["body"] == {"role": "firm_admin"}


def test_grant_and_revoke_carry_the_resource():
    seen: dict = {}
    _run(["admin", "grants", "grant", "--user-id", "7", "--resource-id", "p-1",
          "--role", "approver"], _echo(seen, {"resource_kind": "portfolio"}))
    assert seen["path"] == "/api/firm/grants"
    assert seen["body"] == {"subject": "7", "resource": {"kind": "portfolio", "id": "p-1"},
                            "role": "approver"}
    code, _, err = _run(["admin", "grants", "revoke", "--user-id", "7", "--resource-id", "p-1"],
                        _echo(seen, {"revoked": 0}))
    assert seen["path"] == "/api/firm/grants/revoke" and "role" not in seen["body"]
    assert code == 0 and "nothing to revoke" in err


def test_workspaces_publish_to_the_firm_or_a_team_and_list_them():
    seen: dict = {}
    row = {"workspace_id": "w-1", "name": "Rates desk", "revision": 3, "audience": "firm",
           "team_id": None, "team_name": None, "published_by": 1,
           "published_at": "2026-12-02T09:00:00Z"}
    code, out, _ = _run(["admin", "workspaces", "publish", "w-1"], _echo(seen, row))
    assert code == 0 and seen["method"] == "POST" and seen["path"] == "/api/firm/workspaces/publish"
    assert seen["body"] == {"workspace_id": "w-1", "audience": "firm"}
    assert "Rates desk" in out

    _run(["admin", "workspaces", "publish", "w-1", "--team-id", "t-9"],
         _echo(seen, {**row, "audience": "team"}))
    assert seen["body"] == {"workspace_id": "w-1", "audience": "team", "team_id": "t-9"}

    code, out, _ = _run(["admin", "workspaces", "list"], _echo(seen, [row]))
    assert seen["method"] == "GET" and seen["path"] == "/api/firm/workspaces"
    assert "w-1" in out and "firm" in out


def test_workspaces_unpublish_says_when_there_was_nothing_to_withdraw():
    seen: dict = {}
    code, _, err = _run(["admin", "workspaces", "unpublish", "w-1", "--team-id", "t-9"],
                        _echo(seen, {"removed": 0}))
    assert seen["path"] == "/api/firm/workspaces/unpublish"
    assert seen["body"] == {"workspace_id": "w-1", "audience": "team", "team_id": "t-9"}
    assert code == 0 and "nothing to withdraw" in err


def test_policy_set_sends_only_what_was_asked_and_refuses_an_empty_call():
    seen: dict = {}
    code, _, _ = _run(
        ["admin", "policy", "set", "--require-2fa", "on", "--session-max-minutes", "480",
         "--login-methods", "sso,passkey"], _echo(seen, {"require_2fa": True}))
    assert code == 0 and seen["method"] == "PUT"
    assert seen["body"] == {"require_2fa": True, "session_max_minutes": 480,
                            "login_methods": ["sso", "passkey"]}
    code, _, err = _run(["admin", "policy", "set"], _echo({}, {}))
    assert code == 2 and "nothing to set" in err


def test_policy_set_switches_signed_only_distribution_on_and_off():
    seen: dict = {}
    _run(["admin", "policy", "set", "--distribute-signed-only", "on"],
         _echo(seen, {"distribute_signed_only": True}))
    assert seen["body"] == {"distribute_signed_only": True}
    _run(["admin", "policy", "set", "--distribute-signed-only", "off"],
         _echo(seen, {"distribute_signed_only": False}))
    assert seen["body"] == {"distribute_signed_only": False}
    for cli_flag, field in (("--bi-office-blocked", "bi_office_blocked"), ("--cards-links-only",
        "cards_links_only"),
                            ("--watermark-required", "watermark_required")):
        _run(["admin", "policy", "set", cli_flag, "on"], _echo(seen, {field: True}))
        assert seen["body"] == {field: True}
        _run(["admin", "policy", "set", cli_flag, "off"], _echo(seen, {field: False}))
        assert seen["body"] == {field: False}
    _run(["admin", "policy", "set", "--brief-retention-months", "24"],
         _echo(seen, {"brief_retention_months": 24}))
    assert seen["body"] == {"brief_retention_months": 24}
    _run(["admin", "policy", "set", "--brief-retention-forever"],
         _echo(seen, {"brief_retention_months": None}))
    assert seen["body"] == {"brief_retention_forever": True}


def test_audit_list_passes_filters():
    seen: dict = {}
    _run(["admin", "audit", "list", "--since", "2026-11-01T00:00:00Z", "--user", "7",
          "--action", "user.invite"], _echo(seen, []))
    assert seen["path"] == "/api/firm/audit"
    assert seen["params"] == {"since": "2026-11-01T00:00:00Z", "user": "7", "action": "user.invite",
                              "limit": "200"}


def test_audit_export_streams_csv_to_stdout_or_a_file(tmp_path):
    csv_text = "at,actor\n2026-11-06,1\n"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/firm/audit/export"
        assert request.url.params["format"] == "csv"
        return httpx.Response(200, text=csv_text, headers={"content-type": "text/csv"})

    code, out, _ = _run(["admin", "audit", "export", "--format", "csv"], handler)
    assert code == 0 and out == csv_text
    target = tmp_path / "audit.csv"
    code, out, err = _run(["admin", "audit", "export", "--out", str(target)], handler)
    assert code == 0 and out == "" and target.read_text() == csv_text and "wrote 2 line(s)" in err


def test_sso_set_reads_the_secret_from_stdin_not_argv(monkeypatch):
    seen: dict = {}
    code, out, err = _run(
        ["admin", "sso", "set", "oidc", "--enable", "--jit", "--domains", "fund.example",
         "--set", "issuer=https://idp.example", "--set", "client_id=abc", "--client-secret-stdin"],
        _echo(seen, {"id": "c1", "protocol": "oidc", "has_client_secret": True}),
        stdin="s3cret-value\n", monkeypatch=monkeypatch)
    assert code == 0
    assert seen["path"] == "/api/firm/sso/oidc"
    assert seen["body"]["client_secret"] == "s3cret-value"
    assert seen["body"]["config"] == {"issuer": "https://idp.example", "client_id": "abc"}
    assert seen["body"]["email_domains"] == ["fund.example"] and seen["body"]["jit_enabled"] is True
    assert "s3cret-value" not in out + err


def test_sso_set_refuses_both_secret_sources_and_an_empty_secret(monkeypatch):
    code, _, err = _run(
        ["admin", "sso", "set", "oidc", "--client-secret-stdin", "--client-secret-env", "X"],
        _echo({}), stdin="v\n", monkeypatch=monkeypatch)
    assert code == 2 and "not both" in err
    code, _, err = _run(["admin", "sso", "set", "oidc", "--client-secret-stdin"], _echo({}),
                        stdin="\n", monkeypatch=monkeypatch)
    assert code == 2 and "empty" in err


def test_sso_set_saml_reads_the_certificate_file(tmp_path):
    pem = tmp_path / "idp.pem"
    pem.write_text("-----BEGIN CERTIFICATE-----\nAAA\n-----END CERTIFICATE-----\n")
    seen: dict = {}
    _run(["admin", "sso", "set", "saml", "--set", "sso_url=https://idp.example/sso",
          "--certificate-file", str(pem)], _echo(seen, {}))
    assert seen["body"]["config"]["idp_certificate_pem"].startswith("-----BEGIN CERTIFICATE-----")


def test_a_refusal_is_exit_one_with_the_servers_reason():
    code, out, err = _run(["admin", "users", "list"],
                          _echo({}, {"detail": "Firm administrator access required"}, status=403))
    assert code == 1 and out == "" and "Firm administrator access required" in err


def test_admin_needs_a_key():
    code, _, err = _run(["admin", "users", "list"], _echo({}), env={})
    assert code == 2 and "no API key" in err


def test_every_declared_command_has_a_parser_and_a_handler(capsys):
    from nyquist.cli_admin import HANDLERS

    assert {c.name for c in ADMIN_COMMANDS} == set(HANDLERS)
    for c in ADMIN_COMMANDS:
        code = cli.main(["admin", c.group, c.verb, "--help"], env=_ENV, config_path=_NO_CONFIG)
        assert code == 0, c.name
        assert f"{c.method} {c.path}" in capsys.readouterr().out


# ── contract and usage (package 116) ─────────────────────────────────────────

_CONTRACT = {
    "contract": {"mode": "contract", "seats": 5, "hubs": ["xva"], "starts_on": None,
                 "ends_on": "2020-01-01", "expired": True},
    "reason": "contract",
    "seats": {"limit": 5, "used": 3, "free": 2, "over_limit": False},
    "hubs": [{"id": "xva", "included": True}, {"id": "suptech", "included": False}],
    "contact": "contact@nyquist.pro",
}


def test_contract_show_prints_seats_term_locked_hubs_and_the_contact():
    seen: dict = {}
    code, out, _ = _run(["admin", "contract", "show"], _echo(seen, _CONTRACT))
    assert code == 0 and (seen["method"], seen["path"]) == ("GET", "/api/firm/contract")
    assert "mode=contract seats=5" in out and "(ended)" in out
    assert "hubs not in the contract: suptech" in out and "contact@nyquist.pro" in out
    assert "LIMIT" in out and "FREE" in out


def test_contract_show_says_plainly_when_no_contract_is_recorded():
    body = {**_CONTRACT, "contract": None, "reason": "no_contract",
            "seats": {"limit": None, "used": 3, "free": None, "over_limit": False}}
    code, out, _ = _run(["admin", "contract", "show"], _echo({}, body))
    assert code == 0 and "no contract is recorded" in out


_USAGE = {
    "days": [{"date": "2026-11-02", "sign_ins": 3, "signed_in_users": 2, "runs": None,
              "exports": 0}],
    "people": [{"user_id": 1, "name": "ann", "sign_ins": 3, "last_sign_in": None, "runs": None,
                "exports": 0}],
    "sources": {"runs": {"status": "unavailable", "truncated": False}},
    "not_counted": [{"metric": "hubs", "reason": "not_recorded"},
                    {"metric": "leaves", "reason": "not_recorded"}],
}


def test_usage_show_passes_the_period_and_names_what_is_unavailable_or_not_counted():
    seen: dict = {}
    argv = ["admin", "usage", "show", "--since", "2026-11-01", "--until", "2026-11-03"]
    code, out, err = _run(argv, _echo(seen, _USAGE))
    assert code == 0 and seen["path"] == "/api/firm/usage"
    assert seen["params"] == {"since": "2026-11-01", "until": "2026-11-03"}
    assert "2026-11-02" in out and "ann" in out
    assert "runs: unavailable" in err and "not counted: hubs, leaves" in err


def test_usage_export_writes_the_csv_for_the_chosen_view(tmp_path):
    csv_text = "user_id,name\n1,ann\n"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/firm/usage/export"
        assert request.url.params["view"] == "people"
        return httpx.Response(200, text=csv_text, headers={"content-type": "text/csv"})

    target = tmp_path / "usage.csv"
    argv = ["admin", "usage", "export", "--view", "people", "--out", str(target)]
    code, out, err = _run(argv, handler)
    assert code == 0 and out == "" and target.read_text() == csv_text
    assert "wrote 2 line(s)" in err


# ── sso domains: proof of ownership by a DNS TXT record ──────────────────────

_DOMAIN = {"domain": "fund.example", "status": "pending", "record_type": "TXT",
           "record_name": "fund.example", "record_value": "nyquist-domain-verification=abc",
           "last_check": None}


def test_domain_add_posts_the_domain_and_tells_what_to_publish():
    seen: dict = {}
    code, out, err = _run(["admin", "sso", "domain-add", "fund.example"], _echo(seen, _DOMAIN))
    assert code == 0
    assert (seen["method"], seen["path"], seen["body"]) == (
        "POST", "/api/firm/sso/domains", {"domain": "fund.example"})
    assert "nyquist-domain-verification=abc" in out
    assert "TXT record at fund.example" in err and "domain-verify fund.example" in err


def test_domains_lists_with_status_and_the_record():
    seen: dict = {}
    code, out, _ = _run(["admin", "sso", "domains"], _echo(seen, [_DOMAIN]))
    assert code == 0 and (seen["method"], seen["path"]) == ("GET", "/api/firm/sso/domains")
    assert "fund.example" in out and "pending" in out


def test_domain_verify_success_is_exit_zero_and_a_refusal_is_exit_one_with_the_reason():
    seen: dict = {}
    code, out, _ = _run(["admin", "sso", "domain-verify", "fund.example"],
                        _echo(seen, {**_DOMAIN, "status": "verified"}))
    assert code == 0 and seen["path"] == "/api/firm/sso/domains/verify" and "verified" in out
    for status, reason in ((409, "No TXT record was found at this domain yet"),
                           (503, "DNS did not answer in time, so the domain was not checked")):
        code, out, err = _run(["admin", "sso", "domain-verify", "fund.example"],
                              _echo({}, {"detail": reason}, status=status))
        assert code == 1 and out == "" and reason in err


def test_domain_remove_posts_the_domain():
    seen: dict = {}
    code, _, _ = _run(["admin", "sso", "domain-remove", "fund.example"],
                      _echo(seen, {"removed": 1}))
    assert code == 0 and seen["path"] == "/api/firm/sso/domains/remove"
    assert seen["body"] == {"domain": "fund.example"}


# ── invitation accept: the one verb with no key ──────────────────────────────

_PUBLIC_ENV = {"NYQUIST_BASE_URL": "https://api.test"}


def test_invitation_accept_sends_no_key_and_reads_code_and_password_from_stdin(monkeypatch):
    seen: dict = {}
    reply = {"username": "new.hire", "status": "active", "message": "ok"}
    code, out, err = _run(
        ["admin", "invitation", "accept", "--username", "new.hire", "--stdin"],
        _echo(seen, reply), env=_PUBLIC_ENV,
        stdin="ABCD1234EFGH5678\nCorrect-Horse-9\n", monkeypatch=monkeypatch)
    assert code == 0, err
    assert (seen["method"], seen["path"]) == ("POST", "/api/auth/invite/accept")
    assert seen["key"] is None, "the person has no account yet: no key header may travel"
    assert seen["body"] == {"code": "ABCD1234EFGH5678", "username": "new.hire",
                            "password": "Correct-Horse-9"}
    assert "new.hire" in out and "Correct-Horse-9" not in out + err


def test_invitation_accept_can_read_from_the_environment(monkeypatch):
    seen: dict = {}
    monkeypatch.setenv("INV_CODE", "ABCD1234EFGH5678")
    monkeypatch.setenv("INV_PW", "Pw-1-secret")
    code, _, _ = _run(
        ["admin", "invitation", "accept", "--username", "ann.k", "--code-env", "INV_CODE",
         "--password-env", "INV_PW"], _echo(seen, {"username": "ann.k", "status": "active"}),
        env=_PUBLIC_ENV)
    assert code == 0 and seen["body"]["code"] == "ABCD1234EFGH5678"
    assert seen["body"]["password"] == "Pw-1-secret"


def test_invitation_accept_refuses_a_missing_secret_and_a_mixed_source(monkeypatch):
    base = ["admin", "invitation", "accept", "--username", "ann.k"]
    code, _, err = _run(base + ["--stdin"], _echo({}), env=_PUBLIC_ENV, stdin="\n",
                        monkeypatch=monkeypatch)
    assert code == 2 and "give the code and the password" in err
    code, _, err = _run(base + ["--stdin", "--code-env", "X"], _echo({}), env=_PUBLIC_ENV,
                        stdin="a\nb\n", monkeypatch=monkeypatch)
    assert code == 2 and "not both" in err


def test_invitation_accept_prints_the_servers_reason_and_exits_one(monkeypatch):
    monkeypatch.setenv("C", "ABCD1234EFGH5678")
    monkeypatch.setenv("P", "x")
    env = _PUBLIC_ENV
    code, _, err = _run(
        ["admin", "invitation", "accept", "--username", "ann.k", "--code-env", "C",
         "--password-env", "P"],
        _echo({}, {"detail": "This invitation is invalid or has expired"}, status=400), env=env)
    assert code == 1 and "invalid or has expired" in err


def test_the_other_admin_verbs_still_need_a_key():
    code, _, err = _run(["admin", "users", "invite", "a@b.example"], _echo({}), env=_PUBLIC_ENV)
    assert code == 2 and "no API key" in err


# ── ai ─────────────────────────────────────────────────────────────────────


def test_ai_policy_set_sends_only_what_was_asked_and_refuses_an_empty_call():
    seen: dict = {}
    code, _, _ = _run(
        ["admin", "ai", "policy-set", "--client-data-to-hosted", "on", "--narratives", "off",
         "--providers", "nvidia, cerebras", "--log-retention-days", "400"],
        _echo(seen, {"enabled": True}),
    )
    assert code == 0 and (seen["method"], seen["path"]) == ("PUT", "/api/firm/ai/policy")
    assert seen["body"] == {
        "client_data_to_hosted": True, "narratives": False,
        "providers": ["nvidia", "cerebras"], "log_retention_days": 400,
    }
    code, _, err = _run(["admin", "ai", "policy-set"], _echo({}, {}))
    assert code == 2 and "nothing to set" in err


def test_ai_policy_set_switches_the_calculation_plan_alone():
    seen: dict = {}
    code, _, _ = _run(["admin", "ai", "policy-set", "--question-plan", "off"], _echo(seen, {}))
    assert code == 0 and seen["body"] == {"question_plan": False}
    code, _, _ = _run(["admin", "ai", "log", "--function", "question_plan"], _echo(seen, []))
    assert code == 0
    assert seen["path"] == "/api/firm/ai/log" and seen["params"]["function"] == "question_plan"


def test_ai_policy_set_can_allow_every_provider_again():
    seen: dict = {}
    _run(["admin", "ai", "policy-set", "--any-provider", "--enabled", "off"], _echo(seen, {}))
    assert seen["body"] == {"enabled": False, "clear_providers": True}


def test_ai_show_cards_and_log_hit_their_endpoints():
    seen: dict = {}
    assert _run(["admin", "ai", "policy-show"], _echo(seen, {"enabled": True}))[0] == 0
    assert (seen["method"], seen["path"]) == ("GET", "/api/firm/ai/policy")
    assert _run(["admin", "ai", "cards"], _echo(seen, []))[0] == 0
    assert seen["path"] == "/api/firm/ai/cards"
    code, out, _ = _run(
        ["admin", "ai", "log", "--function", "assistant", "--event", "denied", "--limit", "5"],
        _echo(seen, [{"at": "2026-11-07T10:00:00Z", "event": "denied", "function": "assistant",
                      "outcome": "denied", "reason": "ai_disabled"}]),
    )
    assert code == 0 and seen["path"] == "/api/firm/ai/log"
    assert seen["params"] == {"function": "assistant", "event": "denied", "limit": "5"}
    assert "ai_disabled" in out


def test_ai_attention_shows_which_rules_the_firm_calls_noise():
    seen: dict = {}
    report = {
        "days": [], "shown": 5, "explained": 1, "noise": 2, "handled_elsewhere": 1,
        "dismissed_elsewhere": 1,
        "explained_per_shown": 0.2, "noise_per_shown": 0.4,
        "handled_elsewhere_per_shown": 0.2, "dismissed_elsewhere_per_shown": 0.2,
        "by_rule": [
            {"rule": "margin_call", "shown": 2, "explained": 0, "noise": 2, "handled_elsewhere": 0,
             "dismissed_elsewhere": 1, "explained_per_shown": 0.0, "noise_per_shown": 1.0,
             "handled_elsewhere_per_shown": 0.0, "dismissed_elsewhere_per_shown": 0.5},
            {"rule": "watchdog", "shown": 3, "explained": 1, "noise": 0, "handled_elsewhere": 1,
             "dismissed_elsewhere": 0, "explained_per_shown": 0.3333, "noise_per_shown": 0.0,
             "handled_elsewhere_per_shown": 0.3333, "dismissed_elsewhere_per_shown": 0.0},
        ],
        "unattributed": {"shown": 0, "explained": 0, "noise": 0, "handled_elsewhere": 0,
        "dismissed_elsewhere": 0},
    }

    code, out, _ = _run(["admin", "ai", "attention", "--days", "7"], _echo(seen, report))

    assert code == 0 and (seen["method"], seen["path"]) == ("GET", "/api/firm/ai/attention")
    assert seen["params"] == {"days": "7"}
    lines = out.splitlines()
    assert lines[0] == (
        "shown=5 explained=1 noise=2 handled_elsewhere=1 dismissed_elsewhere=1 noise_per_shown=0.4"
    )
    assert lines[1].split() == [
        "RULE", "SHOWN", "EXPLAINED", "NOISE", "HANDLED_ELSEWHERE", "DISMISSED_ELSEWHERE",
        "NOISE_PER_SHOWN",
    ]
    assert lines[2].split() == ["margin_call", "2", "0", "2", "0", "1", "1.0"]
    assert lines[3].split() == ["watchdog", "3", "1", "0", "1", "0", "0.0"]


def test_ai_attention_defaults_to_thirty_days_and_prints_json_for_scripts():
    seen: dict = {}
    report = {"shown": 0, "explained": 0, "noise": 0, "noise_per_shown": None, "by_rule": []}

    code, out, _ = _run(["admin", "ai", "attention", "--json"], _echo(seen, report))

    assert code == 0 and seen["params"] == {"days": "30"}
    assert json.loads(out) == report


def test_ai_attention_without_events_says_none():
    report = {"shown": 0, "explained": 0, "noise": 0, "noise_per_shown": None, "by_rule": []}

    out = _run(["admin", "ai", "attention"], _echo({}, report))[1]

    # A server of the previous version does not send the two outcomes: a dash, not zero.
    assert out.splitlines() == [
        "shown=0 explained=0 noise=0 handled_elsewhere=- dismissed_elsewhere=- noise_per_shown=-",
        "(none)",
    ]


def test_ai_log_export_writes_the_file_the_server_sent(tmp_path):
    target = tmp_path / "ai.csv"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/firm/ai/log/export"
        assert request.url.params["format"] == "csv"
        return httpx.Response(200, text="at,event\n2026-11-07,call\n",
            headers={"content-type": "text/csv"})

    code, _, err = _run(["admin", "ai", "log-export", "--out", str(target)], handler)
    assert code == 0 and target.read_text().startswith("at,event") and "wrote 2 line(s)" in err


# ── comms: the firm's communications record ─────────────────────────────────

_ENTRY = {"seq": 3, "occurred_at": "2026-12-05T09:00:00Z", "channel": "email", "event": "sent",
          "actor": "7", "subject": "Daily risk", "recipients": ["a@fund.example"]}


def test_comms_list_reads_one_day_of_the_record():
    seen: dict = {}
    code, out, _ = _run(["admin", "comms", "list", "--day", "2026-12-05"],
                        _echo(seen, {"manifest": {"day": "2026-12-05"}, "entries": [_ENTRY]}))
    assert code == 0
    assert (seen["method"], seen["path"]) == ("GET", "/api/firm/comms-record")
    assert seen["params"] == {"day": "2026-12-05"}
    assert "Daily risk" in out and out.splitlines()[0].startswith("SEQ")


def test_comms_export_writes_the_eml_zip_as_bytes_to_a_file(tmp_path):
    zipped = b"PK\x03\x04\x00\xff binary"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/firm/comms-record/export"
        assert dict(request.url.params) == {"day": "2026-12-05", "format": "eml"}
        return httpx.Response(200, content=zipped, headers={"content-type": "application/zip"})

    target = tmp_path / "day.zip"
    code, out, err = _run(["admin", "comms", "export", "--day", "2026-12-05", "--format", "eml",
                           "--out", str(target)], handler)
    assert code == 0 and out == "" and target.read_bytes() == zipped and str(target) in err


def test_comms_export_of_a_zip_needs_a_file():
    code, _, err = _run(["admin", "comms", "export", "--format", "eml"], _echo({}))
    assert code == 2 and "--out" in err


@pytest.mark.parametrize("argv,method,path", [
    (["verify"], "GET", "/api/firm/comms-record/verify"),
    (["retention-show"], "GET", "/api/firm/comms-record/retention"),
    (["archive-show"], "GET", "/api/firm/comms-record/archive"),
    (["archive-remove"], "DELETE", "/api/firm/comms-record/archive"),
])
def test_comms_plain_verbs_call_their_endpoint(argv, method, path):
    seen: dict = {}
    code, _, _ = _run(["admin", "comms", *argv, "--json"], _echo(seen, {"ok": True}))
    assert code == 0 and (seen["method"], seen["path"]) == (method, path)


def test_comms_archive_run_sends_the_day():
    seen: dict = {}
    code, _, _ = _run(["admin", "comms", "archive-run", "--day", "2026-12-04", "--json"],
                      _echo(seen, {"status": "delivered"}))
    assert code == 0
    assert (seen["method"], seen["path"], seen["params"]) == (
        "POST", "/api/firm/comms-record/archive/run", {"day": "2026-12-04"})


def test_comms_retention_set_keeps_the_current_legal_hold_when_not_named():
    calls: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"retention_years": 7, "legal_hold": True})

    code, _, _ = _run(
        ["admin", "comms", "retention-set", "--years", "10", "--reason", "regulator", "--json"],
        handler)
    assert code == 0
    assert calls[0][:2] == ("GET", "/api/firm/comms-record/retention")
    assert calls[1] == ("POST", "/api/firm/comms-record/retention",
                        {"retention_years": 10, "legal_hold": True, "reason": "regulator"})


def test_comms_retention_set_lifts_the_hold_only_when_asked():
    seen: dict = {}
    code, _, _ = _run(["admin", "comms", "retention-set", "--years", "7", "--legal-hold", "off",
                       "--reason", "case closed", "--json"], _echo(seen, {"retention_years": 7}))
    assert code == 0 and seen["method"] == "POST"
    assert seen["body"] == {"retention_years": 7, "legal_hold": False, "reason": "case closed"}


def test_comms_archive_set_reads_credentials_from_stdin_not_argv(monkeypatch):
    seen: dict = {}
    code, out, err = _run(
        ["admin", "comms", "archive-set", "sftp", "--set", "host=files.fund.example",
         "--set", "port=2222", "--set", "directory=/comms", "--set", "host_key_sha256=abc",
         "--credentials-stdin"],
        _echo(seen, {"target": {"kind": "sftp", "destination": "sftp://files.fund.example:2222"}}),
        stdin='{"username": "nq", "password": "pa55-secret"}\n', monkeypatch=monkeypatch)
    assert code == 0
    assert (seen["method"], seen["path"]) == ("PUT", "/api/firm/comms-record/archive")
    assert seen["body"] == {
        "kind": "sftp", "enabled": True,
        "config": {"host": "files.fund.example", "port": 2222, "directory": "/comms",
                   "host_key_sha256": "abc"},
        "credentials": {"username": "nq", "password": "pa55-secret"},
    }
    assert "pa55-secret" not in out + err


def test_comms_archive_set_without_credentials_keeps_the_stored_ones():
    seen: dict = {}
    code, _, _ = _run(["admin", "comms", "archive-set", "s3", "--set", "bucket=b",
                       "--set", "endpoint=https://s3.x", "--disable", "--json"],
                      _echo(seen, {"target": {}}))
    assert code == 0
    assert seen["body"] == {"kind": "s3", "enabled": False,
                            "config": {"bucket": "b", "endpoint": "https://s3.x"},
                            "credentials": None}


def test_comms_archive_set_refuses_credentials_that_are_not_a_json_object(monkeypatch):
    code, _, err = _run(
        ["admin", "comms", "archive-set", "s3", "--set", "bucket=b", "--credentials-stdin"],
        _echo({}), stdin="not json\n", monkeypatch=monkeypatch)
    assert code == 2 and "JSON object" in err


# ── branding: firm name and logo on exports ─────────────────────────────────


def test_branding_set_sends_the_name_and_the_logo_file_as_base64(tmp_path):
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01")
    seen: dict = {}
    code, _, _ = _run(
        ["admin", "branding", "set", "--name", "Fund A", "--logo-file", str(logo), "--json"],
        _echo(seen, {"display_name": "Fund A"}))
    assert code == 0
    assert (seen["method"], seen["path"]) == ("PUT", "/api/firm/branding")
    assert seen["body"] == {"display_name": "Fund A", "logo_base64": "iVBORw0KGgoAAQ==",
                            "remove_logo": False}


def test_branding_set_can_drop_the_logo_and_refuses_both():
    seen: dict = {}
    code, _, _ = _run(["admin", "branding", "set", "--name", "Fund A", "--remove-logo", "--json"],
                      _echo(seen, {}))
    assert code == 0 and seen["body"] == {"display_name": "Fund A", "logo_base64": None,
                                          "remove_logo": True}
    code, _, err = _run(
        ["admin", "branding", "set", "--logo-file", "x.png", "--remove-logo"], _echo({}))
    assert code == 2 and "not both" in err


@pytest.mark.parametrize("verb,method", [("show", "GET"), ("remove", "DELETE")])
def test_branding_show_and_remove(verb, method):
    seen: dict = {}
    code, _, _ = _run(["admin", "branding", verb, "--json"], _echo(seen, {}))
    assert code == 0 and (seen["method"], seen["path"]) == (method, "/api/firm/branding")


@pytest.mark.parametrize("flag,on", [([], True), (["--off"], False)])
def test_workspaces_default_marks_or_clears_the_audience_default(flag, on):
    seen: dict = {}
    code, _, _ = _run(
        ["admin", "workspaces", "default", "w1", "--team-id", "t1", *flag, "--json"],
        _echo(seen, {"workspace_id": "w1", "is_default": on}))
    assert code == 0
    assert (seen["method"], seen["path"]) == ("POST", "/api/firm/workspaces/default")
    assert seen["body"] == {"workspace_id": "w1", "audience": "team", "team_id": "t1",
        "default": on}
