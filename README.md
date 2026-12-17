# Preconfigured OpenHands in Docker

**License:** [MIT](LICENSE) inherited after [OpenHands](https://github.com/OpenHands/OpenHands)

## Overview
Starts OpenHands with preconfigured:
 - Atlassian JIRA
 - Codex
 - Open Code Go
 - Github

As a result, you will get a fully operational AI-based environment what:
 - writes and reads JIRA tickets
 - works on GitHub using the user assigned to the given token
 - uses AI models assigned to Codex or/and Open Code Go
 - uses local Docker to spawn an isolated sandbox per each OpenHands session

All in an easy script call. No OpenHands canvas manual configuration needed. It works on most common operating systems:
 - Windows - [Start-OpenHands.ps1](https://github.com/rsdsoftware-eu/openhands-compose/blob/main/Start-OpenHands.ps1)
 - Linux - [start-openhands.sh](https://github.com/rsdsoftware-eu/openhands-compose/blob/main/start-openhands.sh)
 - macOS - [start-openhands.sh](https://github.com/rsdsoftware-eu/openhands-compose/blob/main/start-openhands.sh)

## Requirements

- Docker Desktop with **Linux containers** on Windows/macOS, or an accessible
  Linux Docker Engine, with Docker Compose. The launchers prefer `docker compose`
  and fall back to `docker-compose`.
- Windows PowerShell 5.1+ on Windows, or Bash 3.2+ on Linux/macOS.
- Internet access for the initial image build, backend downloads, and provider access.
- A Codex ChatGPT login or an OpenCode Go API token. At least one is required.

Keep the project folder and its `files/` directory available while running.

## First startup: enter credentials at the console

Start Docker Desktop or your Docker engine and wait until it is running.
On Windows, select Linux containers in Docker Desktop. Verify the connection:

```console
docker info --format '{{.OSType}}'
```

The result must be `linux`. See [Docker Desktop setup](https://docs.docker.com/desktop/setup/install/windows-install/)
if the engine is unavailable.

### Windows

Open PowerShell in this project folder and run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start-OpenHands.ps1 -Configure
```

Keep the complete `powershell.exe ... -File` prefix for each Windows command.
The [execution policy override](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1)
applies only to the new process; it does not enable later direct `.ps1` calls.
No persistent policy change is needed. Group Policy can override this setting.

### Linux or macOS

Open a terminal in this project folder and run:

```bash
bash ./start-openhands.sh --configure
```

### Setup prompts — the same in both launchers

| Prompt | What to enter |
| --- | --- |
| **Data folder** | The path in brackets is the saved default; Enter accepts it. Supply another absolute folder, type `local` for the predefined `<project folder>/data`, or `docker-volume` for Docker-managed storage. See [Storage and backups](#storage-and-backups). |
| **Codex ChatGPT** | `1` for browser/device sign-in, `2` to paste a complete existing `auth.json`, or Enter to keep/skip Codex. |
| **Codex model ID** | Appears when Codex is enabled. Enter keeps the current model; `automatic` lets the agent choose. |
| **OpenCode Go API token** | Paste your Go token, or Enter to keep/skip it. If enabled, accept the configured model or enter another Go model ID; this project's default is `kimi-k3`. |
| **Default provider** | Appears when both providers are enabled. Choose `codex` or `opencode-go`. |
| **Configure Jira?** | Answer `y` to enter the Jira URL, account email, API token, and optional API base URL. |
| **Configure GitHub?** | Answer `y` to enter a GitHub personal access token. |
| **Additional application secret name** | Enter a name, then its value. Repeat as needed; Enter at the name prompt finishes setup. |

Empty built-in credential prompts retain saved values. Skipping Jira or GitHub
keeps their existing configuration. For a first installation, configure at least
one model provider.

**Tokens and pasted authentication JSON are visible while typing.** Enter clears
their input line and replaces it with a confirmation. This does not erase terminal
recordings. Enter your ChatGPT password only on the
official sign-in website, never at a launcher prompt.

Wait for **OpenHands ready**, then open <http://localhost:8000/> and create a new
chat. The first startup can take several minutes, and the first chat also needs
time to initialize its conversation container.

## Start, reconfigure, and stop

If OpenHands is already running, just open <http://localhost:8000/>. Returning to
the terminal prompt does not stop it; Docker keeps the services running.

To start again using saved credentials and storage:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start-OpenHands.ps1
```

```bash
bash ./start-openhands.sh
```

To change credentials or storage, rerun the first-start command with
`-Configure` / `--configure`. It loads your saved configuration and applies your
changes to the same installation. Press Enter at the Codex choice to retain your
login; choosing `1` performs a fresh sign-in.

**Both normal startup and reconfiguration recreate the controller and reapply
saved configuration.** Active tasks may be interrupted; let them finish first.
Saved chats and workspace files remain in the selected storage, but automatic
continuation of an interrupted task is not guaranteed. Create a new chat after
changing credentials or integrations.

To stop the stack and its conversation containers while retaining data and secrets:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start-OpenHands.ps1 -Stop
```

```bash
bash ./start-openhands.sh --stop
```

Use the launcher for shutdown: a plain `docker compose down` does not remove all
dynamically created conversation containers. Do not remove data volumes unless
you intend to erase their contents.

## Storage and backups

The **Data folder** prompt supports these locations:

| Choice | Where chats, settings, conversation homes, and workspaces are stored |
| --- | --- |
| `<project folder>/data` — default for new installations | A predefined local folder, displayed as an absolute path in the prompt. Type `local` to select it. |
| `docker-volume` | Docker-managed volume `<project>_data`, normally `openhands_data`. Existing installations keep their volume until you choose another location. |
| Absolute local folder | A dedicated folder such as `C:\OpenHandsData`, `/home/you/openhands-data`, or `/Users/you/openhands-data`, containing `state/` and `workspace/`. |

Missing folders are created automatically. Choose a folder accessible to your
local Docker engine; Docker Desktop may require file-sharing access. Container
data uses uid 1000 on Linux, so host access depends on filesystem permissions.
Host-folder storage requires a local Docker context.

The validated selection is saved immediately in `.storage/data-path`, even if
you later cancel credential setup. It becomes the bracketed default on future
`-Configure` / `--configure` runs and is reused for normal starts and stops.
For example, after choosing `C:\OpenHandsData`, the next Windows prompt is
`Data folder [C:\OpenHandsData]:`; press Enter to keep it. The predefined `data/`
folder and `.storage/` are excluded from Git.

Secrets stay in the project folder's `.secrets/`. A separate small Docker
volume holds the private Unix socket, including when data is stored on Windows.

To change the folder, run `-Configure` / `--configure` and enter the new path at
the **Data folder** prompt. Type `docker-volume` there to return to Docker-managed
storage. All credentials, model choices, provider selection, and data-folder
changes are configured through console prompts.

**Changing locations does not migrate or delete data.** Selecting an empty folder
starts with empty history and workspaces. Select the previous location again to
return to its data, keeping the matching `.secrets/`. To move existing history,
stop the stack and copy the data to the new location before starting there;
preserve file permissions on Linux.

**Back up the selected data together with `.secrets/`.** Retain `.storage/data-path`
as a record of the location. The encryption key must remain matched to the data;
the launchers refuse to generate replacement keys when existing data is found
but its keys are missing.

## Credentials and integrations

- **Codex:** Device sign-in runs the official Codex CLI in a temporary container
  and imports the resulting login. The host Codex login is untouched. You can
  also paste complete ChatGPT `auth.json` content containing access and refresh
  tokens at the console prompt.
  See [Codex authentication](https://learn.chatgpt.com/docs/auth#login-on-headless-devices).
- **OpenCode Go:** Obtain an API key from the [OpenCode Console](https://opencode.ai/console)
  for a workspace with Go access. This setup registers the `opencode-go` provider.
  Check the [Go documentation and available models](https://opencode.ai/docs/console/go/)
  when choosing a model; this project's configured default does not guarantee account access.
- **Jira Cloud:** Supply `JIRA_URL`, `JIRA_EMAIL`, and `JIRA_API_TOKEN` together.
  Use the email of the token owner. Scoped tokens may require
  `JIRA_API_BASE_URL=https://api.atlassian.com/ex/jira/YOUR_SITE_CLOUD_ID`.
  Setup verifies authentication and project access, then registers the read-only
  tools `jira_connection`, `jira_projects`, `jira_search`, and `jira_issue`.
  See [Atlassian token authentication](https://developer.atlassian.com/cloud/jira/platform/basic-auth-for-rest-apis/).
- **GitHub.com:** Supply a personal access token for the repositories and actions
  the agent needs. Setup checks authentication and repository access, then
  registers the token and GitHub MCP integration. Token permissions limit access;
  organization approval or SSO authorization may also be required. See
  [GitHub token documentation](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).

Startup verifies registration and integration checks. A real conversation is
still needed to confirm model access and live MCP tool use. Select a model
offered by your agent/account rather than guessing a model ID.

### Launcher options

Append these operational options to the launch command. Setup values are entered
at the console rather than passed as arguments or imported from files.

| PowerShell | Bash | Purpose |
| --- | --- | --- |
| `-Configure` | `--configure` | Prompt for storage and credentials. |
| `-SecretsOnly` | `--secrets-only` | With `-Configure` / `--configure`, save console setup without starting/restarting services. |
| `-SkipImagePull` | `--skip-image-pull` | Use cached base/session images; the default Canvas build still runs. Backend downloads may still need internet. |
| `-ProjectName NAME` | `--project-name NAME` | Set the project name; use the same value for starts and stops. |
| `-Stop` | `--stop` | Stop services and remove conversation containers, retaining persistent data. |

## Public settings and security

The launchers create the public runtime defaults in `.env` from
[.env.example](.env.example). Credentials, provider/model choices, and storage
are managed through `-Configure` / `--configure`. The public runtime defaults are:

| Setting | Default |
| --- | --- |
| Project / local port | `COMPOSE_PROJECT_NAME=openhands`, `OPENHANDS_PORT=8000` |
| Canvas image | `CANVAS_IMAGE=openhands-compose-canvas:1.54.0` |
| Backend / session image | `AGENT_SERVER_VERSION=1.64.0`, `SESSION_IMAGE=ghcr.io/openhands/agent-server:1.64.0-python` |
| Conversation limits | `SESSION_MEMORY=2g`, `SESSION_CPUS=1`, `SESSION_PIDS_LIMIT=512` |
| Idle timeout | `SESSION_IDLE_TIMEOUT=900` seconds |
| Automatic UI connection | `AUTO_CONNECT=true` |

The default Canvas image is built locally from the pinned base image and Canvas
1.54.0 package in [Dockerfile](Dockerfile), then cached. Earlier generated `.env`
files referencing `openhands-compose-canvas:1.48.0` are automatically mapped to
the current project-built image by the launchers. A custom `CANVAS_IMAGE`
uses that prebuilt image instead. These are repository defaults, not automatic
upgrades to the newest upstream release.

Canvas 1.54.0 supports agent-server 1.64.0 and newer, as defined in its
[upstream defaults](https://github.com/OpenHands/OpenHands/blob/v1.54.0/config/defaults.json).
This project retains the tested 1.64.0 backend/session pin. The controller explicitly listens on its
container interface; the published UI port remains bound to host loopback only.

The UI binds to **127.0.0.1 only**. With `AUTO_CONNECT=true`, anyone who can load
the local page receives backend API access. Set `AUTO_CONNECT=false` to require
manual entry of the key from `.secrets/session_api_key`.

Credentials are stored in local plaintext files under `.secrets/`, with private
permissions/ACLs. `.secrets/bootstrap.json` contains the setup credentials;
`session_api_key` authenticates the API and `encryption_key` protects saved
OpenHands settings. Keep these files private. Secrets are supplied as read-only
files rather than placed in `.env`, Compose YAML, or image layers. The bridge has
Docker-engine access; conversation containers receive no Docker socket.

For independent installations, use separate project folders, data locations,
project names, and ports. Each project folder has one `.secrets/` directory and
one saved storage selection.

The repository includes only source code, tests, and placeholder configuration.
Git excludes local `.env` files, `.secrets/`, `.storage/`, `data/`, token/key files,
and development artifacts. Keep custom data folders outside the repository or
add them to your local Git exclusions before publishing.

## Troubleshooting and verification

Run inspection commands from the project folder:

```console
docker compose ps
docker compose logs --tail 100 canvas docker-bridge
```

For a custom project, add `-p NAME` after `docker compose`. If using standalone
Compose, replace `docker compose` with `docker-compose`.

| Symptom | Action |
| --- | --- |
| Missing `dockerDesktopLinuxEngine` pipe / engine connection failed | Start Docker Desktop, wait for the engine, and run `docker info`. Check `docker context ls`, `DOCKER_HOST`, and `DOCKER_CONTEXT` if it still fails. |
| PowerShell says scripts are disabled | Use the full `powershell.exe -NoProfile -ExecutionPolicy Bypass -File ...` command. A managed Group Policy may require administrator assistance. |
| UI is unavailable or still loading | Wait for **OpenHands ready** and check the Canvas logs. Initial backend downloads can take several minutes. |
| Existing data found but keys are missing | Restore the matching `.secrets/` backup. Do not generate replacement keys for that data. |
| History appears empty after changing the data folder | Select the previous folder or `docker-volume`. Switching locations does not copy history. |
| Jira/GitHub authentication fails | Check token validity, account/repository/project permissions, and any required Jira gateway URL or GitHub organization authorization, then rerun setup. |
| A model fails in a chat | Select an available model from the agent's list and verify the provider account has access. Bootstrap success alone does not test a model response. |
| UI shows old settings after reconfiguration | Refresh with Ctrl+F5 and start a new chat for updated credentials/tools. |

To verify a working setup, create a new chat and ask it to reply with `Hello!`.
If configured, ask it to call `jira_connection` or GitHub MCP `get_me` and report
only whether authentication succeeded.

Automated checks are in `tests/`: Python unit tests, Bash credential/storage
flow tests, PowerShell launcher tests, and `smoke_compose.py` for conversation
container isolation and HTTP relays. PowerShell 5.1/7, Linux Bash, Windows host
folders, and Docker-managed volumes have been exercised; macOS has not been
tested natively.

To transfer the project, copy `compose.yaml`, `Dockerfile`, `.dockerignore`,
both launchers, `.env.example`, and `files/`.
For an existing installation, also transfer its data and matching `.secrets/`
securely and choose the correct data location on the destination. `tests/` is
optional; `.tools/` is not required.

## License

This project's original code and configuration are released under the
[MIT License](LICENSE), copyright (c) 2026 rsdsoftware-eu contributors.

Built on [OpenHands Canvas](https://github.com/OpenHands/OpenHands), which is
also [MIT-licensed](https://github.com/OpenHands/OpenHands/blob/v1.54.0/LICENSE),
copyright (c) 2025 OpenHands contributors. Dependencies and container image
contents retain their respective licenses and notices.
