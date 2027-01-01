import json
import subprocess
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import yaml

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg.errors import UndefinedTable
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from infrapilot import catalog, ci_inspection, preview_setups, registry_inventory, run_recovery, saved_projects
from infrapilot.ansible_sources import MissingCheckout
from infrapilot.bootstrap_vault import MAX_VAULT_BASE64, VAULT_VARIABLE, decode_uploaded_vault, pinned_inventory_vault
from infrapilot.db import connect
from infrapilot.generated_github_workflow import generated_project
from infrapilot.github_connections import ConnectionName, GitHubSelection, public_connections
from infrapilot.github_flow import EksConnection, KindConnection, ReviewedKindConnection, check_kind_connection, review_eks_connection
from infrapilot.github_eks_setup import ActionsEKSSetup, review_setup, setup_bundle
from infrapilot.github_kind_setup import (
    GitHubKindSetup, review_kind_setup as review_github_kind_setup, setup_bundle as github_kind_bundle,
)
from infrapilot.github_sources import SourceChoicesRequest, discover_sources
from infrapilot.github_onboarding import GitHubReviewRequest, app_file, check_existing_pipeline, get_from_github, read_release_settings, review, use_connection
from infrapilot.github_publish import ConfirmedPublish, PublishRequest, prepare, publish
from infrapilot.jenkins import list_jenkins_jobs
from infrapilot.jenkins_kind_setup import JenkinsKindSetup, review_kind_setup, setup_bundle as jenkins_kind_bundle
from infrapilot.jenkins_eks import (
    ExistingJenkinsConnection, ExistingPlatform, configure_existing_platform, list_eks_contexts, review_existing_platform,
)
from infrapilot.onboarding import (
    AWS_REGION, AWS_ZONE, GITHUB_REPOSITORY, JENKINS_JOB_PATH, SLUG, ExistingAnsible, ExistingSource, ExistingPipelinePath, GitHubVault, OnboardingRequest, VaultFilePath, bundle, render_jenkinsfile, validate_aws_zones,
)
from infrapilot.onboarding_aws import (
    AWS_PROFILE_NAME, STATE_BUCKET_NAME, ami_options, aws_profiles, enabled_regions,
    instance_type_options, regional_options, state_bucket_choices, verify_state_bucket,
)
from infrapilot.jenkins_compatibility import ansible_contract, ansible_job_path_patch, existing_pipeline_contract, job_script_path
from infrapilot.preview_access import NO_CACHE, read_preview
from infrapilot.separate_eks import AttachedEKS
from infrapilot.setup_validation import discover_jenkins_jobs, inspect_playbook_jenkins, validate_setup
from infrapilot.terraform_discovery import TerraformDiscoveryRequest, discover_terraform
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


@app.get("/", include_in_schema=False)
def workspace_home():
    return RedirectResponse("/workspace/projects")


