"""Native enforcement routes. Lane P5 built the Control and Build ones (settings read, settings changes, Build
preview, Control checks, approval, settings run, audit chain). Execute and Check it's live (P6, P7) are
``native_execute_routes``.
"""
from __future__ import annotations

import json
import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from aigp_console_api import audit_chain as chains
from aigp_console_api import gateway_binding, settings_runner
from aigp_console_api import native_model_routes as model_routes
from aigp_console_api import native_settings as rendering
from aigp_console_api import use_case_registry as registry
from aigp_console_api.admin_routes import current_actor
from aigp_console_api.auth import (
    ConsolePrincipal,
    _gateway_claims,
    development_auth,
    resolve_principal,
)
from aigp_console_api.build_review_routes import Proposal, agent_stream
from aigp_console_api.contracts import utc_now
from aigp_console_api.native_contracts import (
    AuditChain,
    AuditChainVerification,
    BuildCandidateSubmit,
    BuildPreview,
    BuildPreviewRequest,
    BundleUploadRequest,
    BundleUploadUrls,
    EngineMode,
    GatewayClientCreated,
    GatewayClientRequest,
    KitImport,
    KitImportRequest,
    ModelRoutesRead,
    NativeApproval,
    NativeApprovalRequest,
    NativeBuildEvidence,
    NativeBundle,
    NativeCandidate,
    NativeCandidateCheck,
    NativeCheckRequest,
    NativeGatewayTargetRead,
    NativePolicyRead,
    NativeRateLimitRead,
    NativeSettingsRead,
    RateLimitEntry,
    SettingsChangeArtifact,
    SettingsPublishStatus,
    SettingsRunRequest,
    SettingsSaveResult,
)
from aigp_console_api.native_deploy import caller_name
from aigp_console_api.onboarding_contracts import LiveCheckOutcome

Principal = Annotated[ConsolePrincipal, Depends(resolve_principal)]
Ref = Annotated[str, Query(min_length=1, max_length=512, pattern=r"\S")]


def _actor(principal: ConsolePrincipal) -> str:
    return f"actor:{principal.identity.subject_key}"


def _actor_name(principal: ConsolePrincipal, request: Request) -> str | None:
    """The caller's sign-in name from the verified claims already on the request (the Cognito username is the
    invited email); a local development principal shows its subject. Display only, never an identity."""
    if development_auth():
        return principal.identity.subject_key
    claims = _gateway_claims(request)
    name = claims.get("email") or claims.get("username")
    return str(name)[:256] if name else None


