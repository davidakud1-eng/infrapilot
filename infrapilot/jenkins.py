"""Read an archived build report from an explicitly configured Jenkins job."""

import base64
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from infrapilot.evidence import BuildReport

ARTIFACT = "infrapilot-build-report.json"
MAX_RESPONSE = 65_536


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None



class BuildIncomplete(ValueError):
    """Jenkins still reports the build as active."""


class BuildUnsuccessful(ValueError):
    def __init__(self, result):
        super().__init__("Jenkins build must be complete with result SUCCESS.")
        self.result = result

def jenkins_settings(job=None):
    base = os.environ.get("INFRAPILOT_JENKINS_URL", "").rstrip("/")
    if job is None:
        job = os.environ.get("INFRAPILOT_JENKINS_JOB", "")
    user = os.environ.get("INFRAPILOT_JENKINS_USER", "")
    token = os.environ.get("INFRAPILOT_JENKINS_TOKEN", "")
    parsed = urlsplit(base)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
        or parsed.query or parsed.fragment or any(char.isspace() for char in base)
    ):
        raise ValueError("Configure an HTTPS Jenkins URL without embedded credentials.")
    segments = job.split("/")
    if any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. -]*", name) for name in segments):
        raise ValueError("Configure a Jenkins job path such as team/payments-build.")
    if not user or ":" in user or not token:
        raise ValueError("Configure the Jenkins user and API token.")

    path = "".join(f"/job/{quote(name, safe='')}" for name in segments)
    auth = base64.b64encode(f"{user}:{token}".encode()).decode("ascii")
    return base, f"{base}{path}", auth


def fetch_build_report(build_number, *, settings=None):
    if not 1 <= build_number <= 2_147_483_647:
        raise ValueError("Enter a positive Jenkins build number.")

    _, job_url, auth = settings or jenkins_settings()
    build_url = f"{job_url}/{build_number}/"
    opener = build_opener(RejectRedirects())
    metadata = json.loads(get(
        opener,
        build_url + "api/json?tree=number,building,result,artifacts%5BrelativePath%5D",
        auth,
    ))
    if not isinstance(metadata, dict) or metadata.get("number") != build_number:
        raise ValueError("Jenkins returned unexpected build metadata.")
    if metadata.get("building") is True:
        raise BuildIncomplete("Jenkins build is still running.")
    if metadata.get("building") is not False or not isinstance(metadata.get("result"), str):
        raise ValueError("Jenkins returned incomplete build metadata.")
    if metadata["result"] != "SUCCESS":
        raise BuildUnsuccessful(metadata["result"])
    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, list) or not any(
        isinstance(item, dict) and item.get("relativePath") == ARTIFACT for item in artifacts
    ):
        raise ValueError(f"The Jenkins build did not archive {ARTIFACT}.")

    report = BuildReport.model_validate_json(get(opener, build_url + "artifact/" + ARTIFACT, auth))
    if report.provider != "jenkins" or report.build_id != str(build_number):
        raise ValueError("The report provider or build ID does not match the Jenkins build.")
    return report, {"source": "jenkins-api", "build_url": build_url}


def get(opener, url, auth):
    request = Request(url, headers={"Authorization": f"Basic {auth}", "Accept": "application/json"})
    try:
        with opener.open(request, timeout=15) as response:
            data = response.read(MAX_RESPONSE + 1)
    except HTTPError as error:
        raise ValueError(f"Jenkins returned HTTP {error.code}.") from error
    except (URLError, TimeoutError, OSError) as error:
        raise ValueError("Could not read the configured Jenkins endpoint.") from error
    if len(data) > MAX_RESPONSE:
        raise ValueError("Jenkins response exceeds 64 KiB.")
    return data



def enqueue_build(base, job_url, auth, run_id, commit):
    endpoint = job_url + "/buildWithParameters"
    body = urlencode({"GIT_COMMIT": commit, "INFRAPILOT_RUN_ID": str(run_id)}).encode("ascii")
    request = Request(
        endpoint, data=body, method="POST",
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    try:
        with build_opener(RejectRedirects()).open(request, timeout=15) as response:
            location = response.headers.get("Location")
            if response.status != 201 or not location:
                raise ValueError("Jenkins did not return a usable queue receipt.")
    except HTTPError as error:
        raise ValueError(f"Jenkins returned HTTP {error.code}; review the submission.") from error
    except (URLError, TimeoutError, OSError) as error:
        raise ValueError("Jenkins queue response was unavailable; review the submission.") from error

    resolved = urlsplit(urljoin(endpoint, location))
    controller = urlsplit(base)
    queue = re.fullmatch(re.escape(controller.path) + r"/queue/item/([1-9][0-9]*)/?", resolved.path)
    if (
        (resolved.scheme, resolved.netloc) != (controller.scheme, controller.netloc)
        or resolved.query or resolved.fragment or queue is None
    ):
        raise ValueError("Jenkins returned an unexpected queue URL; review the submission.")
    return f"{base}/queue/item/{queue[1]}/"


def read_queue_item(base, job_url, auth, queue_url):
    match = re.fullmatch(re.escape(base) + r"/queue/item/([1-9][0-9]*)/", queue_url)
    if not match:
        raise ValueError("The queue receipt does not match the configured Jenkins endpoint.")
    metadata = json.loads(get(
        build_opener(RejectRedirects()),
        queue_url + "api/json?tree=id,cancelled,executable%5Bnumber,url%5D",
        auth,
    ))
    if not isinstance(metadata, dict) or metadata.get("id") != int(match[1]):
        raise ValueError("Jenkins returned a different queue item.")
    if metadata.get("cancelled") is True:
        return "cancelled", None
    executable = metadata.get("executable")
    if executable is None:
        return "waiting", None
    number = executable.get("number") if isinstance(executable, dict) else None
    if (
        type(number) is not int or not 1 <= number <= 2_147_483_647
        or executable.get("url") != f"{job_url}/{number}/"
    ):
        raise ValueError("The assigned build does not match the configured Jenkins job.")
    return "assigned", number
