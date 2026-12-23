"""Read-only AWS choices for generated platform onboarding."""

import json
import re
import subprocess


AWS_PROFILE_NAME = r"^[A-Za-z0-9_][A-Za-z0-9_.@+=,-]{0,127}$"
AWS_ACCOUNT_ID = r"^[0-9]{12}$"
STATE_BUCKET_NAME = r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$"


def aws_output(*args, timeout=20, profile=None):
    command = ["aws", *args, "--no-cli-pager", "--no-cli-auto-prompt"]
    if profile is not None:
        command += ["--profile", profile]
    operation = args[1]
    try:
        result = subprocess.run(
            command,
            capture_output=True, text=True, errors="replace", check=True, timeout=timeout,
        )
        return result.stdout
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"AWS {operation} timed out. Refresh to retry.") from error
    except subprocess.CalledProcessError as error:
        code = re.search(r"An error occurred \(([A-Za-z0-9._-]{1,64})\) when calling", error.stderr or "")
        reason = f" reported {code[1]}" if code else f" exited with code {error.returncode}"
        raise ValueError(f"AWS {operation}{reason}. Check the AWS CLI profile and read permissions.") from error
    except OSError as error:
        raise ValueError("Could not start the AWS CLI on the InfraPilot host.") from error


def aws_json(*args, timeout=20, profile=None):
    output = aws_output(*args, "--output", "json", timeout=timeout, profile=profile)
    try:
        return json.loads(output)
    except ValueError as error:
        raise ValueError(f"AWS {args[1]} did not return usable JSON.") from error


def aws_profiles():
    return sorted({
        line.strip() for line in aws_output("configure", "list-profiles").splitlines()
        if re.fullmatch(AWS_PROFILE_NAME, line.strip())
    })


def aws_identity(profile=None):
    identity = aws_json("sts", "get-caller-identity", profile=profile)
    if not isinstance(identity, dict):
        raise ValueError("AWS did not return identity metadata for this connection.")
    account, arn = identity.get("Account"), identity.get("Arn")
    if not isinstance(account, str) or not re.fullmatch(AWS_ACCOUNT_ID, account):
        raise ValueError("AWS did not return the account for this connection.")
    if not isinstance(arn, str) or not arn.startswith("arn:aws:"):
        raise ValueError("Use an AWS profile in the standard commercial partition for this template.")
    return {"account": account, "arn": arn}


def enabled_regions(profile=None):
    identity = aws_identity(profile)
    regions = aws_json("ec2", "describe-regions", profile=profile)["Regions"]
    return {**identity, "regions": sorted(item["RegionName"] for item in regions)}


def state_bucket_choices(region, profile=None):
    identity = aws_identity(profile)
    result = aws_json(
        "s3api", "list-buckets", "--bucket-region", region, "--region", region,
        "--page-size", "1000", profile=profile,
    )
    buckets = sorted({
        bucket["Name"] for bucket in result.get("Buckets", [])
        if bucket.get("BucketRegion") == region and re.fullmatch(STATE_BUCKET_NAME, bucket.get("Name", ""))
    })
    return {**identity, "region": region, "buckets": buckets}


def verify_state_bucket(bucket, region, profile=None):
    identity = aws_identity(profile)
    result = aws_json(
        "s3api", "head-bucket", "--bucket", bucket, "--region", region,
        "--expected-bucket-owner", identity["account"], profile=profile,
    )
    actual_region = result.get("BucketRegion")
    if actual_region != region:
        if not actual_region:
            raise ValueError("AWS CLI did not report the bucket region. Update AWS CLI and retry the bucket check.")
        raise ValueError(f"The bucket is in {actual_region}. Choose a bucket in {region}.")
    try:
        versioning = aws_json(
            "s3api", "get-bucket-versioning", "--bucket", bucket, "--region", region,
            "--expected-bucket-owner", identity["account"], profile=profile, timeout=10,
        ).get("Status")
    except ValueError:
        versioning = "unavailable"
    return {**identity, "bucket": bucket, "region": region, "versioning": versioning or "not_enabled"}


def regional_options(region, profile=None):
    zones = aws_json(
        "ec2", "describe-availability-zones", "--region", region,
        "--filters", "Name=zone-type,Values=availability-zone", "Name=state,Values=available", profile=profile,
    )["AvailabilityZones"]
    result = {"zones": sorted(item["ZoneName"] for item in zones), "key_pairs": []}
    try:
        keys = aws_json("ec2", "describe-key-pairs", "--region", region, profile=profile)["KeyPairs"]
    except ValueError:
        result["key_pairs_unavailable"] = True
    else:
        result["key_pairs"] = sorted(item["KeyName"] for item in keys)
    return result


def instance_type_options(region, az_a, az_b, profile=None):
    offerings = aws_json(
        "ec2", "describe-instance-type-offerings", "--region", region,
        "--location-type", "availability-zone", "--filters", f"Name=location,Values={az_a},{az_b}",
        "--query", "InstanceTypeOfferings[].{Location:Location,InstanceType:InstanceType}",
        timeout=45, profile=profile,
    )
    descriptions = aws_json(
        "ec2", "describe-instance-types", "--region", region, "--filters",
        "Name=processor-info.supported-architecture,Values=x86_64",
        "--query", "InstanceTypes[].{name:InstanceType,root:SupportedRootDeviceTypes,"
        "usage:SupportedUsageClasses,virtualization:SupportedVirtualizationTypes,"
        "bare_metal:BareMetal,ena:NetworkInfo.EnaSupport}",
        timeout=45, profile=profile,
    )
    compatible = {
        item["name"] for item in descriptions
        if "ebs" in (item.get("root") or ())
        and "on-demand" in (item.get("usage") or ())
        and "hvm" in (item.get("virtualization") or ())
        and item.get("bare_metal") is False
        and item.get("ena") in {"supported", "required"}
    }
    first = {item["InstanceType"] for item in offerings if item["Location"] == az_a} & compatible
    second = {item["InstanceType"] for item in offerings if item["Location"] == az_b} & compatible
    return {
        "first_zone": sorted(first),
        "second_zone": sorted(second),
        "both_zones": sorted(first & second),
    }


def ami_options(region, profile=None):
    images = aws_json(
        "ec2", "describe-images", "--region", region, "--owners", "amazon",
        "--no-include-deprecated", "--no-include-disabled",
        "--filters", "Name=state,Values=available", "Name=architecture,Values=x86_64",
        "Name=root-device-type,Values=ebs", "Name=virtualization-type,Values=hvm",
        "Name=name,Values=al2023-ami-2023.*-kernel-*-x86_64",
        "--query", "Images[].{id:ImageId,name:Name,created_at:CreationDate}", profile=profile,
    )
    releases = {}
    for image in sorted(images, key=lambda item: item["created_at"], reverse=True):
        kernel = re.fullmatch(r"al2023-ami-2023\.[\d.]+-kernel-([\d.]+)-x86_64", image["name"])
        if kernel and re.fullmatch(r"ami-[0-9a-f]{17}", image["id"]):
            series = releases.setdefault(kernel[1], [])
            if len(series) < 3:
                series.append({"id": image["id"], "kernel": kernel[1], "created_at": image["created_at"]})
    return {"images": [image for series in releases.values() for image in series]}
