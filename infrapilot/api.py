from pathlib import Path, PurePosixPath
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import yaml

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from infrapilot import catalog
from infrapilot.ansible_sources import MissingCheckout
from infrapilot.bootstrap_vault import MAX_VAULT_BASE64, VAULT_VARIABLE, decode_uploaded_vault, pinned_inventory_vault
from infrapilot.db import connect
from infrapilot.github_connections import ConnectionName, GitHubSelection, public_connections
from infrapilot.github_sources import SourceChoicesRequest, discover_sources
from infrapilot.github_onboarding import GitHubReviewRequest, app_file, check_existing_pipeline, get_from_github, read_release_settings, review, use_connection
from infrapilot.github_publish import ConfirmedPublish, PublishRequest, prepare, publish
from infrapilot.onboarding import (
    AWS_REGION, AWS_ZONE, GITHUB_REPOSITORY, JENKINS_JOB_PATH, SLUG, ExistingSource, ExistingPipelinePath, GitHubVault, OnboardingRequest, VaultFilePath, bundle, render_jenkinsfile, validate_aws_zones,
)
from infrapilot.onboarding_aws import (
    AWS_PROFILE_NAME, STATE_BUCKET_NAME, ami_options, aws_profiles, enabled_regions,
    instance_type_options, regional_options, state_bucket_choices, verify_state_bucket,
)
from infrapilot.jenkins_compatibility import ansible_contract, ansible_job_path_patch, existing_pipeline_contract, job_script_path
from infrapilot.preview_access import NO_CACHE, read_preview
from infrapilot.setup_validation import discover_jenkins_jobs, validate_setup
from infrapilot.vault_wsl import check_vault_on_runner, discover_inventory_on_runner

