"""``aigp settings run --artifact <file>`` and the Console route behind it (T10, AppConfig route of 22 Dec 16:30).

Run = assert the account, refuse a digest no approval names, refuse a scope whose audit chain does not verify, store
the artifact as an AppConfig hosted version of the settings profile and StartDeployment of exactly that version, then
wait for COMPLETE (the PRE_START_DEPLOYMENT extension applied and read back every policy) or a failed state. Then one
``settings.run`` audit record, and on success the A1 effective-settings projection and the A2 agent flags (their own
profiles; flags roll out with the gradual strategy whose CloudWatch alarms roll them back). Re-running an artifact is
idempotent (the extension converges); a rollback is a re-run of an earlier approved artifact.

``AIGP_SETTINGS_APPCONFIG`` is one JSON object: ``account``, ``application_id``, ``environment_id``,
``settings_profile_id``, ``settings_strategy_id``, ``effective_profile_id``, ``flags_profile_id``, ``flags_strategy_id``,
``limits_profile_id`` (A3: the request-limits document the size interceptor reads, written whole after the flags).
"""
from __future__ import annotations

import json
import os
import time

from aigp_console_api import audit_chain
from aigp_console_api.contracts import utc_now
from aigp_console_api.native_contracts import (
    SettingsChangeArtifact,
    SettingsOutcome,
    SettingsSaveResult,
)
from aigp_console_api.native_settings import (
    approved,
    artifact_digest,
    effective,
    request_limits_document,
)

DONE, FAILED = "COMPLETE", frozenset({"ROLLED_BACK", "ABORTED", "REVERTED"})
KEYS = ("account", "application_id", "environment_id", "settings_profile_id", "settings_strategy_id",
        "effective_profile_id", "flags_profile_id", "flags_strategy_id", "limits_profile_id")


class RunRefused(PermissionError):
    """The run was refused before anything was deployed (account, approval, audit chain or digest)."""


def config_from_environment(environ=None) -> dict:
    raw = (os.environ if environ is None else environ).get("AIGP_SETTINGS_APPCONFIG", "")
    try:
        config = json.loads(raw)
    except ValueError:
        config = None
    if not isinstance(config, dict) or set(config) != set(KEYS) or not all(
            isinstance(config[key], str) and config[key] for key in KEYS):
        raise RunRefused("The settings route configuration must be a JSON object with exactly " + ", ".join(KEYS))
    return config


def _deploy(appconfig, config, profile: str, strategy: str, content: bytes, description: str) -> int:
    version = appconfig.create_hosted_configuration_version(
        ApplicationId=config["application_id"], ConfigurationProfileId=profile, Content=content,
        ContentType="application/json", Description=description[:1024])["VersionNumber"]
    return appconfig.start_deployment(
        ApplicationId=config["application_id"], EnvironmentId=config["environment_id"],
        DeploymentStrategyId=strategy, ConfigurationProfileId=profile, ConfigurationVersion=str(version),
        Description=description[:1024])["DeploymentNumber"]


def _wait(appconfig, config, number: int, *, timeout: float, sleep) -> tuple[str, tuple[str, ...]]:
    started, deployment = time.monotonic(), {}
    while time.monotonic() - started < timeout:
        deployment = appconfig.get_deployment(ApplicationId=config["application_id"],
                                              EnvironmentId=config["environment_id"], DeploymentNumber=number)
        if deployment.get("State") == DONE or deployment.get("State") in FAILED:
            break
        sleep(5)
    state = deployment.get("State") or "UNKNOWN"
    reasons = tuple(str(item.get("Description")) for item in deployment.get("EventLog", ())
                    if item.get("Description") and state != DONE)[:20]
    return state, reasons or ((f"Deployment {number} ended {state}",) if state != DONE else ())


