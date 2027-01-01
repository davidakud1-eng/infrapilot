import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4


def main():
    parser = argparse.ArgumentParser(prog="infrapilot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db")
    worker = commands.add_parser("worker")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--cleanup-context")
    cleanup_target = worker.add_mutually_exclusive_group()
    cleanup_target.add_argument("--eks-cleanup-namespace", help="Enable expiry cleanup for this EKS namespace.")
    cleanup_target.add_argument("--kind-ci-cleanup-namespace", help="Enable expiry cleanup for CI previews in this kind namespace.")
    worker.add_argument(
        "--demo-gate", choices=("pass", "fail", "unavailable"), default="unavailable",
        help="Simulated local release check result for newly planned runs.",
    )
    submit = commands.add_parser("submit")
    submit.add_argument("repository", nargs="?")
    submit.add_argument("commit")
    submit.add_argument("--expires-in-hours", type=int)
    submit.add_argument("--setup-id", type=UUID, help="Use a registered preview setup.")
    submit.add_argument("--key")
    submit.add_argument("--generated-workflow", action="store_true", help="Use the generated repository-local GitHub Actions workflow.")
    submit.add_argument("--profile", choices=("local-preview", "jenkins-kind", "jenkins-kind-connected", "github-actions-kind", "github-actions-eks", "jenkins-eks"), default=None)
    status = commands.add_parser("status")
    status.add_argument("run_id", type=UUID)
    deploy = commands.add_parser("deploy-local")
    deploy.add_argument("run_id", type=UUID)
    deploy.add_argument("--context", required=True)
    recover = commands.add_parser("recover-local")
    recover.add_argument("run_id", type=UUID)
    recover.add_argument("--context", required=True)
    preflight = commands.add_parser("preflight-eks")
    preflight.add_argument("--context", required=True)
    preflight.add_argument("--namespace", required=True)
    evidence = commands.add_parser("record-build")
    evidence.add_argument("run_id", type=UUID)
    evidence.add_argument("report_file", type=Path)
    jenkins = commands.add_parser("fetch-jenkins-build")
    jenkins.add_argument("run_id", type=UUID)
    jenkins.add_argument("build_number", type=int, nargs="?")
    producer = commands.add_parser("make-jenkins-report")
    producer.add_argument("--repository", required=True)
    producer.add_argument("--commit", required=True)
    producer.add_argument("--build-number", type=int, required=True)
    producer.add_argument("--image", required=True)
    producer.add_argument("--scanned-image", required=True)
    producer.add_argument("--policy", choices=("local-jenkins",))
    producer.add_argument("--check", action="append", default=[])
    eks = commands.add_parser("deploy-eks")
    eks.add_argument("run_id", type=UUID)
    eks.add_argument("--context", required=True)
    eks.add_argument("--namespace", required=True)
    eks.add_argument("--image-repository", required=True)
    for name in ("recover-eks", "recover-kind-ci"):
        recover_java = commands.add_parser(name)
        recover_java.add_argument("run_id", type=UUID)
        recover_java.add_argument("--context", required=True)
        recover_java.add_argument("--namespace", required=True)
    start = commands.add_parser("start-jenkins-build")
    start.add_argument("run_id", type=UUID)
    sync = commands.add_parser("sync-jenkins-build")
    sync.add_argument("run_id", type=UUID)
    advance = commands.add_parser("advance-jenkins")
    advance.add_argument("run_id", type=UUID)
    for name in ("deploy-kind-ci", "deploy-kind-github-actions"):
        deploy_kind = commands.add_parser(name)
        deploy_kind.add_argument("run_id", type=UUID)
        deploy_kind.add_argument("--context", required=True)
        deploy_kind.add_argument("--namespace", required=True)
        deploy_kind.add_argument("--image-repository", required=True)
        if name == "deploy-kind-github-actions":
            deploy_kind.add_argument("--image-pull-secret", help="Existing registry pull secret in the target namespace.")
    connected_workers = ("worker-jenkins-kind-connected", "worker-github-actions-eks")
    legacy_workers = ("worker-jenkins-kind", "worker-github-actions-kind", "worker-jenkins-eks")
    for name in (*legacy_workers, *connected_workers):
        preview_worker = commands.add_parser(name)
        preview_worker.add_argument("--once", action="store_true")
        preview_worker.add_argument("--register-setup", metavar="NAME", help="Register this verified connection and handle only its previews.")
        preview_worker.add_argument("--setup-lifetime", type=int, default=8, metavar="HOURS",
                                    help="Default preview lifetime for a registered setup.")
        if name in connected_workers:
            preview_worker.add_argument("--connection-config", type=Path, required=True,
                                        help="Use the verified connection settings downloaded from Project Setup.")
            preview_worker.add_argument("--check-only", action="store_true", help="Verify the connection without processing previews.")
            continue
        preview_worker.add_argument("--context", required=name == "worker-jenkins-kind")
        preview_worker.add_argument("--namespace", required=name == "worker-jenkins-kind")
        preview_worker.add_argument("--image-repository", help="Approved registry image repository.")
        if name == "worker-jenkins-eks":
            source = preview_worker.add_mutually_exclusive_group(required=True)
            source.add_argument("--bootstrap-run-dir", type=Path, help="Use an InfraPilot bootstrap checkpoint.")
            source.add_argument("--existing-cluster-arn", help="Connect to an already provisioned EKS cluster.")
            source.add_argument("--connection-config", type=Path, help="Use the existing platform settings downloaded from Project Setup.")
            preview_worker.add_argument("--project-config", type=Path, help="Operator-approved project.json with the Jenkins job and release policy.")
            preview_worker.add_argument("--check-only", action="store_true", help="Verify the target and job without claiming queued runs.")
        if name == "worker-github-actions-kind":
            preview_worker.add_argument("--connection-config", type=Path, help="Use connection settings from kind provisioning.")
            preview_worker.add_argument("--check-only", action="store_true", help="Verify the worker target without processing previews.")
            preview_worker.add_argument("--image-pull-secret")
    github_report = commands.add_parser("make-github-actions-report")
    github_report.add_argument("--repository", required=True)
    github_report.add_argument("--commit", required=True)
    github_report.add_argument("--run-id", type=int, required=True)
    github_report.add_argument("--run-attempt", type=int, required=True)
    github_report.add_argument("--image", required=True)
    github_report.add_argument("--scanned-image", required=True)
    github_report.add_argument("--check", action="append", default=[])
    github_fetch = commands.add_parser("fetch-github-actions-build")
    github_fetch.add_argument("run_id", type=UUID)
    github_fetch.add_argument("github_run_id", type=int)
    github_fetch.add_argument("--archive", type=Path)
    bootstrap = commands.add_parser(
        "bootstrap-inventory", help="Generate Ansible extra vars from a saved Terraform bootstrap output.",
    )
    bootstrap.add_argument("terraform_output", type=Path)
    bootstrap.add_argument("--out", type=Path, help="Write a new UTF-8 JSON file instead of printing.")
    bootstrap.add_argument("--require-eks", action="store_true", help="Reject output for an infrastructure-only plan.")
    from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK

    configure = commands.add_parser(
        "bootstrap-configure", help="Preview the DP Ansible targets, or configure them with explicit execution.",
    )
    configure.add_argument("terraform_output", type=Path)
    configure.add_argument("--ansible-repo", type=Path, required=True)
    configure.add_argument("--ansible-playbook", default=BOOTSTRAP_PLAYBOOK, help="YAML path relative to the Ansible root.")
    configure.add_argument("--require-eks", action="store_true")
    configure.add_argument("--inventory", choices=("dev", "prod"), default="dev")
    configure.add_argument("--execute", action="store_true")
    configure.add_argument("--ssh-key-file", type=Path)
    configure.add_argument("--vault-password-file", type=Path)
    configure.add_argument("--project-config", type=Path, help="Downloaded project.json with the external Vault path.")
    configure.add_argument("--jenkins-token-file", type=Path, help="Protected file for the generated InfraPilot Jenkins token.")
    commands.add_parser("bootstrap-check-jenkins", help="Check the configured Jenkins job without starting a build.")
    vault_check = commands.add_parser("bootstrap-check-vault", help="Test access to the bootstrap Ansible Vault.")
    vault_check.add_argument("--ansible-repo", type=Path, required=True)
    vault_check.add_argument("--vault-password-file", type=Path)
    plan = commands.add_parser("bootstrap-plan", help="Create a saved Terraform plan for review.")
    plan.add_argument("--terraform-repo", type=Path, required=True)
    plan.add_argument("--ansible-repo", type=Path, required=True)
    plan.add_argument("--ansible-playbook", default=BOOTSTRAP_PLAYBOOK, help="YAML path relative to the Ansible root.")
    plan.add_argument("--run-dir", type=Path, required=True)
    plan.add_argument("--workspace", default="default")
    plan.add_argument("--backend-config", type=Path)
    plan.add_argument("--enable-eks", action="store_true")
    plan.add_argument("--project-config", type=Path, help="Downloaded project.json with the external Vault path.")
    apply = commands.add_parser("bootstrap-apply", help="Apply an approved plan and configure the DP platform.")
    apply.add_argument("--run-dir", type=Path, required=True)
    apply.add_argument("--approve-sha256", required=True)
    apply.add_argument("--approve-eks-sha256", help="Approve the separate EKS plan printed by bootstrap-plan.")
    apply.add_argument("--ssh-key-file", type=Path)
    apply.add_argument("--vault-password-file", type=Path)
    apply.add_argument("--managed-jenkins-vault-password-file", type=Path,
                       help="Use a separate password file for the managed Jenkins Vault.")
    actions_plan = commands.add_parser("provision-github-eks-plan", help="Plan EKS for an approved GitHub Actions workflow.")
    actions_plan.add_argument("--project-config", type=Path, required=True)
    actions_plan.add_argument("--run-dir", type=Path, required=True)
    actions_apply = commands.add_parser("provision-github-eks-apply", help="Apply an approved GitHub Actions EKS plan.")
    actions_apply.add_argument("--run-dir", type=Path, required=True)
    actions_apply.add_argument("--approve-sha256", required=True)
    kind_setup = commands.add_parser("provision-jenkins-kind", help="Create kind and connect it to an existing Jenkins job.")
    kind_setup.add_argument("--project-config", type=Path, required=True)
    kind_setup.add_argument("--run-dir", type=Path, required=True)
    github_kind_setup = commands.add_parser("provision-github-kind", help="Create kind for an approved GitHub Actions workflow.")
    github_kind_setup.add_argument("--project-config", type=Path, required=True)
    github_kind_setup.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()

    if args.command in {"provision-jenkins-kind", "provision-github-kind"}:
        if args.command == "provision-jenkins-kind":
            from infrapilot.jenkins_kind_setup import provision_kind
        else:
            from infrapilot.github_kind_setup import provision_kind

        try:
            state = provision_kind(args.project_config, args.run_dir)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            parser.exit(2, f"kind provisioning stopped: {error}\n")
        print(json.dumps(state, indent=2))
        return

    if args.command in {"provision-github-eks-plan", "provision-github-eks-apply"}:
        from infrapilot.github_eks_setup import apply_cluster, plan_cluster

        try:
            if args.command == "provision-github-eks-plan":
                state = plan_cluster(args.project_config, args.run_dir)
            else:
                state = apply_cluster(args.run_dir, args.approve_sha256)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            parser.exit(2, f"EKS provisioning stopped: {error}\n")
        print(json.dumps(state, indent=2))
        return

    if args.command == "bootstrap-check-vault":
        from infrapilot.bootstrap_vault import runner_password_file, verify_bootstrap_vault

        try:
            verify_bootstrap_vault(args.ansible_repo, args.vault_password_file or runner_password_file())
        except (OSError, ValueError) as error:
            parser.exit(2, f"Vault check failed: {error}\n")
        print("Vault unlocked.")
        return

    if args.command in {"bootstrap-plan", "bootstrap-apply"}:
        from infrapilot.bootstrap_flow import apply_plan, create_plan

        try:
            if args.command == "bootstrap-plan":
                state = create_plan(
                    args.terraform_repo, args.ansible_repo, args.run_dir, workspace=args.workspace,
                    backend_config=args.backend_config, enable_eks=args.enable_eks, playbook=args.ansible_playbook,
                    **({"project_config": args.project_config} if args.project_config else {}),
                )
            else:
                state = apply_plan(
                    args.run_dir, args.approve_sha256,
                    ssh_key_file=args.ssh_key_file, vault_password_file=args.vault_password_file,
                    **({"approved_eks_sha256": args.approve_eks_sha256} if args.approve_eks_sha256 is not None else {}),
                    **({"managed_jenkins_password_file": args.managed_jenkins_vault_password_file}
                       if args.managed_jenkins_vault_password_file else {}),
                )
        except subprocess.CalledProcessError as error:
            parser.exit(2, f"Ansible stopped with exit code {error.returncode}. See the playbook output.\n")
        except (ValueError, OSError) as error:
            parser.exit(2, f"Bootstrap stopped: {error}\n")
        print(json.dumps(state, indent=2))
        return

    if args.command == "bootstrap-inventory":
        from infrapilot.bootstrap_inventory import render_inventory_vars

        try:
            variables = render_inventory_vars(args.terraform_output, require_eks=args.require_eks)
            if args.out is None:
                print(variables, end="")
            else:
                with args.out.open("x", encoding="utf-8") as output:
                    output.write(variables)
        except (ValueError, OSError) as error:
            parser.exit(2, f"Could not generate Ansible variables: {error}\n")
        return

    if args.command in {"bootstrap-configure", "bootstrap-check-jenkins"}:
        from infrapilot.bootstrap_configure import check_jenkins_ready, configure_from_output

        try:
            if args.command == "bootstrap-check-jenkins":
                job_url = check_jenkins_ready()
            else:
                job_url = configure_from_output(
                    args.terraform_output, args.ansible_repo,
                    execute=args.execute, require_eks=args.require_eks, inventory=args.inventory, playbook=args.ansible_playbook,
                    ssh_key_file=args.ssh_key_file, vault_password_file=args.vault_password_file,
                    token_output_file=args.jenkins_token_file,
                    **({"project_config": args.project_config} if args.project_config else {}),
                )
        except subprocess.CalledProcessError as error:
            parser.exit(2, f"Ansible stopped with exit code {error.returncode}. See the playbook output.\n")
        except (ValueError, OSError) as error:
            parser.exit(2, f"Bootstrap check failed: {error}\n")
        if job_url:
            print(f"Jenkins job is ready: {job_url}")
        return

    if args.command == "fetch-github-actions-build":
        from infrapilot.evidence import record_evidence
        from infrapilot.github_actions import fetch_report

        try:
            report, provenance = fetch_report(args.github_run_id, args.archive)
            evidence = record_evidence(args.run_id, report, provenance)
        except (ValueError, OSError) as error:
            parser.exit(2, f"Could not import GitHub Actions evidence: {error}\n")
        print(json.dumps(evidence["decision"], indent=2))
        if not evidence["decision"]["eligible"]:
            parser.exit(1)
        return

    if args.command in (*legacy_workers, *connected_workers):
        from infrapilot.automation import tick_preview, validate_configuration
        from infrapilot.preview_setups import register, worker_configuration

        github = eks = jenkins_connection = None
        try:
            if args.command in connected_workers:
                from pydantic import ValidationError

                from infrapilot.github_flow import EksConnection, configure_github_eks
                from infrapilot.jenkins_eks import ExistingJenkinsConnection, configure_jenkins_kind

                actions = args.command == "worker-github-actions-eks"
                model = EksConnection if actions else ExistingJenkinsConnection
                try:
                    platform = model.model_validate_json(args.connection_config.read_bytes())
                except ValidationError:
                    parser.error("Use connection settings downloaded for this worker from Project Setup.")
                verified = platform.namespace_uid and (
                    platform.project_id and platform.workflow_repository and platform.workflow_sha if actions else platform.jenkins_url
                )
                if not verified:
                    parser.error("Download verified connection settings from Project Setup.")
                args.context, args.namespace = platform.context, platform.namespace
                if actions:
                    github, eks = configure_github_eks(platform)
                    args.image_repository = github["image_repository"]
                else:
                    jenkins_connection = configure_jenkins_kind(platform)
                    args.image_repository = platform.image_repository
            elif args.command == "worker-jenkins-eks":
                from infrapilot.jenkins_eks import ExistingPlatform, configuration as eks_configuration, configure_existing_platform

                if args.connection_config is not None:
                    if any((args.context, args.namespace, args.image_repository)):
                        parser.error("--connection-config supplies the context, namespace and image repository.")
                    from pydantic import ValidationError

                    try:
                        platform = ExistingPlatform.model_validate_json(args.connection_config.read_bytes())
                    except ValidationError:
                        parser.error("Use the existing-platform.json downloaded from Project Setup.")
                    if not platform.jenkins_url or not platform.namespace_uid:
                        parser.error("Download verified connection settings from Project Setup.")
                    eks = configure_existing_platform(platform, project_config=args.project_config)
                    args.context, args.namespace = platform.context, platform.namespace
                    args.image_repository = platform.image_repository
                else:
                    if not all((args.context, args.namespace, args.image_repository)):
                        parser.error("Provide --context, --namespace and --image-repository.")
                    eks = eks_configuration(
                        args.bootstrap_run_dir, args.context, args.namespace, args.image_repository,
                        project_config=args.project_config, existing_cluster_arn=args.existing_cluster_arn,
                    )
            elif args.command == "worker-github-actions-kind":
                from infrapilot.eks import validate_local_api
                from infrapilot.github_flow import ReviewedKindConnection, configuration, configure_reviewed_github_kind

                if args.connection_config:
                    if any((args.context, args.namespace, args.image_repository, args.image_pull_secret)):
                        parser.error("--connection-config already supplies the context, namespace, and registry settings.")
                    connection = ReviewedKindConnection.model_validate_json(args.connection_config.read_bytes())
                    args.context, args.namespace = connection.context, connection.namespace
                    github = configure_reviewed_github_kind(connection)
                    args.image_repository = github["image_repository"]
                else:
                    if not args.context or not args.namespace:
                        parser.error("Provide --context and --namespace or select --connection-config.")
                    validate_configuration(args.context, args.namespace)
                    github = configuration(args.image_repository, args.image_pull_secret)
                    validate_local_api(args.context)
            else:
                validate_configuration(args.context, args.namespace)

            setup = None
            if args.register_setup:
                profile, config = worker_configuration(
                    args.context, args.namespace, args.image_repository, github=github, eks=eks, jenkins=jenkins_connection,
                )
                setup = register(args.register_setup, profile, config, args.setup_lifetime)
                print(f"Registered preview setup: {setup['name']} ({setup['id']}). Open Projects to queue a preview.", flush=True)
            if getattr(args, "check_only", False):
                print("Verified the build provider and Kubernetes target. No preview was started.")
                return
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            parser.error(str(error))
        while True:
            try:
                options = {"jenkins": jenkins_connection} if jenkins_connection is not None else {}
                if setup is not None:
                    options["setup"] = setup
                tick_preview(args.context, args.namespace, args.image_repository, github=github, eks=eks, **options)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                detail = str(error) if isinstance(error, ValueError) else type(error).__name__
                parser.exit(2, f"Preview worker stopped: {detail}\n")
            if args.once:
                return
            time.sleep(4)

    if args.command == "advance-jenkins":
        from infrapilot.jenkins_flow import advance_jenkins

        try:
            result = advance_jenkins(args.run_id)
        except ValueError as error:
            parser.exit(2, f"Could not advance Jenkins workflow: {error}\n")
        print(json.dumps(result, indent=2))
        if result["stage"] in {"cancelled", "build_failed", "blocked", "needs_review"}:
            parser.exit(1)
        return

    if args.command == "sync-jenkins-build":
        from infrapilot.jenkins_submit import sync_jenkins

        try:
            state, number = sync_jenkins(args.run_id)
        except ValueError as error:
            parser.exit(1, f"Could not read Jenkins queue: {error}\n")
        print(json.dumps({"queue_state": state, "build_number": number}, indent=2))
        return

    if args.command == "start-jenkins-build":
        from infrapilot.jenkins_submit import start_jenkins

        try:
            receipt = start_jenkins(args.run_id)
        except ValueError as error:
            parser.exit(1, f"Could not queue Jenkins build: {error}\n")
        print(json.dumps(receipt, indent=2))
        return

    if args.command in {"recover-eks", "recover-kind-ci"}:
        from infrapilot.eks import recover_eks

        try:
            target = recover_eks(
                args.run_id, args.context, args.namespace, kind_ci=args.command == "recover-kind-ci",
            )
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            parser.exit(1, f"Deployment recovery failed: {error}\n")
        print(json.dumps(target, indent=2))
        return

    if args.command in {"deploy-eks", "deploy-kind-ci", "deploy-kind-github-actions"}:
        from infrapilot.eks import deploy_eks

        github = args.command == "deploy-kind-github-actions"
        try:
            target = deploy_eks(
                args.run_id, args.context, args.namespace, args.image_repository,
                kind_ci=args.command != "deploy-eks",
                provider="github-actions" if github else "jenkins",
                image_pull_secret=getattr(args, "image_pull_secret", None),
            )
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            parser.exit(1, f"Deployment failed: {error}\n")
        print(json.dumps(target, indent=2))
        return

    if args.command in {"make-jenkins-report", "make-github-actions-report"}:
        from infrapilot.evidence import evaluate
        from infrapilot.jenkins_report import make_provider_report, make_report

        try:
            if args.command == "make-jenkins-report":
                report = make_report(
                    args.repository, args.commit, args.build_number,
                    args.image, args.scanned_image, args.check, args.policy,
                )
            else:
                if args.run_id < 1 or args.run_attempt < 1:
                    raise ValueError("The GitHub Actions run ID and attempt must be positive.")
                report = make_provider_report(
                    args.repository, args.commit, "github-actions",
                    f"{args.run_id}:{args.run_attempt}",
                    args.image, args.scanned_image, args.check, "local-github-actions",
                )
        except ValueError as error:
            parser.exit(2, f"Invalid build report: {error}\n")
        decision = evaluate(report)
        if not decision["eligible"]:
            parser.exit(1, json.dumps(decision["blockers"], sort_keys=True) + "\n")
        print(report.model_dump_json(indent=2, exclude_none=True))
        return

    if args.command == "fetch-jenkins-build":
        from infrapilot.evidence import record_evidence
        from infrapilot.jenkins import fetch_build_report
        from infrapilot.jenkins_submit import run_settings, select_build

        try:
            settings = run_settings(args.run_id)
            number = select_build(args.run_id, args.build_number, settings=settings)
            report, provenance = fetch_build_report(number, settings=settings)
            evidence = record_evidence(args.run_id, report, provenance)
        except ValueError as error:
            parser.exit(2, f"Could not import Jenkins evidence: {error}\n")
        print(json.dumps(evidence["decision"], indent=2))
        if not evidence["decision"]["eligible"]:
            parser.exit(1)
        return

    if args.command == "record-build":
        from infrapilot.evidence import parse_jenkins_report, record_evidence

        try:
            with args.report_file.open("rb") as source:
                data = source.read(65_537)
            if len(data) > 65_536:
                raise ValueError("Build report exceeds 64 KiB.")
            report = parse_jenkins_report(data)
            recorded = record_evidence(args.run_id, report)
        except (ValueError, OSError) as error:
            parser.exit(2, f"Could not record build evidence: {error}\n")
        print(json.dumps(recorded["decision"], indent=2))
        if not recorded["decision"]["eligible"]:
            parser.exit(1)
        return

    if args.command == "preflight-eks":
        from infrapilot.preflight import check_target

        try:
            report = check_target(args.context, args.namespace)
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            parser.exit(2, f"Preflight error: {error}\n")
        print(json.dumps(report, indent=2))
        if report["authorization"] != "allowed":
            parser.exit(1 if report["authorization"] == "denied" else 2)
        return

    if args.command == "init-db":
        from infrapilot.db import initialize

        initialize()
        return
    if args.command == "worker":
        from infrapilot.worker import run_forever, tick

        cleanup_namespace = (
            args.kind_ci_cleanup_namespace
            if args.kind_ci_cleanup_namespace is not None else args.eks_cleanup_namespace
        )
        if cleanup_namespace is not None:
            from infrapilot.preflight import validate_target

            kind_cleanup = args.kind_ci_cleanup_namespace is not None
            if not args.cleanup_context or args.cleanup_context.startswith("kind-") != kind_cleanup:
                cluster = "kind" if kind_cleanup else "EKS"
                parser.error(f"Provide an explicit {cluster} --cleanup-context.")
            try:
                validate_target(args.cleanup_context, cleanup_namespace)
            except ValueError as error:
                parser.error(str(error))
        elif args.cleanup_context is not None:
            from infrapilot.preview import validate_context

            try:
                validate_context(args.cleanup_context)
            except ValueError as error:
                parser.error(str(error))
        if args.once:
            tick(args.cleanup_context, args.demo_gate, cleanup_namespace)
        else:
            run_forever(args.cleanup_context, args.demo_gate, cleanup_namespace)
        return

    if args.command in {"deploy-local", "recover-local"}:
        from infrapilot.preview import deploy_preview, recover_preview

        operation = deploy_preview if args.command == "deploy-local" else recover_preview

        try:
            target = operation(args.run_id, args.context)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            detail = getattr(error, "stderr", None) or str(error)
            parser.exit(1, f"{detail.strip()}\n")
        print(json.dumps(target, indent=2))
        return

    base_url = os.environ.get("INFRAPILOT_API_URL", "http://127.0.0.1:8000").rstrip("/")
    if args.command == "submit":
        if args.setup_id and (args.repository or args.profile or args.generated_workflow):
            parser.error("A registered setup supplies the repository and workflow. Provide only the commit with --setup-id.")
        if not args.setup_id and not args.repository:
            parser.error("Provide a repository or choose --setup-id.")
        payload = {"commit": args.commit}
        if args.expires_in_hours is not None:
            payload["expires_in_hours"] = args.expires_in_hours
        if args.setup_id:
            payload["setup_id"] = str(args.setup_id)
        else:
            payload.update(repository=args.repository, profile=args.profile or "local-preview")
            if args.generated_workflow:
                payload["generated_workflow"] = True
        request = Request(
            base_url + "/runs",
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": args.key or str(uuid4()),
            },
        )
    else:
        request = Request(f"{base_url}/runs/{args.run_id}")

    try:
        with urlopen(request, timeout=10) as response:
            print(json.dumps(json.load(response), indent=2))
    except URLError as error:
        if hasattr(error, "read"):
            parser.exit(1, f"{error}: {error.read().decode(errors='replace')}\n")
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