app = FastAPI(title="InfraPilot")
DASHBOARD = Path(__file__).parent / "dashboard"
app.mount("/dashboard/assets", StaticFiles(directory=DASHBOARD), name="dashboard-assets")


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    if request.url.path.startswith("/onboarding/"):
        detail = [
            {key: item[key] for key in ("loc", "msg", "type")}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": detail})
    return await request_validation_exception_handler(request, error)


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(DASHBOARD / "index.html", media_type="text/html")


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository: str | None = Field(
        default=None, max_length=180, pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$"
    )
    project_id: str | None = Field(default=None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    profile: Literal["local-preview", "jenkins-kind", "github-actions-kind", "jenkins-eks"] = "local-preview"
    expires_in_hours: int = Field(default=8, ge=1, le=24)


def validate_browser_origin(request: Request, *, required=False):
    origin = request.headers.get("origin")
    if origin is not None or required:
        try:
            browser_origin = urlsplit(origin or "")
            allowed = (
                browser_origin.scheme == request.url.scheme
                and browser_origin.netloc == request.headers.get("host")
                and browser_origin.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        except ValueError:
            allowed = False
        if not allowed:
            raise HTTPException(403, "Open InfraPilot from a local browser address.")


@app.get("/onboarding", include_in_schema=False)
def onboarding_page():
    return FileResponse(
        DASHBOARD / "onboarding.html", media_type="text/html", headers={"Cache-Control": "no-cache"},
    )


def validate_onboarding_origin(request: Request):
    validate_browser_origin(request, required=True)
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "Open onboarding from the local InfraPilot host.")


class InventoryVaultCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    existing_ansible: ExistingSource
    github_connection: GitHubSelection | None = None


@app.post("/onboarding/inventory-vault")
def onboarding_inventory_vault(settings: InventoryVaultCheck, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    remote_error = None
    if settings.github_connection is not None:
        try:
            found = pinned_inventory_vault(settings.existing_ansible, settings.github_connection)
            if found is not None:
                return {"path": found[0].as_posix()}
        except ValueError as error:
            remote_error = error
    try:
        path = discover_inventory_on_runner(settings.existing_ansible)
    except MissingCheckout as error:
        if settings.github_connection is None:
            raise HTTPException(422, str(error)) from error
        path = None
    except (OSError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
    if path is None and remote_error is not None:
        raise HTTPException(422, str(remote_error))
    return {"path": path, "runner": path is not None}


class BootstrapVaultCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    password: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    project: str | None = Field(default=None, max_length=24, pattern=SLUG)
    repository: str | None = Field(default=None, max_length=181, pattern=GITHUB_REPOSITORY)
    environment: str | None = Field(default=None, max_length=20, pattern=SLUG)
    existing_ansible: ExistingSource | None = None
    github_connection: GitHubSelection | None = None
    vault_file: VaultFilePath | None = None
    github_vault: GitHubVault | None = None
    encrypted_vault: SecretStr | None = Field(default=None, min_length=1, max_length=MAX_VAULT_BASE64)
    variables: list[Annotated[str, Field(max_length=100, pattern=VAULT_VARIABLE)]] = Field(default_factory=list, max_length=20)


@app.post("/onboarding/check-vault")
def onboarding_check_vault(settings: BootstrapVaultCheck, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        sources = (settings.vault_file, settings.github_vault, settings.encrypted_vault)
        if sum(source is not None for source in sources) > 1:
            raise ValueError("Select one Vault source.")
        if (not any(sources) and settings.existing_ansible is None
                and not (settings.project and settings.repository and settings.environment)):
            raise ValueError("Fill in the project name, repository and environment above to locate generated Ansible.")
        uploaded_vault = (decode_uploaded_vault(settings.encrypted_vault.get_secret_value())
                          if settings.encrypted_vault is not None else None)
        if not any(sources) and settings.existing_ansible is not None and settings.github_connection is not None:
            found = pinned_inventory_vault(settings.existing_ansible, settings.github_connection)
            if found is not None:
                uploaded_vault = found[1]
        check_vault_on_runner(
            settings.existing_ansible, project=settings.project, repository=settings.repository,
            environment=settings.environment,
            password=settings.password.get_secret_value() if settings.password is not None else None,
            vault_file=settings.vault_file, github_vault=settings.github_vault,
            variables=settings.variables, uploaded_vault=uploaded_vault,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except OSError as error:
        raise HTTPException(422, "The Vault or password source is unavailable on this runner.") from error
    response.headers["Cache-Control"] = "no-store"
    return {"detail": "Vault unlocked."}


AWSProfileQuery = Annotated[str | None, Query(pattern=AWS_PROFILE_NAME)]


@app.post("/onboarding/aws-profiles")
def onboarding_aws_profiles(request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        profiles = aws_profiles()
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return {"profiles": profiles}


@app.post("/onboarding/aws-state-buckets")
def onboarding_aws_state_buckets(
    request: Request, response: Response,
    region: Annotated[str, Query(pattern=AWS_REGION, max_length=32)],
    profile: AWSProfileQuery = None,
    bucket: Annotated[str | None, Query(pattern=STATE_BUCKET_NAME)] = None,
):
    validate_onboarding_origin(request)
    try:
        if bucket is None:
            result = state_bucket_choices(region, profile)
        else:
            result = verify_state_bucket(bucket, region, profile)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/aws-options")
def onboarding_aws_options(http_request: Request, response: Response,
                           region: Annotated[str | None, Query(pattern=AWS_REGION, max_length=32)] = None,
                           profile: AWSProfileQuery = None):
    validate_onboarding_origin(http_request)
    try:
        result = enabled_regions(profile) if region is None else regional_options(region, profile)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/aws-amis")
def onboarding_aws_amis(
    request: Request, response: Response,
    region: Annotated[str, Query(pattern=AWS_REGION, max_length=32)],
    profile: AWSProfileQuery = None,
):
    validate_onboarding_origin(request)
    try:
        result = ami_options(region, profile)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/aws-instance-types")
def onboarding_aws_instance_types(
    http_request: Request, response: Response,
    region: Annotated[str, Query(pattern=AWS_REGION, max_length=32)],
    az_a: Annotated[str, Query(pattern=AWS_ZONE, max_length=33)],
    az_b: Annotated[str, Query(pattern=AWS_ZONE, max_length=33)],
    profile: AWSProfileQuery = None,
):
    validate_onboarding_origin(http_request)
    try:
        validate_aws_zones(region, az_a, az_b)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        result = instance_type_options(region, az_a, az_b, profile)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/github-connections")
def onboarding_github_connections(request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        choices = public_connections()
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return {"connections": choices}


@app.post("/onboarding/github-connection")
def onboarding_github_connection(name: ConnectionName, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        with use_connection(check_name=name) as identity:
            result = identity
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/source-choices")
def onboarding_source_choices(settings: SourceChoicesRequest, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        with use_connection(settings.github_connection):
            result = discover_sources(settings)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/release-settings")
def onboarding_release_settings(
    request: Request, response: Response,
    repository: Annotated[str, Query(pattern=GITHUB_REPOSITORY, max_length=181)],
    connection: GitHubSelection | None = None,
):
    validate_onboarding_origin(request)
    try:
        with use_connection(connection):
            settings = read_release_settings(repository)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return settings


@app.post("/onboarding/github-review")
def onboarding_github_review(request: GitHubReviewRequest, http_request: Request, response: Response):
    validate_onboarding_origin(http_request)
    try:
        with use_connection(request.github_connection):
            result = review(request)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/github-publish-preview")
def onboarding_github_publish_preview(request: PublishRequest, http_request: Request, response: Response):
    validate_onboarding_origin(http_request)
    try:
        with use_connection(request.settings.github_connection):
            result = prepare(request)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/github-publish")
def onboarding_github_publish(request: ConfirmedPublish, http_request: Request, response: Response):
    validate_onboarding_origin(http_request)
    try:
        with use_connection(request.settings.github_connection):
            result = publish(request)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


class JenkinsJobChoices(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    existing_ansible: ExistingSource
    github_connection: GitHubSelection | None = None


@app.post("/onboarding/jenkins-job-choices")
def onboarding_jenkins_job_choices(settings: JenkinsJobChoices, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        with use_connection(settings.github_connection):
            jobs = discover_jenkins_jobs(settings.existing_ansible, settings.repository)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return {"jobs": jobs}


class PipelineCompatibilityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    ansible: ExistingSource | None = None
    pipeline: ExistingPipelinePath | None = None
    job: str | None = Field(default=None, max_length=180, pattern=JENKINS_JOB_PATH)
    patch_path: ExistingPipelinePath | None = None
    github_connection: GitHubSelection | None = None


@app.post("/onboarding/pipeline-compatibility")
def onboarding_pipeline_compatibility(settings: PipelineCompatibilityRequest, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        with use_connection(settings.github_connection):
            if settings.ansible and not settings.pipeline:
                source = settings.ansible

                def read(path):
                    content = app_file(
                        get_from_github, source.repository, str(PurePosixPath(source.directory) / path), source.commit,
                    )
                    if content is None:
                        raise ValueError(f"The pinned Ansible checkout is missing {path}.")
                    return content

                result = ansible_contract(read)
                if settings.job:
                    from infrapilot.setup_validation import DEFAULTS, jenkins_job_repositories, yaml_mapping

                    config = yaml_mapping(read(DEFAULTS))
                    if not any(item.get("name") == settings.job and item.get("infrapilot_parameters") is True
                               for item in jenkins_job_repositories(config, settings.repository)):
                        raise ValueError("Select a Jenkins job configured for this app and preview workflow.")
                    result["script_path"] = job_script_path(config, settings.job)
                if settings.patch_path:
                    if not settings.job:
                        raise ValueError("Select the Jenkins job before downloading an Ansible change.")
                    if app_file(get_from_github, settings.repository, settings.patch_path) is not None:
                        raise ValueError("That Jenkinsfile already exists on main. Choose an unused preview path.")
                    result["patch"] = ansible_job_path_patch(read, settings.job, settings.patch_path, source.directory)
            elif settings.pipeline and not settings.ansible:
                script = check_existing_pipeline(get_from_github, settings.repository, settings.pipeline)
                result = existing_pipeline_contract(script)
            else:
                raise ValueError("Select the existing Ansible source or Jenkinsfile to inspect.")
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (yaml.YAMLError, TypeError, AttributeError, KeyError) as error:
        raise HTTPException(422, "The pinned Jenkins Ansible settings could not be read.") from error
    response.headers["Cache-Control"] = "no-store"
    return result


@app.post("/onboarding/validate")
def onboarding_validate(request: OnboardingRequest, http_request: Request, response: Response,
                        target: Literal["github", "bundle"] = "github"):
    validate_onboarding_origin(http_request)
    try:
        if request.existing_pipeline_path:
            with use_connection(request.github_connection):
                checks = validate_setup(request, target)
        else:
            checks = validate_setup(request, target)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return {"target": target, "checks": checks}


@app.post("/onboarding/jenkinsfile-preview")
def onboarding_jenkinsfile_preview(settings: OnboardingRequest, request: Request):
    validate_onboarding_origin(request)
    try:
        script = render_jenkinsfile(settings)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return Response(script, media_type="text/plain", headers={"Cache-Control": "no-store"})


@app.post("/onboarding/bundle")
def onboarding_bundle(request: OnboardingRequest, http_request: Request):
    validate_onboarding_origin(http_request)
    try:
        content = bundle(request)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    return bundle_download(request, content)


class PrivateVaultBundle(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    settings: OnboardingRequest
    encrypted_vault: SecretStr = Field(min_length=1, max_length=MAX_VAULT_BASE64)


@app.post("/onboarding/private-vault-bundle")
def onboarding_private_vault_bundle(request: PrivateVaultBundle, http_request: Request):
    validate_onboarding_origin(http_request)
    try:
        encrypted = decode_uploaded_vault(request.encrypted_vault.get_secret_value())
        content = bundle(request.settings, uploaded_vault=encrypted)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return bundle_download(request.settings, content)


def bundle_download(request, content):
    filename = f"{request.name}-{request.environment}-onboarding.zip"
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
    })


@app.get("/projects")
def list_projects():
    return [
        {
            "id": key, "name": project.name, "profile": f"{project.provider}-kind",
            "profiles": [f"{project.provider}-kind"] + (["jenkins-kind"] if project.jenkins else []),
        }
        for key, project in catalog.projects().items()
    ]


@app.post("/runs", status_code=202)
def submit(
    request: PreviewRequest,
    response: Response,
    http_request: Request,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
):
    validate_browser_origin(http_request)
    if request.profile == "jenkins-eks" and (
        http_request.client is None or http_request.client.host not in {"127.0.0.1", "::1"}
    ):
        raise HTTPException(403, "Submit EKS previews from the local InfraPilot host.")
    payload = request.model_dump(exclude={"project_id"})
    if request.profile == "github-actions-kind" or (
        request.profile == "jenkins-kind" and request.project_id is not None
    ):
        if http_request.client is None or http_request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(403, "Submit catalog previews from the local InfraPilot host.")
        try:
            project = catalog.resolve(request.project_id or catalog.DEFAULT_PROJECT, profile=request.profile)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if request.repository is not None and request.repository != project["repository"]:
            raise HTTPException(422, "The repository must match the selected project.")
        if request.project_id is not None:
            payload.update(project_id=request.project_id, project=project)
        payload["repository"] = project["repository"]
    elif request.project_id is not None or request.repository is None:
        raise HTTPException(422, "Provide a repository for this workflow.")
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO runs (id, request_key, request, status)
            VALUES (%s, %s, %s, 'queued')
            ON CONFLICT (request_key) DO NOTHING
            RETURNING *
            """,
            (uuid4(), key, Jsonb(payload)),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM runs WHERE request_key = %s", (key,)
            ).fetchone()
            if row["request"] != payload:
                raise HTTPException(409, "Idempotency key already used for a different request")
    response.headers["Location"] = f"/runs/{row['id']}"
    return public_run(row)


@app.get("/runs")
def list_runs(limit: Annotated[int, Query(ge=1, le=100)] = 30):
    with connect() as conn:
        return conn.execute(
            """
            SELECT runs.id, runs.request->>'repository' AS repository,
                   runs.request->>'commit' AS commit, runs.status, runs.created_at,
                   runs.automation->>'stage' AS automation_stage,
                   deployment.status AS deployment_status, deployment.cleanup_status, deployment.end_requested_at,
                   deployment.result->>'recovery' AS recovery_status,
                   submission.status AS submission_status, submission.queue_state,
                   submission.build_result,
                   build.evidence->'decision'->'eligible' AS eligible
            FROM runs
            LEFT JOIN preview_deployments AS deployment ON deployment.run_id = runs.id
            LEFT JOIN jenkins_submissions AS submission ON submission.run_id = runs.id
            LEFT JOIN ci_evidence AS build ON build.run_id = runs.id
            ORDER BY runs.created_at DESC, runs.id DESC LIMIT %s
            """,
            (limit,),
        ).fetchall()


@app.post("/runs/{run_id}/end", status_code=202)
def end_preview(run_id: UUID, request: Request):
    validate_browser_origin(request, required=True)
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE preview_deployments
            SET end_requested_at = now(), expires_at = now(), updated_at = now()
            WHERE run_id = %s AND status = 'ready' AND cleanup_status = 'pending'
              AND COALESCE(target->>'profile', 'local') IN ('local', 'kind-ci')
              AND target->>'context' LIKE 'kind-%%'
              AND end_requested_at IS NULL AND expires_at > now()
            RETURNING end_requested_at
            """,
            (run_id,),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT end_requested_at FROM preview_deployments WHERE run_id = %s", (run_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "No deployment was found for this run.")
            if row["end_requested_at"] is None:
                raise HTTPException(409, "This run has no active local preview to end.")
    return row


@app.get("/runs/{run_id}/preview", response_class=PlainTextResponse)
def open_preview(run_id: UUID, request: Request):
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(403, "Open InfraPilot from a local browser address.", headers=NO_CACHE)
    return PlainTextResponse(
        read_preview(run_id),
        headers={**NO_CACHE, "X-Content-Type-Options": "nosniff"},
    )


@app.get("/runs/{run_id}")
def get_run(run_id: UUID):
    with connect() as conn:
        row = conn.execute(
            """
            SELECT runs.*, (
                SELECT to_jsonb(deployment) - 'run_id'
                FROM preview_deployments AS deployment WHERE deployment.run_id = runs.id
            ) AS deployment, (
                SELECT build.evidence FROM ci_evidence AS build WHERE build.run_id = runs.id
            ) AS build_evidence, (
                SELECT to_jsonb(submission) - 'run_id' FROM jenkins_submissions AS submission
                WHERE submission.run_id = runs.id
            ) AS jenkins_submission
            FROM runs WHERE id = %s
            """,
            (run_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Run not found")
    return public_run(row)


def public_run(row):
    return {key: value for key, value in row.items() if key != "request_key"}