def run(state, artifact: SettingsChangeArtifact, *, appconfig, sts, config: dict, actor: str,
        timeout: float = 600.0, sleep=time.sleep, applier=None) -> SettingsSaveResult:
    """``applier`` (W5c, the Console route): apply the approved artifact as the executor without waiting, record the
    AppConfig version and deployment, and answer PENDING; Execute polls the live read until every policy is ACTIVE.
    Without it (the CLI), the deployment is waited on as before."""
    account = sts.get_caller_identity()["Account"]
    if account != config["account"]:
        raise RunRefused(f"Credentials are for account {account}, the settings route is in {config['account']}")
    if artifact_digest(artifact) != artifact.digest:
        raise RunRefused("The artifact's digest does not match its canonical bytes")
    approval = approved(state, artifact.use_case_ref, artifact.digest)
    if approval is None:
        raise RunRefused(f"No approval of {artifact.use_case_ref} names {artifact.digest}; nothing was deployed")
    verification = audit_chain.verify(state, artifact.use_case_ref)
    if verification.outcome != "PASS":
        raise RunRefused(f"The audit chain of {artifact.use_case_ref} does not verify: {verification.reason}")
    content = artifact.model_dump_json().encode()
    if applier is not None:
        from aigp_console_api.settings_extension import SettingsNotApplied

        try:
            applier.apply(artifact)
        except SettingsNotApplied as error:  # the AWS reason verbatim; the applier restored the previous set
            record = audit_chain.append(state, scope_ref=artifact.use_case_ref, action="settings.run",
                                        subject_ref=artifact.digest, actor_ref=actor, payload={
                                            "settings_artifact_digest": artifact.digest,
                                            "approval_version": approval.version, "applied_by": "console",
                                            "outcome": "not-effective", "reasons": [str(error)[:2048]]})
            return SettingsSaveResult(use_case_ref=artifact.use_case_ref, settings_artifact_digest=artifact.digest,
                                      outcome=SettingsOutcome.NOT_EFFECTIVE, reasons=(str(error)[:2048],),
                                      audit_digest=record.record_digest, observed_at=utc_now())
        number = _deploy(appconfig, config, config["settings_profile_id"], config["settings_strategy_id"], content,
                         f"{artifact.digest} approved v{approval.version}")
        record = audit_chain.append(state, scope_ref=artifact.use_case_ref, action="settings.run",
                                    subject_ref=artifact.digest, actor_ref=actor, payload={
                                        "settings_artifact_digest": artifact.digest,
                                        "approval_version": approval.version, "applied_by": "console",
                                        "deployment_number": number, "outcome": "pending", "reasons": []})
        # The effective projection and the agent flags (A1, A2) follow through ``publish`` once the run reads back
        # effective: AppConfig runs one deployment per environment at a time.
        return SettingsSaveResult(use_case_ref=artifact.use_case_ref, settings_artifact_digest=artifact.digest,
                                  outcome=SettingsOutcome.PENDING, audit_digest=record.record_digest,
                                  observed_at=utc_now())
    number = _deploy(appconfig, config, config["settings_profile_id"], config["settings_strategy_id"], content,
                     f"{artifact.digest} approved v{approval.version}")
    outcome, reasons = _wait(appconfig, config, number, timeout=timeout, sleep=sleep)
    effective_ok = outcome == DONE
    record = audit_chain.append(state, scope_ref=artifact.use_case_ref, action="settings.run",
                                subject_ref=artifact.digest, actor_ref=actor, payload={
                                    "settings_artifact_digest": artifact.digest, "approval_version": approval.version,
                                    "deployment_number": number, "deployment_state": outcome,
                                    "reasons": list(reasons)})
    if effective_ok:  # A1, A2, A3: distribution only; the audit record and live Cedar stay the source of truth
        # Each waits for the one before (AppConfig runs one deployment per environment at a time; these take ms).
        # A3 here too: the size interceptor fails closed until the limits document exists (live, 29 Dec).
        projection = effective(state, artifact, record.record_digest)
        _wait(appconfig, config, _deploy(appconfig, config, config["effective_profile_id"],
              config["settings_strategy_id"], projection.model_dump_json().encode(),
              f"projection of {record.record_digest}"), timeout=timeout, sleep=sleep)
        if artifact.agent_flags:
            _wait(appconfig, config, _deploy(appconfig, config, config["flags_profile_id"],
                  config["flags_strategy_id"], json.dumps(artifact.agent_flags, sort_keys=True).encode(),
                  f"flags of {artifact.digest}"), timeout=timeout, sleep=sleep)
        _wait(appconfig, config, _deploy(appconfig, config, config["limits_profile_id"],
              config["settings_strategy_id"], request_limits_document(state).model_dump_json().encode(),
              f"limits after {artifact.digest}"), timeout=timeout, sleep=sleep)
    return SettingsSaveResult(use_case_ref=artifact.use_case_ref, settings_artifact_digest=artifact.digest,
                              outcome=SettingsOutcome.EFFECTIVE if effective_ok else SettingsOutcome.NOT_EFFECTIVE,
                              reasons=() if effective_ok else reasons, audit_digest=record.record_digest,
                              observed_at=utc_now())


