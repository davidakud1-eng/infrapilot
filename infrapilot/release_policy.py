"""Reviewed release requirements for generated Jenkins EKS previews."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ReleasePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    sonar: bool = True
    snyk: bool = True
    artifactory: bool = False
    minimum_line: int | None = Field(default=None, ge=0, le=100)
    minimum_branch: int | None = Field(default=None, ge=0, le=100)
    snyk_severity: Literal["low", "medium", "high", "critical"] = "high"
    snyk_monitor: bool = False
    trivy_timeout: int = Field(default=10, ge=1, le=30)
    trivy_ignore_file: str | None = Field(
        default=None, max_length=180, pattern=r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$",
    )
    trivy_severity: Literal["HIGH,CRITICAL", "CRITICAL"] = "HIGH,CRITICAL"
    trivy_ignore_unfixed: bool = True

    @field_validator("trivy_ignore_file")
    @classmethod
    def repository_path(cls, value):
        if value and any(part in {".", ".."} for part in value.split("/")):
            raise ValueError("Enter a Trivy ignore file path inside the application repository.")
        return value

    @property
    def required_checks(self):
        checks = ["tests", "jacoco", "image_scan"]
        checks.extend(name for name in ("sonar", "snyk", "artifactory") if getattr(self, name))
        return checks

    @property
    def fingerprint(self):
        policy = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(policy).hexdigest()


class CredentialBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    credential_id: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$", max_length=100)
    vault_variable: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=100)


class ToolBinding(CredentialBinding):
    installation: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_. -]*$", max_length=100)


class JenkinsBindings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    github: CredentialBinding = Field(default_factory=lambda: CredentialBinding(
        credential_id="github-token", vault_variable="vault_github_token",
    ))
    dockerhub: CredentialBinding = Field(default_factory=lambda: CredentialBinding(
        credential_id="dockerhub-credentials", vault_variable="vault_dockerhub_token",
    ))
    sonar: ToolBinding = Field(default_factory=lambda: ToolBinding(
        installation="DP-SonarCloud", credential_id="sonarcloud-token", vault_variable="vault_sonarcloud_token",
    ))
    snyk: ToolBinding = Field(default_factory=lambda: ToolBinding(
        installation="DP-Snyk", credential_id="snyk-token", vault_variable="vault_snyk_token",
    ))
    artifactory: CredentialBinding = Field(default_factory=lambda: CredentialBinding(
        credential_id="artifactory-token", vault_variable="vault_artifactory_token",
    ))

    def enabled(self, policy):
        return {
            name: getattr(self, name)
            for name in ("github", "dockerhub", "sonar", "snyk", "artifactory")
            if name in {"github", "dockerhub"} or getattr(policy, name)
        }

    def check_unique(self, policy):
        active = self.enabled(policy)
        ids = ["dp-jenkins-agent-ssh", "ansible-vault-password"]
        variables = ["jenkins_agent_private_key_content", "vault_ansible_vault_password"]
        for binding in active.values():
            ids.append(binding.credential_id)
            variables.append(binding.vault_variable)
        if len(ids) != len(set(ids)) or len(variables) != len(set(variables)):
            raise ValueError("Use a distinct credential ID and Vault variable for each Jenkins integration.")
