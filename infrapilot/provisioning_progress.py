"""Write browser-readable provisioning status beside the private bootstrap state."""

import json
import logging
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile


PROGRESS_FILE = "provisioning-progress.json"
LOGGER = logging.getLogger(__name__)


class ProvisioningProgress:
    def __init__(self, directory, route, *, separate_eks=False, managed_jenkins=False):
        self.directory = directory
        self.route = route
        self.separate_eks = separate_eks
        self.managed_jenkins = managed_jenkins
        self.phase = None

    def update(self, phase, status="working"):
        self.phase = phase
        snapshot = {
            "schema_version": 1,
            "route": self.route,
            "phase": phase,
            "status": status,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "separate_eks": self.separate_eks,
            "managed_jenkins": self.managed_jenkins,
        }
        temporary = None
        try:
            with NamedTemporaryFile(
                dir=self.directory, prefix=".provisioning-progress-", suffix=".tmp",
                mode="w", encoding="utf-8", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(snapshot, stream)
                stream.write("\n")
            temporary.replace(self.directory / PROGRESS_FILE)
        except OSError:
            LOGGER.warning("Could not update the browser provisioning progress file.")
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)


@contextmanager
def track_provisioning(directory, route, **features):
    # The caller holds the bootstrap lock. This file is for viewing only.
    progress = ProvisioningProgress(directory, route, **features)
    try:
        yield progress
    except (Exception, KeyboardInterrupt):
        if progress.phase is not None:
            progress.update(progress.phase, "stopped")
        raise