def publish(state, use_case_ref: str, *, appconfig, config: dict, actor: str) -> dict:
    """After the newest settings run reads back effective: deploy the effective projection (A1), then the agent flags
    (A2), then the request-limits document (A3), one at a time (AppConfig runs one deployment per environment at a time), and read both back. One step per
    call (the API answers inside 29 s; the Console calls again until ``complete``); each started deployment is an audit
    record, so the next call knows where it is."""
    records = audit_chain.chain(state, use_case_ref).records
    run = next((item for item in reversed(records) if item.action == "settings.run"), None)

    def content(record) -> dict:
        return state.audit_payloads[record.payload_digest].content

    if run is None or "deployment_number" not in content(run):
        raise RunRefused(f"{use_case_ref} has no applied settings run to publish")
    artifact = state.settings_changes[run.subject_ref]
    done = next((content(item) for item in reversed(records) if item.action == "settings.publish"
                 and item.sequence > run.sequence), {})

    def status(number):
        return appconfig.get_deployment(ApplicationId=config["application_id"], EnvironmentId=config["environment_id"],
                                        DeploymentNumber=number).get("State", "UNKNOWN") if number else None
    states = {"settings": status(content(run)["deployment_number"]), "effective": status(done.get("effective")),
              "flags": status(done.get("flags")) if artifact.agent_flags else "none",
              "limits": status(done.get("limits"))}
    waiting = next((name for name in ("settings", "effective", "flags", "limits")
                    if states[name] not in (None, DONE, "none")), None)
    if any(states[name] in FAILED for name in states):
        raise RunRefused(f"A deployment of {use_case_ref} did not complete: {states}")
    if waiting is None and states["effective"] is None:  # A1 next
        projection = effective(state, artifact, run.record_digest)
        done = {"effective": _deploy(appconfig, config, config["effective_profile_id"], config["settings_strategy_id"],
                                     projection.model_dump_json().encode(), f"projection of {run.record_digest}")}
    elif waiting is None and states["flags"] is None:  # A2 after A1 completes
        done = {**done, "flags": _deploy(appconfig, config, config["flags_profile_id"], config["flags_strategy_id"],
                                         json.dumps(artifact.agent_flags, sort_keys=True).encode(),
                                         f"flags of {artifact.digest}")}
    elif waiting is None and states["limits"] is None:  # A3 last: every client's limits in effect, whole
        document = request_limits_document(state)
        done = {**done, "limits": _deploy(appconfig, config, config["limits_profile_id"], config["settings_strategy_id"],
                                          document.model_dump_json().encode(), f"limits after {artifact.digest}")}
    else:
        return {"use_case_ref": use_case_ref, "settings_artifact_digest": artifact.digest, **states,
                "complete": waiting is None}
    audit_chain.append(state, scope_ref=use_case_ref, action="settings.publish", subject_ref=artifact.digest,
                       actor_ref=actor, payload=done)
    started = {"effective": status(done.get("effective")), "flags": status(done.get("flags")) if artifact.agent_flags
               else "none", "limits": status(done.get("limits"))}
    return {"use_case_ref": use_case_ref, "settings_artifact_digest": artifact.digest, **states, **started,
            "complete": False}


def clients(config: dict, environ=None):
    """(appconfig, sts) clients; boto3 is imported here only."""
    import boto3

    from aigp.shared.aws import sdk_config

    region = (os.environ if environ is None else environ)["AWS_REGION"]
    config = sdk_config(connect_timeout=5, read_timeout=30, max_attempts=3)
    return (boto3.client("appconfig", region_name=region, config=config),
            boto3.client("sts", region_name=region, config=config))


def main(argv=None, *, state=None, client_pair=None, environ=None) -> int:
    """``aigp settings run --artifact <file> [--receipt <file>]``: prints the result; exit 0 only when effective."""
    import argparse

    parser = argparse.ArgumentParser(prog="aigp settings run")
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--receipt")
    parser.add_argument("--actor", default=os.environ.get("USER", "executor"))
    args = parser.parse_args(argv)
    from aigp_console_api.state import state_from_environment

    config = config_from_environment(environ)
    artifact = SettingsChangeArtifact.model_validate_json(open(args.artifact, "rb").read())
    appconfig, sts = client_pair or clients(config, environ)
    try:
        from aigp_console_api.settings_extension import applier_from_environment

        # The CLI applies with its own credentials and waits for ACTIVE (the extension only validates, W5c).
        result = run(state if state is not None else state_from_environment(), artifact, appconfig=appconfig,
                     sts=sts, config=config, actor=f"actor:{args.actor}", applier=applier_from_environment())
    except RunRefused as error:
        print(json.dumps({"refused": str(error)}))
        return 2
    text = result.model_dump_json(indent=2)
    if args.receipt:
        with open(args.receipt, "x") as handle:  # create-only: a receipt is never overwritten
            handle.write(text)
    print(text)
    return 0 if result.outcome == SettingsOutcome.EFFECTIVE else 1


__all__ = ["RunRefused", "config_from_environment", "main", "publish", "run"]
