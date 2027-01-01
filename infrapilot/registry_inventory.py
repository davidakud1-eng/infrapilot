"""Read bounded inventory pages from the registries associated with a preview."""

import json
import os
import re
from urllib.error import URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener

from infrapilot.jenkins import RejectRedirects

PAGE_SIZE = 20
MAX_REGISTRY_RESPONSE = 512 * 1024
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
DOCKER_IMAGE = re.compile(
    rf"(?:docker\.io|index\.docker\.io)/([a-z0-9][a-z0-9_.-]*)/([a-z0-9][a-z0-9_.-]*)@({DIGEST.pattern})",
)
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
PATH_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}")


def request_json(url, token=None, query=None):
    headers = {"Accept": "application/json"}
    if token:
        if not re.fullmatch(r"[!-~]{1,8192}", token):
            raise ValueError("The configured registry read token is invalid.")
        headers["Authorization"] = f"Bearer {token}"
    if query is not None:
        headers["Content-Type"] = "text/plain"
    request = Request(url, headers=headers, data=query.encode("utf-8") if query is not None else None)
    try:
        with build_opener(RejectRedirects()).open(request, timeout=12) as response:
            data = response.read(MAX_REGISTRY_RESPONSE + 1)
    except (URLError, OSError) as error:
        raise ValueError("The registry could not be read. Check the configured endpoint and read permissions.") from error
    if len(data) > MAX_REGISTRY_RESPONSE:
        raise ValueError("The registry returned more inventory data than this view can display.")
    try:
        result = json.loads(data)
    except (UnicodeError, ValueError) as error:
        raise ValueError("The registry returned unreadable inventory data.") from error
    if not isinstance(result, dict):
        raise ValueError("The registry returned unexpected inventory data.")
    return result


def docker_inventory(run, page):
    report = (run.get("build_evidence") or {}).get("report") or {}
    deployment = run.get("deployment") or {}
    deployed = (deployment.get("target") or {}).get("image") if deployment.get("status") == "ready" else None
    image = DOCKER_IMAGE.fullmatch(deployed or report.get("image") or "")
    if not image:
        raise ValueError("This preview has no recorded Docker Hub image.")
    namespace, repository, digest = image.groups()
    scope = f"{namespace}/{repository}"
    query = urlencode({"page": page, "page_size": PAGE_SIZE})
    listing = request_json(
        f"https://hub.docker.com/v2/namespaces/{namespace}/repositories/{repository}/tags?{query}",
        os.environ.get("INFRAPILOT_DOCKER_HUB_READ_TOKEN"),
    )
    items = []
    results = listing.get("results")
    if not isinstance(results, list):
        raise ValueError("Docker Hub did not return a tag list.")
    for item in results[:PAGE_SIZE]:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or ""
        if not isinstance(name, str) or not TAG.fullmatch(name):
            continue
        candidate = item.get("digest")
        tag_digest = candidate if isinstance(candidate, str) and DIGEST.fullmatch(candidate) else None
        platforms = item.get("images")
        matching_platform = isinstance(platforms, list) and any(
            isinstance(platform, dict) and platform.get("digest") == digest for platform in platforms
        )
        match = "manifest" if tag_digest == digest else "platform" if matching_platform else None
        items.append({
            "name": name, "digest": tag_digest, "updated_at": item.get("tag_last_pushed"), "match": match,
            "url": f"https://hub.docker.com/r/{scope}/tags?{urlencode({'name': name})}",
        })
    return {"scope": scope, "page": page, "has_more": bool(listing.get("next")), "items": items,
            "image_digest": digest, "image_source": "deployed" if deployed else "reported"}


def artifactory_enabled(run):
    project = os.environ.get("INFRAPILOT_ARTIFACTORY_INVENTORY_PROJECT")
    repository = run["request"].get("repository") or ""
    return bool(project and repository.casefold() == project.casefold())


def artifactory_inventory(run, page):
    if not artifactory_enabled(run):
        raise ValueError("Configure a JFrog inventory scope for this application on the InfraPilot API host.")
    base = os.environ.get("INFRAPILOT_ARTIFACTORY_INVENTORY_URL", "").rstrip("/")
    parsed = urlsplit(base)
    repo = os.environ.get("INFRAPILOT_ARTIFACTORY_INVENTORY_REPOSITORY", "")
    prefix = os.environ.get("INFRAPILOT_ARTIFACTORY_INVENTORY_PATH", "").strip("/")
    token = os.environ.get("INFRAPILOT_ARTIFACTORY_INVENTORY_TOKEN")
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
        or any(char.isspace() for char in base) or not PATH_COMPONENT.fullmatch(repo)
        or not prefix or not all(PATH_COMPONENT.fullmatch(part) for part in prefix.split("/")) or not token
    ):
        raise ValueError("Set the HTTPS Artifactory base URL, repository, Maven path and read token on the API host.")

    criteria = {"repo": repo, "type": "file", "$or": [{"path": prefix}, {"path": {"$match": prefix + "/*"}}]}
    query = (
        f'items.find({json.dumps(criteria)}).include("repo","path","name","size","modified")'
        f'.sort({{"$desc":["modified","path","name"]}}).offset({(page - 1) * PAGE_SIZE}).limit({PAGE_SIZE + 1})'
    )
    listing = request_json(f"{base}/api/search/aql", token, query)
    results = listing.get("results")
    if not isinstance(results, list):
        raise ValueError("Artifactory did not return an artifact list.")
    items = []
    for item in results[:PAGE_SIZE]:
        if not isinstance(item, dict):
            continue
        path, name = item.get("path"), item.get("name")
        if (
            item.get("repo") != repo or not isinstance(path, str) or not isinstance(name, str)
            or (path != prefix and not path.startswith(prefix + "/"))
            or not all(PATH_COMPONENT.fullmatch(part) for part in path.split("/"))
            or not PATH_COMPONENT.fullmatch(name)
        ):
            continue
        items.append({
            "name": name, "path": path, "size": item.get("size"), "updated_at": item.get("modified"),
            "url": f"{base}/{quote(repo)}/{quote(path, safe='/')}/{quote(name)}",
        })
    return {"scope": f"{repo}/{prefix}", "page": page, "has_more": len(results) > PAGE_SIZE, "items": items}
