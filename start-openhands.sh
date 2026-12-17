#!/usr/bin/env bash
# Bash 3.2+ (including the macOS system Bash). No host Python/jq required.
set -euo pipefail
umask 077
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
interactive=false
secrets_only=false
skip_pull=false
stop=false
project_name=''
data_path=''
usage() {
    echo 'Usage: bash start-openhands.sh [--configure] [--project-name NAME] [--secrets-only] [--skip-image-pull] [--stop]'
    echo 'Use --configure to enter credentials, models and the data folder at console prompts.'
}
while [ "$#" -gt 0 ]; do
    case "$1" in
        --configure) interactive=true; shift ;;
        --secrets-only) secrets_only=true; shift ;;
        --skip-image-pull) skip_pull=true; shift ;;
        --stop) stop=true; shift ;;
        --project-name)
            [ "$#" -ge 2 ] || { usage >&2; exit 2; }
            project_name="$2"
            shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
command -v docker >/dev/null
if ! engine_type="$(docker info --format '{{.OSType}}')"; then
    echo "Docker engine connection failed. Start Docker Desktop or your Docker engine, wait until it is running, and verify with 'docker info'." >&2
    echo "If it still fails, check 'docker context ls', DOCKER_HOST and DOCKER_CONTEXT." >&2
    exit 1
fi
if [ "$engine_type" != linux ]; then
    echo 'A Linux Docker engine is required. Switch Docker Desktop to Linux containers.' >&2
    exit 1
fi
if docker compose version >/dev/null 2>&1; then
    compose=(docker compose)
else
    command -v docker-compose >/dev/null
    compose=(docker-compose)
fi
if [ ! -f "$project_dir/.env" ]; then
    cp "$project_dir/.env.example" "$project_dir/.env"
fi
# Read public literal values only; never source a file supplied as configuration.
while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    case "$line" in
        COMPOSE_PROJECT_NAME=*|OPENHANDS_PORT=*|CANVAS_IMAGE=*|AGENT_SERVER_VERSION=*|SESSION_IMAGE=*|SESSION_MEMORY=*|SESSION_CPUS=*|SESSION_PIDS_LIMIT=*|SESSION_IDLE_TIMEOUT=*|AUTO_CONNECT=*)
            name="${line%%=*}"
            value="${line#*=}"
            value="${value#\"}"; value="${value%\"}"
            value="${value#\'}"; value="${value%\'}"
            if [ -z "${!name:-}" ]; then export "$name=$value"; fi ;;
    esac
