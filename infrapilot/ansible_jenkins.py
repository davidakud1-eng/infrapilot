"""Read static Jenkins role references from a pinned Ansible entry point."""

import posixpath
import re

import yaml

from infrapilot.ansible_sources import PLAYBOOK_PATH

JENKINS_ROLES = {"jenkins", "jenkins_controller", "jenkins-controller"}
STATIC_ROLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
MAX_FILES = 24
MAX_ENTRIES = 3000


def ansible_action(node, names):
    for name in names:
        for prefix in ("", "ansible.builtin.", "ansible.legacy."):
            if prefix + name in node:
                return True, node[prefix + name]
    return False, None


def scan_jenkins_roles(read, playbook, *, skip_tag=None):
    """Return references, unresolved includes, and references outside a selected play tag."""
    references = set()
    unskipped = set()
    visited = set()
    files = [(playbook, True, False)]
    incomplete = False
    entries = 0

    def role_reference(role, source, skipped):
        nonlocal incomplete
        if not isinstance(role, str) or not STATIC_ROLE.fullmatch(role):
            incomplete = True
        elif role.rsplit(".", 1)[-1].lower() in JENKINS_ROLES:
            references.add((role, source))
            if not skipped:
                unskipped.add((role, source))

    def include_file(target, source, *, plays, skipped):
        nonlocal incomplete
        if not isinstance(target, str) or target.startswith("/"):
            incomplete = True
            return
        path = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
        if len(path) <= 180 and re.fullmatch(PLAYBOOK_PATH, path):
            files.append((path, plays, skipped))
        else:
            incomplete = True

    while files and len(visited) < MAX_FILES and entries < MAX_ENTRIES:
        file_key = files.pop()
        if file_key in visited:
            continue
        visited.add(file_key)
        path, plays, inherited_skip = file_key
        try:
            content = read(path)
            nodes = yaml.safe_load(content) if content is not None else None
        except yaml.YAMLError:
            nodes = None
        if not isinstance(nodes, list):
            if path == playbook:
                raise ValueError("The selected playbook is missing or could not be read as a YAML playbook.")
            incomplete = True
            continue

        pending = [(node, plays, inherited_skip) for node in nodes]
        seen_nodes = set()
        while pending and entries < MAX_ENTRIES:
            node, is_play, skipped = pending.pop()
            if not isinstance(node, dict):
                continue
            tags = node.get("tags", [])
            if isinstance(tags, str):
                tags = [tag.strip() for tag in tags.split(",")]
            if skip_tag and is_play and "hosts" in node and isinstance(tags, list) and skip_tag in tags:
                skipped = True
            node_key = (id(node), is_play, skipped)
            if node_key in seen_nodes:
                continue
            seen_nodes.add(node_key)
            entries += 1
            for branch in ("tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"):
                children = node.get(branch)
                if isinstance(children, list):
                    pending.extend((child, False, skipped) for child in children)

            roles = node.get("roles", [])
            if isinstance(roles, list):
                for role in roles:
                    role_reference(role.get("role") if isinstance(role, dict) else role, path, skipped)
            else:
                incomplete = True

            included, role = ansible_action(node, ("include_role", "import_role"))
            if included:
                role_reference(role.get("name") if isinstance(role, dict) else role, path, skipped)

            imported_playbook, target = ansible_action(node, ("import_playbook",))
            if imported_playbook:
                include_file(target, path, plays=True, skipped=False)
            included, target = ansible_action(node, ("import_tasks", "include_tasks"))
            if included:
                include_file(target.get("file") if isinstance(target, dict) else target, path,
                             plays=False, skipped=skipped)

        incomplete = incomplete or bool(pending)

    return sorted(references), incomplete or bool(files), sorted(unskipped)


def verify_jenkins_skip(read, playbook, tag):
    references, incomplete, unskipped = scan_jenkins_roles(read, playbook, skip_tag=tag)
    if incomplete:
        raise ValueError("Could not verify the Jenkins skip tag because some playbook includes or role names could not be resolved.")
    if not references:
        raise ValueError("No Jenkins role reference was found to skip in the selected playbook.")
    if unskipped:
        paths = ", ".join(sorted({path for _, path in unskipped}))
        raise ValueError(f'Tag every play that configures Jenkins with "{tag}". Jenkins role references outside tagged plays: {paths}.')
