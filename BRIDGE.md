# gsmap GitHub bridge (preview)

This is a minimal *pull-based*, allowlisted bridge. The local PC periodically
reads GitHub Issues from a **separate private repository** and posts results
back there. No inbound port, SSH access, or model/API key is required.

## Setup on the Arch Linux machine

1. Create a **private** GitHub repository named `mesadsadx/gsmap-bridge` via
   the GitHub website. Do not create the queue in public `gsmap`.
2. Install and sign in to `gh` (if not already signed in). Verify with
   `gh auth status`. Do not paste tokens into chats.
3. In the private repository, create the label `gsmap-bridge`.
4. Run from the `gsmap` checkout:

   ```bash
   python3 bridge_agent.py --repo mesadsadx/gsmap-bridge \
     --project /home/metal/projects/gsmap
   ```

The process should remain in a terminal so that you can approve tests locally.
Stop it with Ctrl+C. It will refuse to start if the task repo is public.

## Creating a task

Create an Issue in the private repository, apply label `gsmap-bridge`, and
put only a JSON object in its body, for example:

```json
{"version":1,"action":"git_status"}
```

Supported automatic actions: `git_status`, `git_diff_stat`, `git_log`,
`read_file` (with `path` relative to the project, max 60 KB). Read requests
cannot escape the checkout or read obvious credentials/dotfiles.

`run_tests`, `run_diagnostic` (a fixed 12-second sample of existing
`web/player.json` and `web/markers.json`; it does not read game memory),
and `apply_patch` require typing `YES` locally. The patch action accepts an
ordinary unified Git diff modifying existing project files only; it verifies
the patch with `git apply --check` before asking for approval. It does not
accept executable command strings or automatically run arbitrary shell
commands or change branches. The result is posted as an Issue comment, then the Issue
is closed. Only issues opened by the configured repository owner are handled.

Example approved task (run only after inspecting the action in your terminal):

```json
{"version":1,"action":"run_diagnostic"}
```

After updating the bridge code, restart the running Python process manually;
it does not hot-reload itself.

Do not put personal data, credentials, or sensitive diagnostics into tasks or
project files you intend to read through the bridge; results are stored in the
private GitHub repository. Give access only to people you trust.

This is a small prototype, not a substitute for a hardened agent sandbox.