class LiveSettingsReader:
    """Reads live policies, rate limits and targets (bedrock-agentcore-control; boto3 only when configured)."""

    engine_id = gateway_binding.LiveId("AIGP_POLICY_ENGINE")
    gateway_id = gateway_binding.LiveId("AIGP_HUB_GATEWAY_ID")

    def __init__(self, *, client, engine_id: str, gateway_id: str) -> None:
        self.client, self.engine_id, self.gateway_id = client, engine_id, gateway_id

    def read(self, use_case_ref: str, artifact: SettingsChangeArtifact | None) -> NativeSettingsRead:
        from aigp.governance.policies.backends.agentcore.control_plane import (
            _listed_policies,
            _pages,
        )
        from aigp_console_api.native_contracts import statement_of
        from aigp_console_api.settings_extension import owned_prefix

        gateway = self.client.get_gateway(gatewayIdentifier=self.gateway_id)
        mode = (gateway.get("policyEngineConfiguration") or {}).get("mode")
        prefix = owned_prefix(artifact) if artifact else rendering.policy_name(
            "use-case", use_case_ref.removeprefix("use-case:"), "")
        policies = tuple(NativePolicyRead(
            policy_id=item["policyId"], name=name, status=item["status"],
            status_reasons=tuple(str(reason)[:2048] for reason in item.get("statusReasons", ())),
            enforcement_mode=item.get("enforcementMode", "ACTIVE"),
            definition_digest=rendering.definition_digest(statement_of(item)))
            for name, item in sorted(_listed_policies(self.client, self.engine_id, "list_policies").items())
            if name.startswith(prefix))
        names = {spec.name for spec in artifact.rate_limits} if artifact else set()
        keys = {tuple(spec.dimension_keys) for spec in artifact.rate_limits} if artifact else set()
        limits = []
        for page in _pages(self.client, "list_gateway_rate_limits", gatewayIdentifier=self.gateway_id):
            for item in page.get("rateLimits", ()):
                # The limit named for the artifact, or the one it merged into (same dimension keys).
                if item.get("rateLimitId") in names or tuple(item.get("dimensionKeys") or ()) in keys:
                    keys = tuple(item.get("dimensionKeys") or ())
                    limits.append(NativeRateLimitRead(
                        rate_limit_id=item["rateLimitId"], name=item["rateLimitId"], dimension_keys=keys,
                        status=str(item.get("status") or "UNKNOWN"), entries=tuple(
                            RateLimitEntry(values=tuple(entry["dimensions"][key] for key in keys), metric=metric,
                                           limit=int(rate["rate"]),
                                           period_seconds=60 if rate.get("period") == "minute" else 1)
                            for entry in item.get("entries", ()) for metric in ("requests", "tokens", "connections")
                            for rate in entry.get(metric, ()))))
        target = artifact.gateway_target.name if artifact and artifact.gateway_target else None
        targets = tuple(NativeGatewayTargetRead(target_id=item["targetId"], name=item["name"],
                                                status=str(item.get("status") or "UNKNOWN"),
                                                status_reasons=tuple(map(str, item.get("statusReasons", ()))))
                        for page in _pages(self.client, "list_gateway_targets", gatewayIdentifier=self.gateway_id)
                        for item in page.get("items", ()) if item.get("name") == target)
        return NativeSettingsRead(use_case_ref=use_case_ref, gateway_ref=self.gateway_id, status="available",
                                  engine_mode=EngineMode(mode), policies=policies, rate_limits=tuple(limits),
                                  gateway_targets=targets, observed_at=utc_now())


def live_reader_from_environment(environ=None) -> LiveSettingsReader | None:
    from aigp_console_api.settings_extension import engine_and_gateway

    environ = os.environ if environ is None else environ
    ids = engine_and_gateway(environ)
    if ids is None or not environ.get("AWS_REGION"):
        return None
    from aigp.governance.policies.backends.agentcore.control_plane import agentcore_client

    reader = LiveSettingsReader(client=agentcore_client(environ["AWS_REGION"]), engine_id=ids[0], gateway_id=ids[1])
    reader._binding_environ = environ  # follow the active record after a swap
    return reader


def routes_reader_from_environment(environ=None):
    """The hub routes document reader (AppConfig, lazy boto3); unconfigured reads as an empty list with a reason."""
    config = model_routes.config_from_environment(environ)

    def read() -> ModelRoutesRead:
        if config is None:
            return model_routes.read(None, None)
        import boto3  # lazy: building the router makes no AWS client

        from aigp.shared.aws import sdk_config

        region = (os.environ if environ is None else environ).get("AWS_REGION")
        return model_routes.read(boto3.client("appconfig", region_name=region, config=sdk_config(
            connect_timeout=2, read_timeout=5, total_max_attempts=2)), config)
    return read


