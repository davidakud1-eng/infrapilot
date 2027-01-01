"""Persist the verified destination that owns a queue of preview runs."""

import re
from uuid import uuid4

from psycopg.errors import UndefinedTable
from psycopg.types.json import Jsonb

from infrapilot import catalog
from infrapilot.db import connect
from infrapilot.generated_github_workflow import generated_project

# This is an allowlist of worker settings that affect build or deployment routing.
TARGET_FIELDS = (
    "context", "namespace", "namespace_uid", "eks_cluster_arn", "image_repository",
    "repository", "workflow_sha", "workflow_mode", "image_pull_secret", "project_id",
    "jenkins_url", "jenkins_job", "jenkins_repository", "preview_job_name", "release_policy",
)


def worker_configuration(context, namespace, image_repository, *, github=None, eks=None, jenkins=None):
    configuration = {"context": context, "namespace": namespace, "image_repository": image_repository}
    if github is not None:
        profile = "github-actions-eks" if eks is not None else "github-actions-kind"
        configuration.update(github)
    elif jenkins is not None:
        profile = "jenkins-kind-connected"
        configuration.update(jenkins)
    else:
        profile = "jenkins-eks" if eks is not None else "jenkins-kind"
    if eks is not None:
        configuration.update(eks)
    return profile, configuration


def target_for(config):
    return {key: config[key] for key in TARGET_FIELDS if key in config}


def registration(name, profile, config, lifetime):
    name = name.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}", name):
        raise ValueError("Enter a setup name of up to 64 letters, numbers, spaces, dots, dashes or underscores.")
    if not 1 <= lifetime <= 24:
        raise ValueError("Choose a preview lifetime from 1 to 24 hours.")
    if not config.get("namespace_uid"):
        raise ValueError("Register a setup using verified worker connection settings with a namespace identity.")

    project_id = None
    generated = config.get("workflow_mode") == "generated"
    if profile.startswith("github-actions-"):
        project_id = config.get("project_id")
        workflow_repo = config.get("repository")
        if not project_id or not workflow_repo or not config.get("workflow_sha"):
            raise ValueError("Register GitHub Actions using a reviewed connection file for one application.")
        if generated:
            expected_id, project = generated_project(workflow_repo)
            if expected_id != project_id:
                raise ValueError("The generated workflow does not match this setup's application.")
        else:
            project = catalog.resolve(project_id, workflow_repo, profile=profile)
        repository = project["repository"]
    elif profile in {"jenkins-eks", "jenkins-kind-connected"}:
        repository = config.get("jenkins_repository")
        if not repository or not config.get("jenkins_job"):
            raise ValueError("Register Jenkins using a worker configuration that identifies one app and job.")
    else:
        raise ValueError("Use a connected Jenkins worker to register this app's preview setup.")
    return {
        "name": name, "profile": profile, "repository": repository, "project_id": project_id,
        "generated_workflow": generated, "target": target_for(config), "expires_in_hours": lifetime,
    }


def register(name, profile, config, lifetime):
    setup = registration(name, profile, config, lifetime)
    try:
        with connect() as conn:
            row = insert_setup(conn, setup)
    except UndefinedTable as error:
        raise ValueError("Run infrapilot init-db before registering a preview setup.") from error
    if row is None:
        raise ValueError("A setup with this name already points at a different configuration. Register a new setup name.")
    return row


def insert_setup(conn, setup):
    return conn.execute(
        """
        INSERT INTO preview_setups (id, name, repository, profile, target, project_id, generated_workflow, expires_in_hours)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (repository, profile, lower(name)) DO UPDATE
        SET expires_in_hours = EXCLUDED.expires_in_hours
        WHERE preview_setups.target = EXCLUDED.target
          AND preview_setups.project_id IS NOT DISTINCT FROM EXCLUDED.project_id
          AND preview_setups.generated_workflow = EXCLUDED.generated_workflow
        RETURNING *
        """,
        (uuid4(), setup["name"], setup["repository"], setup["profile"], Jsonb(setup["target"]),
         setup["project_id"], setup["generated_workflow"], setup["expires_in_hours"]),
    ).fetchone()


def listing():
    with connect() as conn:
        return conn.execute("SELECT * FROM preview_setups ORDER BY repository, lower(name), id").fetchall()


def find(setup_id):
    with connect() as conn:
        return conn.execute("SELECT * FROM preview_setups WHERE id = %s", (setup_id,)).fetchone()


def public_setup(row):
    target = row["target"]
    return {
        key: row[key] for key in ("id", "name", "repository", "profile", "expires_in_hours")
    } | {key: target[key] for key in ("context", "namespace", "eks_cluster_arn", "jenkins_job")
         if key in target} | {"workflow_repository": target.get("repository")}


def verify_worker(setup, profile, config):
    if setup["profile"] != profile or setup["target"] != target_for(config):
        raise ValueError("This worker's configuration differs from the registered preview setup.")