@app.get("/workspace/projects", include_in_schema=False)
def workspace_projects():
    return FileResponse(DASHBOARD / "projects.html", media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(DASHBOARD / "index.html", media_type="text/html")


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository: str | None = Field(
        default=None, max_length=180, pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$"
    )
    project_id: str | None = Field(default=None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    setup_id: Annotated[UUID, Field(strict=False)] | None = None
    generated_workflow: bool = False
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    profile: Literal["local-preview", "jenkins-kind", "jenkins-kind-connected", "github-actions-kind", "github-actions-eks", "jenkins-eks"] = "local-preview"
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


@app.post("/onboarding/check-existing-platform")
def check_existing_platform(platform: ExistingPlatform, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        result = configure_existing_platform(platform)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, subprocess.SubprocessError) as error:
        raise HTTPException(422, "Could not verify the Kubernetes namespace on the InfraPilot host.") from error
    response.headers["Cache-Control"] = "no-store"
    return platform.model_copy(update={
        "jenkins_url": result["jenkins_url"], "namespace_uid": result["namespace_uid"],
    })


@app.post("/onboarding/existing-eks-contexts")
def onboarding_eks_contexts(request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        return list_eks_contexts()
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/onboarding/existing-jenkins-jobs")
def onboarding_jenkins_jobs(request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        return list_jenkins_jobs()
    except json.JSONDecodeError as error:
        raise HTTPException(422, "The configured Jenkins controller returned invalid job metadata.") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/onboarding/review-existing-jenkins-eks")
def onboarding_review_existing_jenkins_eks(platform: ExistingPlatform, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    return review_existing_platform(platform)


@app.post("/onboarding/review-existing-jenkins-kind")
def onboarding_review_existing_jenkins_kind(platform: ExistingJenkinsConnection, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    return review_existing_platform(platform)


@app.post("/onboarding/review-existing-github-actions-eks")
def onboarding_review_existing_github_eks(platform: EksConnection, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    return review_eks_connection(platform)


@app.post("/onboarding/check-github-actions-kind")
def onboarding_check_github_actions_kind(connection: KindConnection, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        result = check_kind_connection(connection)
        reviewed = ReviewedKindConnection.model_validate({
            key: result[key] for key in ReviewedKindConnection.model_fields if key in result
        })
        return {**result, "connection": reviewed}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, subprocess.SubprocessError) as error:
        raise HTTPException(422, "Could not verify kind on the InfraPilot host. Check kubectl and the local cluster.") from error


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


@app.post("/onboarding/terraform-discovery")
def onboarding_terraform_discovery(settings: TerraformDiscoveryRequest, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        with use_connection(settings.github_connection):
            return discover_terraform(settings.existing_terraform)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/onboarding/check-attached-eks")
def onboarding_check_attached_eks(settings: AttachedEKS, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        settings.verify_target()
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, subprocess.SubprocessError) as error:
        raise HTTPException(422, "Could not verify the selected namespace from the InfraPilot host.") from error
    return {"status": "passed"}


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
    existing_ansible: ExistingAnsible
    github_connection: GitHubSelection | None = None


@app.post("/onboarding/jenkins-job-choices")
def onboarding_jenkins_job_choices(settings: JenkinsJobChoices, request: Request, response: Response):
    validate_onboarding_origin(request)
    try:
        with use_connection(settings.github_connection):
            if settings.existing_ansible.playbook is not None:
                result = inspect_playbook_jenkins(settings.existing_ansible, settings.repository)
            else:
                result = {"jobs": discover_jenkins_jobs(settings.existing_ansible, settings.repository)}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return result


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
        if request.existing_pipeline_path or (request.existing_pair and request.github_connection):
            with use_connection(request.github_connection):
                checks = validate_setup(request, target)
        else:
            checks = validate_setup(request, target)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return {"target": target, "checks": checks}


@app.post("/onboarding/review-github-kind-setup")
def onboarding_review_github_kind_setup(settings: GitHubKindSetup, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        _, workflow = review_github_kind_setup(settings)
        return {"workflow": workflow}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/onboarding/github-kind-bundle")
def onboarding_github_kind_bundle(settings: GitHubKindSetup, request: Request):
    validate_onboarding_origin(request)
    try:
        content = github_kind_bundle(settings)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{settings.cluster_name}-github-actions-kind.zip"',
        "Cache-Control": "no-store",
    })


@app.post("/onboarding/review-jenkins-kind-setup")
def onboarding_review_jenkins_kind_setup(settings: JenkinsKindSetup, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        return review_kind_setup(settings)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/onboarding/jenkins-kind-bundle")
def onboarding_jenkins_kind_bundle(settings: JenkinsKindSetup, request: Request):
    validate_onboarding_origin(request)
    try:
        content = jenkins_kind_bundle(settings)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{settings.cluster_name}-jenkins-kind.zip"',
        "Cache-Control": "no-store",
    })


@app.post("/onboarding/review-github-eks-setup")
def onboarding_review_github_eks_setup(settings: ActionsEKSSetup, request: Request, response: Response):
    validate_onboarding_origin(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        _, workflow = review_setup(settings)
        return {"workflow": workflow, "cluster": settings.cluster, "namespace": settings.namespace}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/onboarding/github-eks-bundle")
def onboarding_github_eks_bundle(settings: ActionsEKSSetup, request: Request):
    validate_onboarding_origin(request)
    try:
        content = setup_bundle(settings)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{settings.cluster.cluster_name}-github-eks.zip"',
        "Cache-Control": "no-store",
    })


@app.post("/onboarding/jenkinsfile-preview")
def onboarding_jenkinsfile_preview(settings: OnboardingRequest, request: Request):
    validate_onboarding_origin(request)
    try:
        if settings.existing_pair:
            raise ValueError("The existing pair uses the selected Jenkins job.")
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
    entries = []
    for key, project in catalog.projects().items():
        repository = project.repository
        if repository == "@workflow":
            try:
                repository = catalog.resolve(key)["repository"]
            except ValueError:
                repository = None
        entries.append({
            "id": key, "name": project.name, "repository": repository,
            "profile": f"{project.provider}-kind",
            "profiles": [f"{project.provider}-kind", f"{project.provider}-eks"] + (["jenkins-kind"] if project.jenkins else []),
        })
    return entries


@app.post("/runs", status_code=202)
def submit(
    request: PreviewRequest,
    response: Response,
    http_request: Request,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
):
    validate_browser_origin(http_request)
    setup_id = request.setup_id
    if setup_id is not None:
        if http_request.client is None or http_request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(403, "Submit setup-bound previews from the local InfraPilot host.")
        if request.model_fields_set & {"repository", "profile", "project_id", "generated_workflow"}:
            raise HTTPException(422, "The registered setup supplies the repository and workflow.")
        setup = preview_setups.find(setup_id)
        if setup is None:
            raise HTTPException(404, "Preview setup not found.")
        generated = setup["generated_workflow"]
        request = request.model_copy(update={
            "repository": setup["repository"], "profile": setup["profile"], "generated_workflow": generated,
            "project_id": None if generated else setup["project_id"],
            "expires_in_hours": request.expires_in_hours if "expires_in_hours" in request.model_fields_set
            else setup["expires_in_hours"],
        })
    if request.profile in {"jenkins-eks", "github-actions-eks", "jenkins-kind-connected"} and (
        http_request.client is None or http_request.client.host not in {"127.0.0.1", "::1"}
    ):
        raise HTTPException(403, "Submit connected previews from the local InfraPilot host.")
    payload = request.model_dump(exclude={"project_id", "generated_workflow", "setup_id"})
    if request.generated_workflow:
        if request.profile not in {"github-actions-eks", "github-actions-kind"} or not request.repository or request.project_id:
            raise HTTPException(422, "Choose a GitHub Actions preview and provide the repository for a generated workflow.")
        try:
            project_id, project = generated_project(request.repository)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        payload.update(repository=project["repository"], project_id=project_id, project=project)
        if request.profile == "github-actions-kind":
            payload["generated_workflow"] = True
    elif request.profile in {"github-actions-kind", "github-actions-eks"} or (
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
        if request.project_id is not None or request.profile == "github-actions-eks":
            payload.update(project_id=request.project_id or catalog.DEFAULT_PROJECT, project=project)
        payload["repository"] = project["repository"]
    elif request.project_id is not None or request.repository is None:
        raise HTTPException(422, "Provide a repository for this workflow.")
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO runs (id, request_key, request, status, setup_id)
            VALUES (%s, %s, %s, 'queued', %s)
            ON CONFLICT (request_key) DO NOTHING
            RETURNING *
            """,
            (uuid4(), key, Jsonb(payload), setup_id),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM runs WHERE request_key = %s", (key,)
            ).fetchone()
            if row["request"] != payload or row.get("setup_id") != setup_id:
                raise HTTPException(409, "Idempotency key already used for a different request")
    response.headers["Location"] = f"/runs/{row['id']}"
    return public_run(row)


# Scope by the repository and, for catalog apps sharing a repository, the catalog ID.
# Older default-app GitHub runs predate the explicit catalog field.
RUN_HISTORY_SCOPE = """
    (%s::text IS NULL OR lower(runs.request->>'repository') = lower(%s))
    AND (%s::text IS NULL OR runs.request->>'project_id' = %s
         OR (%s = %s AND runs.request->>'project_id' IS NULL
             AND runs.request->>'profile' = 'github-actions-kind'))
    AND (%s::uuid IS NULL OR runs.setup_id = %s)
"""
HistoryRepository = Annotated[str | None, Query(max_length=180, pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$")]
HistoryProject = Annotated[str | None, Query(max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]


def history_parameters(repository, project_id, setup_id=None):
    return repository, repository, project_id, project_id, project_id, catalog.DEFAULT_PROJECT, setup_id, setup_id


@app.get("/runs")
def list_runs(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    repository: HistoryRepository = None,
    project_id: HistoryProject = None,
    setup_id: UUID | None = None,
):
    with connect() as conn:
        return conn.execute(
            f"""
            SELECT runs.id, runs.setup_id, setup.name AS setup_name, runs.request->>'repository' AS repository,
                   runs.request->>'commit' AS commit, runs.status, runs.created_at,
                   runs.automation->>'stage' AS automation_stage,
                   deployment.status AS deployment_status, deployment.cleanup_status, deployment.end_requested_at,
                   deployment.expires_at, build.recorded_at AS build_evidence_recorded_at,
                   deployment.result->>'recovery' AS recovery_status,
                   submission.status AS submission_status, submission.queue_state,
                   submission.build_result,
                   build.evidence->'decision'->'eligible' AS eligible
            FROM runs
            LEFT JOIN preview_deployments AS deployment ON deployment.run_id = runs.id
            LEFT JOIN jenkins_submissions AS submission ON submission.run_id = runs.id
            LEFT JOIN ci_evidence AS build ON build.run_id = runs.id
            LEFT JOIN preview_setups AS setup ON setup.id = runs.setup_id
            WHERE {RUN_HISTORY_SCOPE}
            ORDER BY runs.created_at DESC, runs.id DESC LIMIT %s
            """,
            (*history_parameters(repository, project_id, setup_id), limit),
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
def get_run(
    run_id: UUID, repository: HistoryRepository = None, project_id: HistoryProject = None,
    setup_id: UUID | None = None,
):
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT runs.*, (
                SELECT jsonb_build_object(
                    'id', setup.id, 'name', setup.name, 'context', setup.target->>'context',
                    'namespace', setup.target->>'namespace', 'eks_cluster_arn', setup.target->>'eks_cluster_arn',
                    'jenkins_job', setup.target->>'jenkins_job', 'workflow_repository', setup.target->>'repository'
                ) FROM preview_setups AS setup WHERE setup.id = runs.setup_id
            ) AS setup, (
                SELECT to_jsonb(deployment) - 'run_id'
                FROM preview_deployments AS deployment WHERE deployment.run_id = runs.id
            ) AS deployment, build.evidence AS build_evidence,
            build.recorded_at AS build_evidence_recorded_at, (
                SELECT to_jsonb(submission) - 'run_id' FROM jenkins_submissions AS submission
                WHERE submission.run_id = runs.id
            ) AS jenkins_submission
            FROM runs LEFT JOIN ci_evidence AS build ON build.run_id = runs.id
            WHERE runs.id = %s AND {RUN_HISTORY_SCOPE}
            """,
            (run_id, *history_parameters(repository, project_id, setup_id)),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Run not found")
    result = public_run(row)
    result["artifactory_inventory"] = registry_inventory.artifactory_enabled(row)
    return result


def public_run(row):
    return {key: value for key, value in row.items() if key != "request_key"}


def validate_preview_dashboard(request: Request):
    validate_browser_origin(request, required=True)
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "Open Preview runs from the local InfraPilot host.", headers=NO_CACHE)


@app.post("/runs/{run_id}/inspect-ci")
def inspect_ci(run_id: UUID, request: Request, response: Response, action: Literal["artifacts", "log"]):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    run = get_run(run_id)
    try:
        if action == "artifacts":
            return {"artifacts": ci_inspection.ci_artifacts(run)}
        return ci_inspection.analyze_ci_log(run)
    except ValueError as error:
        raise HTTPException(422, str(error), headers=NO_CACHE) from error


@app.post("/runs/{run_id}/registry-inventory")
def inventory_page(
    run_id: UUID, request: Request, response: Response, registry: Literal["dockerhub", "artifactory"],
    page: Annotated[int, Query(ge=1, le=100)] = 1,
):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    run = get_run(run_id)
    try:
        if registry == "dockerhub":
            return registry_inventory.docker_inventory(run, page)
        return registry_inventory.artifactory_inventory(run, page)
    except ValueError as error:
        raise HTTPException(422, str(error), headers=NO_CACHE) from error


@app.post("/runs/{run_id}/retry-report", status_code=202)
def resume_report(run_id: UUID, request: Request, response: Response):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    if not run_recovery.retry_report(run_id):
        raise HTTPException(409, "This run is no longer waiting for a manual report retry.", headers=NO_CACHE)
    return {"id": run_id, "status": "retrying_report"}


@app.post("/saved-preview-projects/list")
def list_saved_preview_projects(request: Request, response: Response):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    try:
        return saved_projects.listing()
    except UndefinedTable as error:
        raise HTTPException(503, "Run infrapilot init-db to enable saved preview projects.", headers=NO_CACHE) from error


@app.post("/runs/{run_id}/save-project")
def save_preview_project(run_id: UUID, request: Request, response: Response):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    try:
        return saved_projects.save(get_run(run_id))
    except ValueError as error:
        raise HTTPException(422, str(error), headers=NO_CACHE) from error
    except UndefinedTable as error:
        raise HTTPException(503, "Run infrapilot init-db to enable saved preview projects.", headers=NO_CACHE) from error


@app.delete("/saved-preview-projects/{saved_id}", status_code=204)
def remove_saved_preview_project(saved_id: UUID, request: Request, response: Response):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    if not saved_projects.remove(saved_id):
        raise HTTPException(404, "Saved project not found.", headers=NO_CACHE)


@app.post("/preview-setups/list")
def list_preview_setups(request: Request, response: Response):
    validate_preview_dashboard(request)
    response.headers.update(NO_CACHE)
    try:
        return [preview_setups.public_setup(setup) for setup in preview_setups.listing()]
    except UndefinedTable as error:
        raise HTTPException(503, "Run infrapilot init-db to enable registered preview setups.", headers=NO_CACHE) from error
