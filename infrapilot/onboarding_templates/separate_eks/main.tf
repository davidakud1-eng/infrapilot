terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.57.1"
    }
  }
}

variable "settings" {
  type = object({
    cluster_name       = string
    aws_account        = string
    region             = string
    api_cidrs          = list(string)
    runner_role_arn    = string
    node_instance_type = string
    minimum_nodes      = number
    desired_nodes      = number
    maximum_nodes      = number
  })
}

provider "aws" {
  region              = var.settings.region
  allowed_account_ids = [var.settings.aws_account]

  default_tags {
    tags = {
      ManagedBy = "InfraPilot"
      Project   = var.settings.cluster_name
    }
  }
}

data "aws_partition" "current" {}

data "aws_caller_identity" "current" {}

data "aws_availability_zones" "available" {
  state = "available"

  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

locals {
  zones             = { for index, zone in slice(sort(data.aws_availability_zones.available.names), 0, 2) : tostring(index) => zone }
  aws_policy_root   = "arn:${data.aws_partition.current.partition}:iam::aws:policy"
  cluster_name      = var.settings.cluster_name
  caller_role       = try(regex(":assumed-role/([^/]+)/", data.aws_caller_identity.current.arn)[0], "")
  runner_role       = try(regex("[^/]+$", var.settings.runner_role_arn), "")
  add_runner_access = var.settings.runner_role_arn != "" && local.runner_role != local.caller_role
}

resource "aws_vpc" "preview" {
  cidr_block           = "10.203.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
}

resource "aws_internet_gateway" "preview" {
  vpc_id = aws_vpc.preview.id
}

resource "aws_subnet" "public" {
  for_each          = local.zones
  availability_zone = each.value
  vpc_id            = aws_vpc.preview.id
  cidr_block        = cidrsubnet(aws_vpc.preview.cidr_block, 8, tonumber(each.key))
}

resource "aws_subnet" "private" {
  for_each          = local.zones
  availability_zone = each.value
  vpc_id            = aws_vpc.preview.id
  cidr_block        = cidrsubnet(aws_vpc.preview.cidr_block, 8, 16 + tonumber(each.key))
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.preview.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.preview.id
  }
}

resource "aws_route_table_association" "public" {
  for_each       = aws_subnet.public
  subnet_id      = each.value.id
  route_table_id = aws_route_table.public.id
}

resource "aws_eip" "nat" {
  domain = "vpc"
}

resource "aws_nat_gateway" "preview" {
  allocation_id = aws_eip.nat.id
  subnet_id     = aws_subnet.public["0"].id
  depends_on    = [aws_route_table_association.public]
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.preview.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.preview.id
  }
}

resource "aws_route_table_association" "private" {
  for_each       = aws_subnet.private
  subnet_id      = each.value.id
  route_table_id = aws_route_table.private.id
}

resource "aws_iam_role" "cluster" {
  name_prefix = "infrapilot-eks-cluster-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "eks.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "cluster" {
  role       = aws_iam_role.cluster.name
  policy_arn = "${local.aws_policy_root}/AmazonEKSClusterPolicy"
}

resource "aws_iam_role" "nodes" {
  name_prefix = "infrapilot-eks-nodes-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "nodes" {
  for_each = toset(["AmazonEKSWorkerNodePolicy", "AmazonEC2ContainerRegistryPullOnly", "AmazonEKS_CNI_Policy"])

  role       = aws_iam_role.nodes.name
  policy_arn = "${local.aws_policy_root}/${each.value}"
}

resource "aws_eks_cluster" "preview" {
  name     = local.cluster_name
  role_arn = aws_iam_role.cluster.arn

  access_config {
    authentication_mode                         = "API"
    bootstrap_cluster_creator_admin_permissions = true
  }

  vpc_config {
    subnet_ids              = values(aws_subnet.private)[*].id
    endpoint_private_access = true
    endpoint_public_access  = true
    public_access_cidrs     = var.settings.api_cidrs
  }

  depends_on = [aws_iam_role_policy_attachment.cluster]
}

resource "aws_eks_node_group" "preview" {
  cluster_name    = aws_eks_cluster.preview.name
  node_group_name = "infrapilot-preview"
  node_role_arn   = aws_iam_role.nodes.arn
  subnet_ids      = values(aws_subnet.private)[*].id
  instance_types  = [var.settings.node_instance_type]

  scaling_config {
    min_size     = var.settings.minimum_nodes
    desired_size = var.settings.desired_nodes
    max_size     = var.settings.maximum_nodes
  }

  depends_on = [aws_route_table_association.private, aws_iam_role_policy_attachment.nodes]
}

resource "aws_eks_access_entry" "runner" {
  count = local.add_runner_access ? 1 : 0

  cluster_name  = aws_eks_cluster.preview.name
  principal_arn = var.settings.runner_role_arn
}

resource "aws_eks_access_policy_association" "runner" {
  count = local.add_runner_access ? 1 : 0

  cluster_name  = aws_eks_cluster.preview.name
  principal_arn = aws_eks_access_entry.runner[0].principal_arn
  policy_arn    = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"

  access_scope {
    type = "cluster"
  }
}

output "infrapilot_eks" {
  value = {
    cluster_name = aws_eks_cluster.preview.name
    arn          = aws_eks_cluster.preview.arn
    aws_region   = var.settings.region
    vpc_id       = aws_vpc.preview.id
  }
}
