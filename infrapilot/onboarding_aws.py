"""Read-only AWS choices for generated platform onboarding."""

import json
import subprocess


def aws_json(*args):
    try:
        result = subprocess.run(
            ["aws", *args, "--output", "json", "--no-cli-pager", "--no-cli-auto-prompt"],
            capture_output=True, text=True, check=True, timeout=20,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError(
            "AWS lookup failed. Check the AWS CLI profile, default region and read permissions "
            "on the InfraPilot host, or enter the settings manually."
        ) from error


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
    keys = aws_json("ec2", "describe-key-pairs", "--region", region)["KeyPairs"]
    return {
        "zones": sorted(item["ZoneName"] for item in zones),
        "key_pairs": sorted(item["KeyName"] for item in keys),
    }


def instance_type_options(region, az_a, az_b):
    offerings = aws_json(
        "ec2", "describe-instance-type-offerings", "--region", region,
        "--location-type", "availability-zone", "--filters", f"Name=location,Values={az_a},{az_b}",
    )["InstanceTypeOfferings"]
    descriptions = aws_json(
        "ec2", "describe-instance-types", "--region", region, "--filters",
        "Name=processor-info.supported-architecture,Values=x86_64",
        "Name=supported-root-device-type,Values=ebs",
        "Name=supported-usage-class,Values=on-demand",
        "Name=supported-virtualization-type,Values=hvm",
        "Name=bare-metal,Values=false",
        "Name=network-info.ena-support,Values=supported,required",
    )["InstanceTypes"]
    compatible = {item["InstanceType"] for item in descriptions}
    first = {item["InstanceType"] for item in offerings if item["Location"] == az_a} & compatible
    second = {item["InstanceType"] for item in offerings if item["Location"] == az_b} & compatible
    return {
        "first_zone": sorted(first),
        "second_zone": sorted(second),
        "both_zones": sorted(first & second),
    }
