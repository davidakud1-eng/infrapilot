# EKS workload roles use Pod Identity. Keep their permissions off the node role.
resource "aws_iam_role" "addons" {
  for_each    = toset(["ebs-csi", "load-balancer-controller"])
  name_prefix = "infrapilot-${each.key}-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = ["sts:AssumeRole", "sts:TagSession"]
      Principal = { Service = "pods.eks.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ebs_csi" {
  role       = aws_iam_role.addons["ebs-csi"].name
  policy_arn = "${local.aws_policy_root}/service-role/AmazonEBSCSIDriverPolicy"
}

resource "aws_iam_policy" "load_balancer_controller" {
  name_prefix = "infrapilot-aws-load-balancer-controller-"
  policy      = file("${path.module}/aws-load-balancer-controller-policy.json")
}

resource "aws_iam_role_policy_attachment" "load_balancer_controller" {
  role       = aws_iam_role.addons["load-balancer-controller"].name
  policy_arn = aws_iam_policy.load_balancer_controller.arn
}

resource "aws_eks_addon" "pod_identity_agent" {
  cluster_name = aws_eks_cluster.preview.name
  addon_name   = "eks-pod-identity-agent"
  depends_on   = [aws_eks_node_group.preview]
}

resource "aws_eks_addon" "ebs_csi" {
  cluster_name = aws_eks_cluster.preview.name
  addon_name   = "aws-ebs-csi-driver"

  pod_identity_association {
    role_arn        = aws_iam_role.addons["ebs-csi"].arn
    service_account = "ebs-csi-controller-sa"
  }

  depends_on = [aws_eks_addon.pod_identity_agent, aws_iam_role_policy_attachment.ebs_csi]
}

resource "aws_eks_pod_identity_association" "load_balancer_controller" {
  cluster_name    = aws_eks_cluster.preview.name
  namespace       = "kube-system"
  service_account = "aws-load-balancer-controller"
  role_arn        = aws_iam_role.addons["load-balancer-controller"].arn

  depends_on = [aws_eks_addon.pod_identity_agent, aws_iam_role_policy_attachment.load_balancer_controller]
}
