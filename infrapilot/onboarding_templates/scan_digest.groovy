@@TRIVY_COMMAND@@
                        python3 - "$temp_dir/trivy.json" "$image" <<'PY_SCAN'
import json
import sys
from pathlib import Path

scan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if not isinstance(scan, dict) or not scan.get("SchemaVersion"):
    raise SystemExit("Trivy did not produce an image scan result.")
Path(".infrapilot-release/image").write_text(sys.argv[2], encoding="utf-8")
PY_SCAN
