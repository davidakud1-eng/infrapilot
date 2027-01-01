                        ignore_file='@@TRIVY_IGNORE_FILE@@'
                        if [ "$ignore_file" != /dev/null ]; then
                            test -f "$ignore_file"
                            case "$(realpath "$ignore_file")" in
                                "$(pwd -P)"/*) ;;
                                *) exit 1 ;;
                            esac
                        fi
                        printf '%s' '{}' > "$temp_dir/trivy-config.yaml"
                        scan_status=0
                        TMPDIR="$HOME/trivy-tmp" trivy image --config "$temp_dir/trivy-config.yaml" --image-src @@TRIVY_SOURCE@@ --format json \\
                            --output "$temp_dir/trivy.json" --timeout @@TRIVY_TIMEOUT@@m --ignorefile "$ignore_file" \\
                            --severity @@TRIVY_SEVERITY@@ --exit-code 1 @@TRIVY_IGNORE_UNFIXED@@"$image" || scan_status=$?
                        if [ -s "$temp_dir/trivy.json" ]; then
                            cp "$temp_dir/trivy.json" ".infrapilot-release/@@TRIVY_ARTIFACT@@"
                        fi
                        if [ "$scan_status" -ne 0 ]; then
                            printf 'Trivy scan failed with exit code %s\\n' "$scan_status"
                            exit "$scan_status"
                        fi
