"""Inspect EKS declarations in the selected GitHub Terraform source."""

import json
import posixpath
import re
from collections import defaultdict

import hcl2
from lark.exceptions import LarkError
from pydantic import BaseModel, ConfigDict

from infrapilot.github_connections import GitHubSelection
from infrapilot.github_onboarding import app_file, get_from_github
from infrapilot.github_sources import SourceChoicesRequest, repository_tree
from infrapilot.onboarding import PIPELINE_FILE, ExistingSource
from infrapilot.setup_validation import check_terraform

MAX_FILES = 30
REGISTRY_EKS = {"terraform-aws-modules/eks/aws", "registry.terraform.io/terraform-aws-modules/eks/aws"}


class TerraformDiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    existing_terraform: ExistingSource
    github_connection: GitHubSelection


def named_blocks(document, block_type):
    """Yield labeled declarations from Terraform HCL or its JSON equivalent."""
    blocks = document.get(block_type, [])
    if isinstance(blocks, dict):
        blocks = [blocks]
    if isinstance(blocks, list):
        for block in blocks:
            if isinstance(block, dict):
                yield from block.items()


def discover_terraform(source, get=get_from_github):
    request = SourceChoicesRequest(action="paths", component="terraform", repository=source.repository, commit=source.commit)
    files_by_directory = defaultdict(list)
    for path in sorted(repository_tree(request, get)):
        if path.endswith((".tf", ".tf.json")) and len(path) <= 360 and re.fullmatch(PIPELINE_FILE, path):
            files_by_directory[posixpath.dirname(path) or "."].append(path)

    pending = [(source.directory, ())]
    visited = set()
    evidence = []
    root_files = {}
    root_outputs = set()
    reasons = set()
    file_count = 0
    while pending:
        directory, ancestors = pending.pop()
        if directory in ancestors:
            reasons.add("A local module source forms a cycle.")
            continue
        if directory in visited:
            continue
        visited.add(directory)
        paths = files_by_directory.get(directory, [])
        if not paths:
            reasons.add("No Terraform files were available in one of the selected module directories.")
        for path in paths:
            if file_count >= MAX_FILES:
                reasons.add(f"The source check reads up to {MAX_FILES} Terraform files.")
                break
            file_count += 1
            try:
                content = app_file(get, source.repository, path, source.commit)
                if content is None:
                    raise ValueError("Missing configuration file.")
                document = json.loads(content) if path.endswith(".tf.json") else hcl2.loads(content)
                if not isinstance(document, dict):
                    raise ValueError("Expected a Terraform document.")
            except (ValueError, LarkError):
                reasons.add("Some Terraform files could not be read or parsed.")
                continue

            if directory == source.directory:
                if posixpath.basename(path) in {"outputs.tf", "variables.tf"}:
                    root_files[posixpath.basename(path)] = content
                for name, body in named_blocks(document, "output"):
                    if isinstance(body, dict) and body.get("sensitive", False) is False:
                        root_outputs.add(name)
            for block_type, kind in (("resource", "cluster"), ("data", "lookup")):
                for name, block in named_blocks(document, block_type):
                    if name == "aws_eks_cluster" and isinstance(block, dict):
                        prefix = "data." if block_type == "data" else ""
                        for label in block:
                            evidence.append({"kind": kind, "path": path, "address": f"{prefix}{name}.{label}"})
                    if block_type == "data" and name == "terraform_remote_state":
                        reasons.add("Outputs from external Terraform state were not inspected.")
            for label, block in named_blocks(document, "module"):
                location = block.get("source") if isinstance(block, dict) else None
                if isinstance(location, str) and location in REGISTRY_EKS:
                    evidence.append({"kind": "module", "path": path, "address": f"module.{label}"})
                elif isinstance(location, str) and location.startswith(("./", "../")):
                    target = posixpath.normpath(posixpath.join(directory, location))
                    if target == ".." or target.startswith("../"):
                        reasons.add("A local module points outside the selected repository.")
                    else:
                        pending.append((target, (*ancestors, directory)))
                else:
                    reasons.add("Other remote or unresolved modules were not inspected.")
        if file_count >= MAX_FILES and pending:
            reasons.add(f"The source check reads up to {MAX_FILES} Terraform files.")
            break

    kinds = {item["kind"] for item in evidence}
    if kinds & {"cluster", "module"}:
        status = "configured"
    elif "lookup" in kinds:
        status = "referenced"
    else:
        status = "inconclusive" if reasons else "not_detected"

    return {
        "status": status, "evidence": evidence[:12], "notes": sorted(reasons),
        "outputs": sorted(root_outputs)[:100],
        "handoff": handoff_details(root_files, require_eks=True),
        "host_handoff": handoff_details(root_files, require_eks=False),
    }


def handoff_details(files, *, require_eks):
    try:
        check_terraform(files.__getitem__, require_eks=require_eks)
    except KeyError as error:
        return {"status": "review", "detail": f"Could not read {error.args[0]} for the current bootstrap handoff."}
    except (ValueError, LarkError, TypeError, AttributeError) as error:
        detail = str(error) if type(error) is ValueError else "The current bootstrap handoff could not be verified."
        return {"status": "review", "detail": detail}
    description = "The expected output and EKS switch" if require_eks else "The expected host output and EKS switch"
    return {"status": "found", "detail": f"{description} are declared. Verify the handoff in Review."}
