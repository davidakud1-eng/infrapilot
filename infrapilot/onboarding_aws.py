"""Read-only AWS choices for generated platform onboarding."""

import json
import re
import subprocess


def aws_json(*args, timeout=20):
    operation = args[1]
    try:
        result = subprocess.run(
            ["aws", *args, "--output", "json", "--no-cli-pager", "--no-cli-auto-prompt"],
            capture_output=True, text=True, errors="replace", check=True, timeout=timeout,
        )
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"AWS {operation} timed out. Refresh to retry.") from error
    except subprocess.CalledProcessError as error:
        code = re.search(r"An error occurred \(([A-Za-z0-9._-]{1,64})\) when calling", error.stderr or "")
        reason = f" reported {code[1]}" if code else f" exited with code {error.returncode}"
        raise ValueError(f"AWS {operation}{reason}. Check the AWS CLI profile and read permissions.") from error
    except OSError as error:
        raise ValueError("Could not start the AWS CLI on the InfraPilot host.") from error
    except ValueError as error:
        raise ValueError(f"AWS {operation} did not return usable JSON.") from error


def enabled_regions():
    identity = aws_json("sts", "get-caller-identity")
    if not identity["Arn"].startswith("arn:aws:"):
        raise ValueError("Use an AWS profile in the standard commercial partition for this template.")
    account = identity["Account"]
    regions = aws_json("ec2", "describe-regions")["Regions"]
    return {"account": account, "regions": sorted(item["RegionName"] for item in regions)}


def regional_options(region):
    zones = aws_json(
        "ec2", "describe-availability-zones", "--region", region,
        "--filters", "Name=zone-type,Values=availability-zone", "Name=state,Values=available",
    )["AvailabilityZones"]
    result = {"zones": sorted(item["ZoneName"] for item in zones), "key_pairs": []}
    try:
        keys = aws_json("ec2", "describe-key-pairs", "--region", region)["KeyPairs"]
    except ValueError:
        result["key_pairs_unavailable"] = True
    else:
        result["key_pairs"] = sorted(item["KeyName"] for item in keys)
    return result


def instance_type_options(region, az_a, az_b):
    offerings = aws_json(
        "ec2", "describe-instance-type-offerings", "--region", region,
        "--location-type", "availability-zone", "--filters", f"Name=location,Values={az_a},{az_b}",
        "--query", "InstanceTypeOfferings[].{Location:Location,InstanceType:InstanceType}",
        timeout=45,
    )
    descriptions = aws_json(
        "ec2", "describe-instance-types", "--region", region, "--filters",
        "Name=processor-info.supported-architecture,Values=x86_64",
        "--query", "InstanceTypes[].{name:InstanceType,root:SupportedRootDeviceTypes,"
        "usage:SupportedUsageClasses,virtualization:SupportedVirtualizationTypes,"
        "bare_metal:BareMetal,ena:NetworkInfo.EnaSupport}",
        timeout=45,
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


def ami_options(region):
    images = aws_json(
        "ec2", "describe-images", "--region", region, "--owners", "amazon",
        "--no-include-deprecated", "--no-include-disabled",
        "--filters", "Name=state,Values=available", "Name=architecture,Values=x86_64",
        "Name=root-device-type,Values=ebs", "Name=virtualization-type,Values=hvm",
        "Name=name,Values=al2023-ami-2023.*-kernel-*-x86_64",
        "--query", "Images[].{id:ImageId,name:Name,created_at:CreationDate}",
    )
    releases = {}
    for image in sorted(images, key=lambda item: item["created_at"], reverse=True):
        kernel = re.fullmatch(r"al2023-ami-2023\.[\d.]+-kernel-([\d.]+)-x86_64", image["name"])
        if kernel and re.fullmatch(r"ami-[0-9a-f]{17}", image["id"]):
            series = releases.setdefault(kernel[1], [])
            if len(series) < 3:
                series.append({"id": image["id"], "kernel": kernel[1], "created_at": image["created_at"]})
    return {"images": [image for series in releases.values() for image in series]}
