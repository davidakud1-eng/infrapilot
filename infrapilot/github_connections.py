"""Resolve operator-managed GitHub credentials without switching the host login."""

import json
import os
import re
import subprocess
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

ConnectionName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
GitHubLogin = Annotated[str, Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")]
DEFAULT_CONNECTION = "host"


class GitHubSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: ConnectionName
    login: GitHubLogin


class ConnectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    label: str = Field(min_length=1, max_length=80)
    login: GitHubLogin
    token_env: str | None = Field(default=None, pattern=r"^INFRAPILOT_GITHUB_TOKEN_[A-Z0-9_]+$")


github_environment: ContextVar[dict[str, str] | None] = ContextVar("github_environment", default=None)


def connection_configs():
    raw = os.environ.get("INFRAPILOT_GITHUB_CONNECTIONS", "")
    if not raw:
        return {}
    try:
        entries = json.loads(raw)
        if not isinstance(entries, dict) or not entries or DEFAULT_CONNECTION in entries:
            raise ValueError
        if any(not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name) for name in entries):
            raise ValueError
        return {name: ConnectionConfig.model_validate(entry) for name, entry in entries.items()}
    except ValueError as error:
        raise ValueError("The InfraPilot host has an invalid GitHub connection configuration.") from error


def public_connections():
    entries = connection_configs()
    if not entries:
        return [{"name": DEFAULT_CONNECTION, "label": "Active GitHub CLI connection"}]
    return [
        {"name": name, "label": config.label, "login": config.login}
        for name, config in entries.items()
    ]


def credential_environment():
    return {
        key: value for key, value in os.environ.items()
        if not key.startswith("INFRAPILOT_GITHUB_TOKEN_")
        and key not in {"INFRAPILOT_GITHUB_CONNECTIONS", "GH_TOKEN", "GITHUB_TOKEN", "GH_DEBUG"}
    } | {"GH_PROMPT_DISABLED": "1"}


def stored_token(login, env):
    args = ["gh", "auth", "token", "--hostname", "github.com", "--no-refresh"]
    if login is not None:
        args.extend(["--user", login])
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=15, env=env)
    except FileNotFoundError as error:
        raise ValueError("Install GitHub CLI on the InfraPilot host.") from error
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise ValueError("GitHub CLI could not read the configured connection. Reconnect it on the InfraPilot host.") from error
    if result.returncode:
        raise ValueError("GitHub credentials are unavailable. Reconnect the selected account on the InfraPilot host.")
    return result.stdout.strip()


@dataclass(frozen=True)
class GitHubCredential:
    expected_login: str | None
    environment: dict[str, str] = field(repr=False)


def resolve_connection(name):
    configured = connection_configs()
    environment = credential_environment()
    if name == DEFAULT_CONNECTION and not configured:
        login = None
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or stored_token(login, environment)
    elif name in configured:
        config = configured[name]
        login = config.login
        token = os.environ.get(config.token_env, "") if config.token_env else stored_token(login, environment)
    else:
        raise ValueError("The selected GitHub connection is unavailable. Choose a configured connection.")

    if not token or any(character.isspace() for character in token):
        raise ValueError("The selected GitHub credential is unavailable. Reconnect it on the InfraPilot host.")
    return GitHubCredential(login, {**environment, "GH_TOKEN": token})