done < "$project_dir/.env"
project_name="${project_name:-${COMPOSE_PROJECT_NAME:-openhands}}"
if [[ ! "$project_name" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo 'Project name must use lowercase letters, digits, underscores or hyphens.' >&2
    exit 2
fi
export COMPOSE_PROJECT_NAME="$project_name"
storage_file="$project_dir/.storage/data-path"
default_data_path="$project_dir/data"
if [ -f "$storage_file" ]; then
    data_path="$(cat "$storage_file")"
elif docker volume inspect "${project_name}_data" >/dev/null 2>&1; then
    # Keep existing history until the user explicitly selects a new folder.
    data_path=docker-volume
else
    data_path="$default_data_path"
fi
if $interactive && ! $stop; then
    printf 'Predefined local folder: %s\n' "$default_data_path"
    if [ "$data_path" = docker-volume ]; then
        printf 'Current storage: Docker-managed volume %s_data (inside Docker).\n' "$project_name"
    fi
    echo 'Press Enter to keep the default shown below, enter another absolute folder, or type local to use the predefined folder.'
    echo 'Type docker-volume to use Docker-managed storage. Your choice is saved as the default for future runs.'
    echo 'Changing storage does not move chats or workspace files; previous data is retained at its old location.'
    printf 'Data folder [%s]: ' "$data_path"
    IFS= read -r selection
    if [ -n "$selection" ]; then data_path="$selection"; fi
fi
if [ "$data_path" = local ]; then data_path="$default_data_path"; fi
if [ "$data_path" != docker-volume ]; then
    case "$data_path" in
        /*) ;;
        *) echo 'Data path must be an absolute local folder, or docker-volume.' >&2; exit 2 ;;
    esac
    case "$data_path" in
        *:*|*$'\n'*|*$'\r'*) echo 'Data path cannot contain colons or line breaks.' >&2; exit 2 ;;
    esac
    if [ -e "$data_path" ] && [ ! -d "$data_path" ]; then
        echo 'Data path must be a directory.' >&2; exit 2
    fi
    if ! $stop; then mkdir -p "$data_path"; fi
    if [ -d "$data_path" ]; then data_path="$(cd "$data_path" && pwd -P)"; fi
    export OPENHANDS_DATA_PATH="$data_path"
else
    unset OPENHANDS_DATA_PATH
fi
canvas_image="${CANVAS_IMAGE:-openhands-compose-canvas:1.54.0}"
# Keep old generated .env files on the current project-built image.
if [ "$canvas_image" = openhands-compose-canvas:1.48.0 ]; then canvas_image=openhands-compose-canvas:1.54.0; fi
export CANVAS_IMAGE="$canvas_image"
session_image="${SESSION_IMAGE:-ghcr.io/openhands/agent-server:1.64.0-python}"
compose+=(--project-name "$project_name" --env-file "$project_dir/.env" -f "$project_dir/compose.yaml")
if $stop; then
    "${compose[@]}" stop canvas
    runtime_ids="$(docker ps -aq --filter "label=io.openhands.compose.project=$project_name")"
    if [ -n "$runtime_ids" ]; then
        while IFS= read -r runtime_id; do docker rm -f "$runtime_id" >/dev/null; done <<< "$runtime_ids"
    fi
    "${compose[@]}" down --remove-orphans
    echo 'OpenHands stopped. Persistent data and secret files retained.'
    exit 0
fi
mkdir -p "$project_dir/.secrets"
chmod 700 "$project_dir/.secrets"
existing_data=false
if [ "$data_path" = docker-volume ]; then
    if docker volume inspect "${project_name}_data" >/dev/null 2>&1; then existing_data=true; fi
else
    # Include hidden entries without needing GNU-specific find options.
    for entry in "$data_path"/* "$data_path"/.[!.]* "$data_path"/..?*; do
        if [ -e "$entry" ] || [ -L "$entry" ]; then existing_data=true; break; fi
    done
fi
if $existing_data; then
    if [ ! -f "$project_dir/.secrets/session_api_key" ] || [ ! -f "$project_dir/.secrets/encryption_key" ]; then
        echo 'Existing data found but authentication keys are missing. Restore .secrets from the matching backup.' >&2
        exit 1
    fi
fi
# Save before account setup so cancellation there does not lose the folder.
mkdir -p "$project_dir/.storage"
printf '%s\n' "$data_path" > "$storage_file"
printf 'Default data storage saved: %s\n' "$data_path"
if [ "$canvas_image" = openhands-compose-canvas:1.54.0 ]; then
    build=(docker build --tag "$canvas_image" --file "$project_dir/Dockerfile")
    if ! $skip_pull; then build+=(--pull); fi
    "${build[@]}" "$project_dir"
elif ! $skip_pull; then
    docker pull "$canvas_image"
fi
setup=(docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges
    --tmpfs /tmp:exec,mode=1777
    --user "$(id -u):$(id -g)" --workdir /tmp
    --mount "type=bind,source=$project_dir/.secrets,target=/configuration"
    --mount "type=bind,source=$project_dir/files,target=/opt/openhands-compose,readonly")
configure=(configure)
if $interactive; then setup+=(-it); configure+=(--interactive); fi
"${setup[@]}" --entrypoint python3 "$canvas_image" -B /opt/openhands-compose/compose_support.py "${configure[@]}"
chmod 600 "$project_dir/.secrets/"*
if $secrets_only; then
    echo 'Secrets configured. Run this script without --secrets-only to start.'
    exit 0
fi
if ! $skip_pull; then docker pull "$session_image"; fi
"${compose[@]}" config --quiet
"${compose[@]}" up -d --force-recreate canvas
echo 'Waiting for the backend and credential checks. Initial backend dependency downloads can take several minutes.'
"${compose[@]}" run --rm --no-deps bootstrap
case "${AUTO_CONNECT:-true}" in
    true|TRUE|True)
        echo "OpenHands ready: http://localhost:${OPENHANDS_PORT:-8000}/ . The local browser connects automatically; configured agent and integrations are ready." ;;
    *)
        echo "OpenHands ready: http://localhost:${OPENHANDS_PORT:-8000}/ . Manual backend connection is enabled; enter the key from .secrets/session_api_key." ;;
esac
