"""Build a CI artifact using the same contract as the importer."""

from infrapilot.evidence import BuildReport, REQUIRED_CHECKS


def make_report(repository, commit, build_number, image, scanned_image, results, policy=None):
    if build_number < 1:
        raise ValueError("The Jenkins build number must be positive.")

    return make_provider_report(
        repository, commit, "jenkins", str(build_number), image, scanned_image, results, policy
    )


def make_provider_report(repository, commit, provider, build_id, image, scanned_image, results, policy):
    checks = {}
    for result in results:
        name, separator, outcome = result.partition("=")
        if not separator or name not in REQUIRED_CHECKS:
            raise ValueError("Use --check NAME=OUTCOME with a required check name.")
        if name in checks:
            raise ValueError(f"Check {name} was provided more than once.")
        checks[name] = {"outcome": outcome}

    if "image_scan" in checks:
        checks["image_scan"]["image"] = scanned_image

    return BuildReport.model_validate({
        "schema_version": 1,
        "policy": policy,
        "provider": provider,
        "build_id": build_id,
        "repository": repository,
        "commit": commit,
        "image": image,
        "checks": checks,
    })
