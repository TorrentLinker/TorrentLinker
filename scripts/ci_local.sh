#!/usr/bin/env bash
# Run local Linux and Docker gates for a committed revision. No release or registry writes.
# Usage: scripts/ci_local.sh [revision] [check|browser|appimage|docker|docker-arm64|clients|all]
# Set CI_PYTHON to a Python 3.12 venv with .[dev,browser-test,package] installed.
# The ARM64 gate uses the active buildx builder. Set CI_ARM64_EMULATOR to the absolute
# path to a static qemu-aarch64 (or buildkit-qemu-aarch64) if binfmt is unavailable.
# Install Playwright Chromium in that venv before running the browser gate.
# The AppImage checks the current Linux host. release_local.sh builds on Ubuntu 22.04 for distribution.
set -euo pipefail
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
sha=$(git -C "$repo" rev-parse --verify "${1:-HEAD}^{commit}")
gate=${2:-all}
case "$gate" in check|browser|appimage|docker|docker-arm64|clients|all) ;; *) echo "Unknown gate: $gate" >&2; exit 2;; esac
py=${CI_PYTHON:-"$repo/.venv/bin/python"}
if [[ $py != /* ]]; then py="$PWD/$py"; fi
work=$(mktemp -d "${TMPDIR:-/tmp}/torrentlinker-ci-${sha:0:8}.XXXXXXXX")
echo "Testing $sha in $work"
mkdir "$work/src"
git -C "$repo" archive "$sha" | tar -x -C "$work/src"
cd "$work/src"
exec > >(tee "$work/ci.log") 2>&1
export PATH="$(dirname "$py"):$PATH"
export PYTHONPATH="$work/src/src" QT_QPA_PLATFORM=offscreen QT_AUDIO_BACKEND=pulseaudio
if [[ $gate != docker && $gate != docker-arm64 ]]; then
    # PyInstaller uses the installed distribution's metadata as well as PYTHONPATH.
    "$py" -c 'import sys; print(sys.version); assert sys.version_info[:2] == (3, 12), "CI requires Python 3.12"'
fi
if [[ $gate == check || $gate == all ]]; then
    "$py" -m ruff check src tests
    "$py" -m ruff format --check src tests
    "$py" -m mypy
    "$py" -m pytest -q
fi
if [[ $gate == browser || $gate == all ]]; then
    # Use the browser acceptance list maintained in the GitHub CI workflow.
    mapfile -t tests < <("$py" - <<'PY'
from pathlib import Path
import shlex
workflow = Path(".github/workflows/ci.yml").read_text()
job = workflow.split("\n  browser:\n", 1)[1].split("\n  qbittorrent:\n", 1)[0]
line, = [s.strip() for s in job.splitlines() if s.strip().startswith("- run: pytest -q ")]
for path in shlex.split(line)[4:]:
    if not Path(path).is_file():
        raise ValueError(path)
    print(path)
PY
)
    (( ${#tests[@]} > 0 ))
    TL_WEB_BROWSER=1 "$py" -m pytest -q "${tests[@]}"
fi
if [[ $gate == appimage || $gate == all ]]; then
    "$py" - <<'PY'
import importlib.metadata as md, tomllib
from packaging.version import Version
with open("pyproject.toml", "rb") as project:
    assert Version(md.version("torrentlinker")) == Version(tomllib.load(project)["project"]["version"])
PY
    (cd packaging && "$py" -m PyInstaller --noconfirm --log-level WARN --distpath ../dist --workpath ../build torrentlinker.spec)
    [[ -n $(find dist/torrentlinker -name libpulse.so.0 -print -quit) ]]
    if [[ -x "$repo/build/appimagetool" ]]; then
        cp "$repo/build/appimagetool" build/appimagetool
    fi
    packaging/build_appimage.sh
    [[ -z $(find build/AppDir \( -name 'libstdc++.so*' -o -name 'libgcc_s.so*' \) -print -quit) ]]
    APPIMAGE_EXTRACT_AND_RUN=1 timeout 120 dist/TorrentLinker-x86_64.AppImage --smoke-test
fi
docker_gate() (
    # A subshell scopes cleanup to this one temporary container.
    set -e
    arch=$1
    image="torrentlinker:ci-${sha:0:12}-$arch"
    options=(--platform "linux/$arch" --network none)
    probe=(python)
    command=()
    if [[ $arch == arm64 ]]; then
        docker buildx build --platform linux/arm64 --load -t "$image" .
        if [[ -n ${CI_ARM64_EMULATOR:-} ]]; then
            [[ -x "$CI_ARM64_EMULATOR" ]]
            options+=(-v "$CI_ARM64_EMULATOR:/ci/qemu:ro" --entrypoint /ci/qemu)
            command=(/usr/local/bin/python -m torrentlinker.container_entrypoint)
            probe=(/ci/qemu /usr/local/bin/python)
        fi
    else
        docker build --network host --platform linux/amd64 -t "$image" .
    fi
    printf '%s' local-ci-smoke-password > "$work/password"
    chmod 644 "$work/password"
    container=$(docker run -d "${options[@]}" -e TL_WEB_PASSWORD_FILE=/run/pw \
        -v "$work/password:/run/pw:ro" "$image" "${command[@]}")
    trap 'docker rm -fv "$container" >/dev/null' EXIT
    for _ in {1..30}; do
        if docker exec "$container" "${probe[@]}" -c "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=3).status == 200" 2>/dev/null; then
            echo "Healthy: $image"
            exit 0
        fi
        [[ $(docker inspect -f '{{.State.Running}}' "$container") == true ]] || break
        sleep 2
    done
    docker logs "$container"
    exit 1
)
if [[ $gate == docker || $gate == all ]]; then docker_gate amd64; fi
if [[ $gate == docker-arm64 || $gate == all ]]; then docker_gate arm64; fi
if [[ $gate == clients || $gate == all ]]; then
    "$py" "$repo/scripts/ci_local_clients.py"
fi
echo "PASS $gate $sha"
