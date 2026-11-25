# Set up LMDash from the terminal

The dashboard's **Get started** guide is the default path. Use this page if you prefer a terminal or want to review proposed setup changes before applying them. Run these commands from the source checkout; the packaged `lmdash` command, when installed, replaces `.venv/bin/python -B -m lmdash`.

1. **Check prerequisites without writing anything.** This first command needs only Python 3.11 or newer, not a virtual environment. No executable candidates are run; no services or HTTP endpoints are contacted.

   ```sh
   python3 -B -m lmdash setup preflight --json
   ```

   See the [README](README.md#install-from-source) for the app dependencies and build. Without `systemd --user`, run the dashboard in the foreground; observing a supported server does not require a user manager.

2. **Review exactly one chosen change or group of changes.** To observe an already-running llama.cpp or Ollama server, read its port from its own launcher and substitute it below (this example uses `18080`). To register a local llama.cpp binary and an optional directory containing existing models, substitute your own **absolute paths**. A root is not required to add a single GGUF in the dashboard.

   ```sh
   .venv/bin/python -B -m lmdash setup plan --json --observe-llm-port 18080
   ```

   ```sh
   .venv/bin/python -B -m lmdash setup plan --json --details \
     --llama-binary '/absolute/path/to/llama-server' \
     --model-root '/absolute/path/to/model folder'
   ```

   `--details` displays private paths; leave it off in transcripts sent to a hosted agent. If you approve the displayed changes, substitute the exact returned `plan_id`:

   ```sh
   .venv/bin/python -B -m lmdash setup apply '<plan_id>'
   .venv/bin/python -B -m lmdash doctor --json
   ```

   Decline by **not** running `apply`. The preview writes only a private receipt under the LMDash state directory. Apply updates configuration only; it doesn't install software, scan your library, start a model, or take over another process. Register a binary only if you trust its source: explicit approval runs that binary's help and version checks. Other llama.cpp builds may set different device and network defaults; only the pinned CPU recipe is tested here.

3. **Open the dashboard and verify.** Run `.venv/bin/python -B -m lmdash url`, then `.venv/bin/python -B -m lmdash serve` and visit that URL. If you already have a dashboard open, restart it after CLI changes to its engine or model root. For an external server, use **Help → Setup → Connect a running server → Test connection** or request the individual configured check with `.venv/bin/python -B -m lmdash doctor --json --check-endpoint observe-llm`. A model list verifies observation only, not inference. To run a GGUF, add it by absolute path or explicitly scan the selected root, choose **CPU starter**, review the launch command, and select **Launch model**. The dashboard supplies a pinned Ubuntu x86-64 starter recipe if you need an engine or a small model.

| Status | Next action |
| --- | --- |
| `not_configured` | Choose a port or path, or leave the optional item unset. |
| `candidate` | Review the source or listener, then explicitly confirm or test it. |
| `available` / `reachable` | Proceed; reachability is not proof of a model response. |
| `needs_input` | Follow the reported `action`. Don't guess at a directory, port, or permission. |
| `conflict` | Make a new plan if stale. Choose another port or use the original owner's controls; never stop an unknown process to clear it. |
| `unsupported` | Leave the option unset or follow the reported local fix. |

JSON is one versioned object on stdout. Exit codes: `0` succeeded (optional items may be missing), `2` needs a choice or conflict resolution, `1` operation error. Stop before installing anything unless you've reviewed the source, version, cost, and destination. Never stop the model serving your setup agent to make room for a test. LMDash is loopback-only and intended for a single-user workstation; that does not make local commands or outputs private from other processes or from a hosted agent you share them with.