def native_router(state=None, authorize_scope=None, *, live_reader: LiveSettingsReader | None = None,
                  run_clients=None, environ=None, gateway_clients=None, bundles=None, applier=None,
                  routes_reader=None, routes_cfn=None, directory=None, control_store=None) -> APIRouter:
    """``control_store`` (control_sets.ControlSetStore): the approval saves the candidate's proposed controls there."""
    router = APIRouter(tags=["Native enforcement"])
    read_routes = routes_reader or routes_reader_from_environment(environ)

    def routes() -> tuple:
        return read_routes().routes

    def route_live(route, appconfig) -> None:
        """Before the settings run writes the permit on a route: the route is live in the routes stack, and the hub
        routes document lists it (published from the stack when it does not yet)."""
        config = model_routes.config_from_environment(environ)
        if config is None:
            raise settings_runner.RunRefused("The artifact names a model route and no routes stack is configured "
                                             "(AIGP_MODEL_ROUTES)")
        if routes_cfn is not None:
            cfn = routes_cfn
        else:
            import boto3  # lazy

            from aigp.shared.aws import sdk_config

            cfn = boto3.client("cloudformation", region_name=(os.environ if environ is None else environ).get(
                "AWS_REGION"), config=sdk_config(connect_timeout=3, read_timeout=10))
        live = model_routes.stack_routes(cfn, config)
        if not any(item.target_name == route.target_name and item.status == "live" for item in live):
            raise settings_runner.RunRefused(f"{route.route_ref} is not live in {config['stack_name']} yet: deploy "
                                             "the approved stack first (it creates the route)")
        if not any(item.target_name == route.target_name for item in read_routes().routes):
            model_routes.publish(appconfig, config, live)

    def allow(principal: ConsolePrincipal, action: str, scope_ref: str) -> None:
        principal.require(action)
        if authorize_scope is not None:
            authorize_scope(principal, action, scope_ref)

    def allow_review(principal: ConsolePrincipal, action: str, use_case_ref: str):
        """Candidate reviews: a use case whose record is still pending has no scope yet, so the Controller reviews it
        on the record's spoke scope (hub grants cover it), in the caller's security domain. Returns the pending
        record, or None when the ordinary use-case check applied. Build actions keep the ordinary check."""
        pending = registry.pending_record(state, use_case_ref) if state is not None else None
        if pending is None or not action.startswith("control:"):
            allow(principal, action, use_case_ref)
            return None
        principal.require(action)
        spoke = registry.pending_spoke_scope(state, pending, principal, check_domain=not development_auth())
        if spoke is None:
            raise HTTPException(403, "The pending use-case record names no spoke in your security domain.")
        if authorize_scope is not None:
            authorize_scope(principal, action, spoke)
        return pending

    def changes(use_case_ref: str) -> list[SettingsChangeArtifact]:
        """Newest first: by the newest approval naming each digest, then its candidate's submission. The store's own
        order is by key (a digest), not by save (live, W5c: a restored change was not the newest)."""
        approved = {}
        for item in state.native_approvals.values():
            if item.use_case_ref == use_case_ref:
                approved[item.settings_artifact_digest] = max(item.version, approved.get(item.settings_artifact_digest, 0))
        submitted = {digest: str(candidate.submitted_at) for digest, candidate in state.native_candidates.items()}
        return sorted((item for item in state.settings_changes.values() if item.use_case_ref == use_case_ref),
                      key=lambda item: (approved.get(item.digest, 0), submitted.get(item.digest, "")), reverse=True)

    def stored(use_case_ref: str, digest: str) -> SettingsChangeArtifact:
        artifact = state.settings_changes.get(digest)
        if artifact is None or artifact.use_case_ref != use_case_ref:
            raise HTTPException(404, f"No stored settings change {digest} for {use_case_ref}")
        return artifact

    def candidate_stack(use_case_ref: str, digest: str, given):
        """The stack artifact Build submitted with this settings artifact; a different one in the request is refused."""
        candidate = state.native_candidates.get(digest)
        stack = candidate.stack_artifact if candidate else None
        if given is not None and given != stack:
            raise HTTPException(409, "The stack artifact differs from the one Build submitted with this candidate")
        if use_case_ref.startswith("use-case:") and stack is None:
            raise HTTPException(409, "No submitted candidate names this settings artifact and its CloudFormation "
                                     "artifact; Build submits both first")
        return stack

    def template(digest: str) -> str | None:
        candidate = state.native_candidates.get(digest)
        return candidate.stack_template if candidate else None

    def live(use_case_ref: str, artifact: SettingsChangeArtifact | None) -> NativeSettingsRead:
        if live_reader is None:
            return NativeSettingsRead(use_case_ref=use_case_ref, gateway_ref="gateway:unconfigured",
                                      status="unavailable", observed_at=utc_now(),
                                      reason="No Gateway or policy engine is configured (AIGP_HUB_GATEWAY_ID, "
                                             "AIGP_POLICY_ENGINE)")
        try:
            return live_reader.read(use_case_ref, artifact)
        except Exception as error:  # noqa: BLE001 - the AWS error verbatim, as unknown, never as an empty set
            return NativeSettingsRead(use_case_ref=use_case_ref, gateway_ref=live_reader.gateway_id,
                                      status="unavailable", observed_at=utc_now(),
                                      reason=f"{type(error).__name__}: {error}"[:2048])

    @router.get("/v1/control/native/settings", response_model=NativeSettingsRead)
    def native_settings(use_case_ref: Ref, principal: Principal):
        """Live policies (status, statusReasons, enforcementMode), rate limits and Gateway targets of a use case. The
        Executor reads it too: Execute polls it after Run settings artifact until every policy is ACTIVE."""
        allow(principal, "control:read" if "control:read" in principal.actions else "execute:read", use_case_ref)
        newest = changes(use_case_ref)
        return live(use_case_ref, newest[0] if newest else None)

    @router.get("/v1/control/native/universal-policies")
    def universal_policies(principal: Principal) -> list[dict]:
        """Universal controls > Policies: the policies every use case gets, rendered with the hub values and a
        ``{use case}`` placeholder (native_settings.universal_policies). Read only."""
        allow(principal, "control:read", "hub")
        try:
            return rendering.universal_policies(state, rendering.gateway_arn(environ))
        except rendering.RenderRefused as error:
            raise HTTPException(503, str(error)) from error

    @router.post("/v1/control/native/settings-changes", response_model=SettingsChangeArtifact)
    def save_settings_change(body: SettingsChangeArtifact, principal: Principal):
        """Store a digest-addressed settings change for approval (create-only; the same digest is idempotent)."""
        allow(principal, "build:edit", body.use_case_ref)
        if rendering.artifact_digest(body) != body.digest:
            raise HTTPException(422, "The digest does not match the artifact's canonical bytes")
        if findings := rendering.cedar_syntax_findings(body):
            raise HTTPException(422, {"message": "The Cedar structure check failed", "reasons": list(findings)})
        if body.digest not in state.settings_changes:
            from aigp_console_api.work import commit_records

            commit_records(state, (("settings_changes", body.digest, body, None),))
        return body

    @router.get("/v1/control/native/settings-changes", response_model=list[SettingsChangeArtifact])
    def list_settings_changes(use_case_ref: Ref, principal: Principal):
        """The stored settings changes of a use case (or the hub / a spoke), newest first."""
        # The Executor reads them too: Execute compares the approved artifact with the live settings before a rerun.
        allow(principal, "control:read" if "control:read" in principal.actions else "execute:read", use_case_ref)
        return changes(use_case_ref)

    @router.post("/v1/build/native/candidates", response_model=NativeCandidate, status_code=201)
    def submit_candidate(body: BuildCandidateSubmit, principal: Principal, request: Request):
        """B2 Submit: store both artifacts together; the approval later names both digests."""
        artifact = body.settings_artifact
        allow(principal, "build:edit", artifact.use_case_ref)
        if rendering.artifact_digest(artifact) != artifact.digest or rendering.cedar_syntax_findings(artifact):
            raise HTTPException(422, "The settings artifact fails its digest or Cedar structure check")
        if body.bundle is not None:
            if bundles is None:
                raise HTTPException(503, "The native bundle bucket is not configured (AIGP_NATIVE_BUNDLE_BUCKET)")
            if not body.bundle.code_key.startswith(f"native/{artifact.use_case_ref.removeprefix('use-case:')}/") \
                    or not bundles.exists(body.bundle.code_key, body.bundle.code_version_id):
                raise HTTPException(422, "The bundle's code object version is not in this use case's bundle")
        candidate = NativeCandidate(**body.model_dump(exclude={"agent_notes"}), submitted_by_ref=_actor(principal),
                                    submitted_by_name=_actor_name(principal, request), submitted_at=utc_now())
        current = state.native_candidates.get(artifact.digest)
        if current is not None:
            if current.model_dump(exclude={"submitted_by_ref", "submitted_by_name", "submitted_at", "schema_version",
                                           "model_route"}) != body.model_dump(exclude={"agent_notes"}):
                raise HTTPException(409, "This settings artifact was submitted with another stack artifact")
            return current
        # A35: Control's candidate check runs here too; Submit is refused while a row is missing (FAIL).
        result = rendering.check(state, artifact, body.stack_artifact, live(artifact.use_case_ref, artifact),
                                 body.stack_template, routes() if artifact.model_route else ())
        if not result.passed:
            raise HTTPException(409, {"code": "CHECK_MISSING", "message": "Submit waits until no control check is "
                                      "missing.", "missing": [f"{row.name}: {row.detail}" for row in result.rows
                                                              if row.outcome == LiveCheckOutcome.FAIL]})
        evidence = evidence_record(artifact.use_case_ref, artifact.digest, body, result, _actor(principal))
        from aigp_console_api.work import commit_records

        commit_records(state, (("native_candidates", artifact.digest, candidate, None),
                               *((("native_evidence", artifact.digest, evidence, None),)
                                 if evidence is not None and artifact.digest not in state.native_evidence else ()),
                               *((("settings_changes", artifact.digest, artifact, None),)
                                 if artifact.digest not in state.settings_changes else ())))
        return candidate

    def evidence_record(use_case_ref, digest, body: BuildCandidateSubmit, result, actor) -> NativeBuildEvidence | None:
        """One immutable record of the check rows and the agent notes, bound to both digests (None: no stack)."""
        if body.stack_artifact is None:
            return None
        draft = NativeBuildEvidence.model_construct(
            use_case_ref=use_case_ref, settings_artifact_digest=digest,
            stack_template_digest=body.stack_artifact.template_digest, rows=result.rows,
            agent_notes=body.agent_notes, kit=body.kit, runtime_target=body.runtime_target, recorded_by_ref=actor, recorded_at=utc_now(), digest="").model_dump(mode="json")
        return NativeBuildEvidence.model_validate({**draft, "digest": NativeBuildEvidence.digest_of(draft)})

    @router.get("/v1/control/native/evidence/{use_case_ref}", response_model=NativeBuildEvidence)
    def build_evidence(use_case_ref: str, digest: Ref, principal: Principal):
        """Candidate reviews: the evidence Build saved at Submit for one settings artifact digest (A35)."""
        allow_review(principal, "control:read" if "control:read" in principal.actions else "build:read", use_case_ref)
        found = state.native_evidence.get(digest)
        if found is None or found.use_case_ref != use_case_ref:
            raise HTTPException(404, f"No Build evidence for {digest} in {use_case_ref}")
        return found

    @router.get("/v1/control/native/candidates", response_model=list[NativeCandidate])
    def list_candidates(use_case_ref: Ref, principal: Principal):
        """Candidate reviews and Build > Your builds: the submitted candidates (settings artifact + stack_artifact),
        newest first."""
        allow_review(principal, "control:read" if "control:read" in principal.actions else "build:read", use_case_ref)
        found = sorted((item for item in state.native_candidates.values()
                        if item.settings_artifact.use_case_ref == use_case_ref),
                       key=lambda item: item.submitted_at, reverse=True)
        hub = routes() if any(item.settings_artifact.model_route for item in found) else ()
        return [item.model_copy(update={"model_route": model_routes.candidate_route(item.settings_artifact, hub)})
                for item in found]

    @router.get("/v1/control/model-routes", response_model=ModelRoutesRead)
    def list_model_routes(principal: Principal):
        """The hub routes list (AppConfig document ``routes``): Build picks one, Control shows pre-approved or new."""
        principal.require("control:read" if "control:read" in principal.actions else "build:read")
        return read_routes()

    @router.post("/v1/build/native/bundle-uploads", response_model=BundleUploadUrls)
    def bundle_uploads(body: BundleUploadRequest, principal: Principal):
        """Build: presigned PUT URLs for the code zip and the documents, under a new prefix of this use case."""
        allow(principal, "build:edit", body.use_case_ref)
        if bundles is None:
            raise HTTPException(503, "The native bundle bucket is not configured (AIGP_NATIVE_BUNDLE_BUCKET)")
        import uuid

        base = f"native/{body.use_case_ref.removeprefix('use-case:')}/{uuid.uuid4().hex}"
        code_key = f"{base}/code/{body.code_name}"
        return BundleUploadUrls(code_key=code_key, code_url=bundles.upload_url(code_key),
                                documents_prefix=f"{base}/documents/",
                                document_urls={name: bundles.upload_url(f"{base}/documents/{name}")
                                               for name in body.document_names})

    @router.post("/v1/build/native/kit-import", response_model=KitImport)
    def kit_import(body: KitImportRequest, principal: Principal):
        """Build > From S3: read a kit folder's manifest.json and files, check every sha256, then copy the code zip and
        the documents into a new bundle prefix of this use case, as the upload path would have put them."""
        import hashlib
        import re
        import uuid

        allow(principal, "build:edit", body.use_case_ref)
        if bundles is None:
            raise HTTPException(503, "The native bundle bucket is not configured (AIGP_NATIVE_BUNDLE_BUCKET)")
        bucket, _, folder = body.uri.removeprefix("s3://").partition("/")
        if bucket != bundles.bucket or ".." in folder:
            raise HTTPException(422, f"The kit folder must be under s3://{bundles.bucket}/kits/")
        found = bundles.read(f"{folder}manifest.json")
        if found is None:
            raise HTTPException(422, f"No manifest.json in {body.uri}")
        try:
            files = {item["path"]: item["sha256"] for item in json.loads(found[0])["files"]}
        except (ValueError, KeyError, TypeError) as error:
            raise HTTPException(422, f"manifest.json is not a kit manifest: {error}") from error
        name = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
        templates = [path for path in files if path.endswith((".yaml", ".yml")) and "/" not in path]
        parameters = [path for path in files if path.startswith("parameters/") and path.endswith(".json")]
        zips = [path for path in files if path.endswith(".zip") and "/" not in path]
        documents = [path for path in files if path.startswith("docs/") and name.match(path.removeprefix("docs/"))]
        for kind, paths in (("template (*.yaml)", templates), ("parameters/*.json", parameters),
                            ("code zip (*.zip)", zips)):
            if len(paths) != 1:
                raise HTTPException(422, f"The manifest must list exactly one {kind}; it lists {len(paths)}")
        if not documents or not name.match(zips[0]):
            raise HTTPException(422, "The manifest must list at least one docs/<name> document and a plain zip name")
        read: dict[str, tuple[bytes, str]] = {}
        for path in (templates[0], parameters[0], zips[0], *documents):
            got = bundles.read(folder + path)
            if got is None:
                raise HTTPException(422, f"{path} is in the manifest and missing from {body.uri}")
            if hashlib.sha256(got[0]).hexdigest() != files[path]:
                raise HTTPException(422, f"{path} differs from the manifest: its sha256 is not {files[path]}")
            read[path] = got
        base = f"native/{body.use_case_ref.removeprefix('use-case:')}/{uuid.uuid4().hex}"
        code_key = f"{base}/code/{zips[0]}"
        version = bundles.copy(folder + zips[0], code_key, read[zips[0]][1])
        for path in documents:
            bundles.copy(folder + path, f"{base}/documents/{path.removeprefix('docs/')}", read[path][1])
        return KitImport(template_name=templates[0], template_text=read[templates[0]][0].decode(),
                         parameters_text=read[parameters[0]][0].decode(), code_name=zips[0],
                         bundle=NativeBundle(code_key=code_key, code_version_id=version,
                                             documents_prefix=f"{base}/documents/"),
                         document_names=tuple(path.removeprefix("docs/") for path in documents))

    @router.post("/v1/build/native/gateway-client", response_model=GatewayClientCreated, status_code=201)
    def gateway_client(body: GatewayClientRequest, principal: Principal):
        """Build > New use case (O5): the Console creates the use case's Gateway caller client and its Token Vault
        provider; the client ID goes in the draft."""
        principal.require("build:edit")
        if gateway_clients is None:
            raise HTTPException(503, "The Gateway client check is not configured (AIGP_HUB_GATEWAY_ID, "
                                     "AIGP_CONSOLE_JWT_ISSUER)")
        name = caller_name(body.use_case_id, body.environment)
        try:
            client_id = gateway_clients.create(name)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return GatewayClientCreated(client_name=name, client_id=client_id)

    @router.post("/v1/build/native/preview", response_model=BuildPreview)
    def build_preview(body: BuildPreviewRequest, principal: Principal):
        """B2 + B3: the rendered settings artifact, the stack artifact and the Controls that apply (conflicts)."""
        allow(principal, "build:read", body.use_case_ref)
        try:
            return rendering.preview(state, body.use_case_ref, body.needs, body.stack_artifact, environ,
                                     routes() if body.needs.model_route else (), body.proposed_controls,
                                     body.stack_template, live(body.use_case_ref, None) if body.stack_template else None)
        except LookupError as error:
            raise HTTPException(404, str(error)) from error

    @router.post("/v1/build/native/review-notes", response_model=Proposal)
    def review_notes(body: BuildPreviewRequest, principal: Principal):
        """A35: the Build Review agent's why note per check row, as an SSE stream (``agent_stream``). It explains
        the deterministic check only: it proposes, never passes a row, and a failed run blocks nothing."""
        allow(principal, "build:read", body.use_case_ref)
        try:
            found = rendering.preview(state, body.use_case_ref, body.needs, body.stack_artifact, environ,
                                      routes() if body.needs.model_route else (), body.proposed_controls,
                                      body.stack_template, live(body.use_case_ref, None))
        except LookupError as error:
            raise HTTPException(404, str(error)) from error
        if found.check is None:
            raise HTTPException(409, found.reason or "Give the template text to check the draft first")
        message = json.dumps({"native_check": found.check.model_dump(mode="json"), "note_format": (
            "One recommendation per row whose outcome is not PASS, each starting with the row name and a colon, for "
            "example 'observability: ...'. UNKNOWN is never a pass.")})
        return agent_stream("build_review", persona="build", scope_ref=body.use_case_ref, message=message, state=state)

    @router.post("/v1/control/native/checks", response_model=NativeCandidateCheck)
    def check_candidate(body: NativeCheckRequest, principal: Principal):
        """B4: Control checks both artifacts (deterministic; UNKNOWN rows stay visible)."""
        allow_review(principal, "control:read", body.use_case_ref)
        artifact = stored(body.use_case_ref, body.settings_artifact_digest)
        stack = candidate_stack(body.use_case_ref, artifact.digest, body.stack_artifact)
        return rendering.check(state, artifact, stack, live(body.use_case_ref, artifact), template(artifact.digest),
                               routes() if artifact.model_route else ())

    @router.post("/v1/control/native/approvals", response_model=NativeApproval, status_code=201)
    def approve(body: NativeApprovalRequest, principal: Principal, request: Request):
        """B5: one audit record naming the settings artifact digest and the CloudFormation template digest. A pending
        use-case record is approved in the same write (one audited action; its groups then hold the use case)."""
        pending = allow_review(principal, "control:activate", body.use_case_ref)
        artifact = stored(body.use_case_ref, body.settings_artifact_digest)
        stack = candidate_stack(body.use_case_ref, artifact.digest, body.stack_artifact)
        hub = routes() if artifact.model_route else ()
        result = rendering.check(state, artifact, stack, live(body.use_case_ref, artifact), template(artifact.digest),
                                 hub)
        record = None
        if pending is not None:  # the admin record approval's own rules: current groups, separation of duties
            actor = current_actor(directory, principal, request, "control:activate")
            record = registry.approval_writes(state, pending.use_case.id, pending.version, actor,
                                              principal.identity.security_domain_id)
        proposed = getattr(state.native_candidates.get(artifact.digest), "proposed_controls", None) or {}
        if proposed:  # the Controller owns use-case values: Build's proposal becomes the use case's control set here
            if control_store is None:
                raise HTTPException(503, "The candidate proposes control values and no control-set store is wired")
            use_case = state.use_cases.get(body.use_case_ref.removeprefix("use-case:"))
            found = rendering.proposal_findings(state, use_case, proposed) if use_case else ()
            if found:
                raise HTTPException(409, {"code": "CONTROL_SET_LOOSENS", "message": "The proposed control values "
                                          "loosen the hub or spoke; nothing was approved.",
                                          "findings": [item.reason for item in found]})
        try:
            approval = rendering.approve(state, artifact, stack, result, actor=_actor(principal),
                                         actor_name=_actor_name(principal, request), reason=body.reason, routes=hub,
                                         record=record)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        if proposed:
            # shortcut: the save authorizes on the spoke scope after the approval is recorded, so an approver without
            # the spoke grant gets 403 with the approval kept; check the grant first if that case shows up.
            save_proposed(principal, body.use_case_ref, proposed, approval)
        return approval

    def save_proposed(principal: ConsolePrincipal, use_case_ref: str, proposed: dict, approval) -> None:
        """The use case's next control-set version: its current values with Build's proposal on top."""
        from aigp_console_api.control_configuration_contracts import ControlLevel, ControlSetSave
        from aigp_console_api.control_sets import heads

        head = heads(state).get(use_case_ref)
        controls = {**(head.controls if head else {}), **proposed}
        if head is not None and head.controls == controls:
            return
        control_store.save(principal, ControlSetSave(
            level=ControlLevel.USE_CASE, scope_ref=use_case_ref, expected_version=head.record.version if head else 0,
            controls=controls, reason=f"approved with {approval.settings_artifact_digest} (Build's proposal)"))

    @router.post("/v1/execute/native/settings-runs", response_model=SettingsSaveResult)
    def run_settings(body: SettingsRunRequest, principal: Principal):
        """Run the approved settings artifact; effective or not effective, with the audit digest."""
        allow(principal, "execute:promote", body.use_case_ref)
        artifact = stored(body.use_case_ref, body.settings_artifact_digest)
        try:
            config = settings_runner.config_from_environment(environ)
            appconfig, sts = run_clients or settings_runner.clients(config, environ)
            if artifact.model_route is not None:
                route_live(artifact.model_route, appconfig)
            return settings_runner.run(state, artifact, appconfig=appconfig, sts=sts, config=config,
                                       actor=_actor(principal),
                                       applier=applier(body.use_case_ref) if applier else None)
        except settings_runner.RunRefused as error:
            raise HTTPException(409, str(error)) from error

    @router.post("/v1/execute/native/settings-publish/{use_case_ref}", response_model=SettingsPublishStatus)
    def publish_settings(use_case_ref: str, principal: Principal):
        """After the run reads back effective (Execute, or a hub or spoke save): A1 then A2, one step per call."""
        allow(principal, "execute:promote" if "execute:promote" in principal.actions else "control:activate",
              use_case_ref)
        try:
            config = settings_runner.config_from_environment(environ)
            appconfig, _sts = run_clients or settings_runner.clients(config, environ)
            return settings_runner.publish(state, use_case_ref, appconfig=appconfig, config=config,
                                           actor=_actor(principal))
        except settings_runner.RunRefused as error:
            raise HTTPException(409, str(error)) from error
        except Exception as error:  # an AppConfig refusal, verbatim (never a bare 500): the run itself stands
            if not hasattr(error, "response"):
                raise
            raise HTTPException(409, f"AppConfig refused the publish: {error}") from error

    @router.get("/v1/control/native/audit", response_model=AuditChain)
    def audit_chain(scope_ref: Ref, principal: Principal, limit: int | None = Query(default=None, ge=1, le=100),
                    before: int | None = Query(default=None, ge=0)):
        """The SHA-256 audit hash chain of a scope, oldest first. With ``limit`` (and ``before``, a sequence): one page,
        the newest ``limit`` records before ``before`` (default the head); the next page is ``before`` = its first
        record's sequence, and sequence 0 is the last page. Without them: the whole chain, as before."""
        allow(principal, "control:read", scope_ref)
        try:
            return chains.chain(state, scope_ref, limit=limit, before=before)
        except ValueError as error:
            raise HTTPException(409, f"The audit chain is broken: {error}") from error

    @router.get("/v1/control/native/audit/verify", response_model=AuditChainVerification)
    def verify_audit_chain(scope_ref: Ref, principal: Principal):
        """Recompute the audit chain (demo mode, no KMS signing)."""
        allow(principal, "control:read", scope_ref)
        return chains.verify(state, scope_ref)

    return router


__all__ = ["LiveSettingsReader", "live_reader_from_environment", "native_router"]
