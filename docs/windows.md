# Windows PowerShell Operations Guide

Guidance, tested patterns, and operational recipes for running PeerHub under Windows PowerShell (Windows PowerShell 5.1 and PowerShell 7+).

## Parallel Asks

When executing multiple tasks concurrently, **each parallel job must use a distinct `--stream` and distinct `--request-id`**.

> [!IMPORTANT]
> A stream maintains single-caller claim exclusivity. Running multiple concurrent asks on the same stream results in `ask_claim_held` contention. Always assign dedicated streams (e.g. `par-mod-a`, `par-mod-b`) for parallel tasks.

### Using `Start-Job` (Windows PowerShell 5.1 & PowerShell 7+)

`Start-Job` creates isolated background processes. Use this when running on Windows PowerShell 5.1 or when complete process isolation is desired:

```powershell
# Launch parallel jobs with distinct streams and request IDs
$jobA = Start-Job -ScriptBlock {
    peerhub ask cc "Review module A" --stream job-mod-a --request-id req-a-001 --json
}

$jobB = Start-Job -ScriptBlock {
    peerhub ask cx "Review module B" --stream job-mod-b --request-id req-b-001 --json
}

# Wait for completion and receive JSON results
$results = Wait-Job $jobA, $jobB | Receive-Job
```

### Using `ForEach-Object -Parallel` (PowerShell 7+)

PowerShell 7 provides high-performance thread-based parallelism via `ForEach-Object -Parallel`. Note the use of `$using:` to reference variables from the caller scope:

```powershell
$tasks = @(
    @{ Peer = "cc"; Stream = "par-task-1"; ReqId = "req-p1-001"; Prompt = "Analyze schema" },
    @{ Peer = "cx"; Stream = "par-task-2"; ReqId = "req-p2-001"; Prompt = "Audit security" }
)

$dbPath = "C:/PeerHub/core.db"
$parallelism = [int](Read-Host "Simultaneous tasks allowed by quota and machine resources")

$tasks | ForEach-Object -Parallel {
    $task = $_
    $db = $using:dbPath
    peerhub --db $db ask $task.Peer $task.Prompt --stream $task.Stream --request-id $task.ReqId --json
} -ThrottleLimit $parallelism
```

Example commands executed by parallel workers:
```powershell
peerhub ask cc "Analyze schema" --stream par-task-1 --request-id req-p1-001 --json
peerhub ask cx "Audit security" --stream par-task-2 --request-id req-p2-001 --json
```

### Job lists

Prefer [batch validation](batch.md) to a shell loop over a job list. In a POSIX shell reading a Windows list, strip carriage returns with `tr -d '\r'` and use `while read -r k p || [ -n "$k" ]` to keep a final line without a newline. Check each ask's status.

## Quoting Rules & Complex Prompts

PowerShell parses quotes and special characters before passing arguments to native CLI programs.

### Literal Single Quoting

To pass strings containing double quotes or special characters without PowerShell expanding them, wrap the argument in single quotes:

```powershell
peerhub ask cc 'Verify that JSON contains {"status": "ok"} and no error field' --stream quote-test --request-id req-q-001
```

### Transporting Prompts via `--query-file`

For long, multiline, or heavily-quoted prompts (such as code reviews, markdown excerpts, or SQL queries), avoid shell escaping altogether by staging the prompt into a UTF-8 file and passing `--query-file`:

```powershell
# Write UTF-8 prompt to file
Set-Content -Path "query.txt" -Value "Review this function: def foo(bar): return bar * 2" -Encoding utf8

# Pass prompt file directly to peerhub ask
peerhub ask cc --query-file query.txt --stream review-session --request-id req-qf-001
```

### Script files and escapes

A Windows Git Bash tool runner was observed to halve doubled backslashes in a
quoted heredoc on 2026-11-14. Save scripts that contain escapes to a file and
run that file. Use forward slashes in Windows paths and `newline="\n"` in
Python text writes that require LF. Re-read generated JSON to catch unintended
control characters.

In three runs on 2026-12-23, Git Bash converted the `/usage` argument in `claude /usage` to a Windows path, and
Claude Code received that path and started a model turn. Set `MSYS_NO_PATHCONV=1` for that call or start it from
PowerShell. In Git Bash, write a `PATH` entry as `/d/tools/bin` because the colon in `D:/tools/bin` splits the entry.
Read the version in a probe's result.

## Non-ASCII and Unicode Paths

When running PeerHub in workspaces or database locations containing non-ASCII characters (e.g. Korean, Chinese, Japanese, or accented European characters):

1. **Quote paths**: Always enclose file and database paths in quotes:
   ```powershell
   peerhub --db "D:/작업공간/core.db" ask cx "Summarize workspace" -w "D:/작업공간/프로젝트" --stream unicode-stream --request-id req-uni-001
   ```

2. **Configure Console UTF-8 Encoding**: If output or error messages display replacement characters (`?`), ensure your PowerShell session is configured for UTF-8 input/output:
   ```powershell
   [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
   $OutputEncoding = [System.Text.UTF8Encoding]::new()
   ```

3. **Verify Diagnostics**:
   ```powershell
   peerhub diag health
   ```

## Windows launchers and encoding

Paths with spaces, parentheses or shell metacharacters can expose quoting
problems in vendor launchers. For recorded path hazards, see the
[archival ledger](history/ledger-2026-10-17.md) and retrieve the review with
`git show 465bfe98de7d6931864da4991e45cc1993e342e6:docs/history/reviews/mece-audit-2026-09-20-cross-repo.md`.
Node.js-based tools need a usable runtime and launcher layout. Portable
installations can resolve differently. PeerHub leaves installation and repair
to the vendor tools. See the [CLI observations](history/compatibility/peer-cli-observations.md).

Console and pipe encodings can affect non-ASCII output. See the
[recorded encoding failure](history/m1_impl/wave7_report.md) and the
[Unicode checks above](#non-ascii-and-unicode-paths). Report the exact command,
environment, `peerhub --version` and `peerhub diag --json` for launcher or
encoding failures.

## Upgrade

Check the installed release with `peerhub --version`. From a source checkout,
a leftover `peerhub.egg-info` can shadow installed metadata in Python. To
query the installation of a specific interpreter, run it in isolated mode:

```powershell
python -I -c "from importlib.metadata import version; print(version('peerhub'))"
```

Use the target environment's Python executable when checking a particular
installation. Isolated mode excludes the current directory and the user site.

See [Store migrations](migrations.md) for schema details.

1. **Plan and back up**. `peerhub update --plan` lists blocking asks and processes and prints the backup, restore and upgrade commands. `peerhub explain store-and-upgrade` covers the hazards. Wait until `peerhub update --plan` exits 0 (it exits 1 while asks are running), then back up by running the printed backup command. It writes `.peerhub/core.db.pre-update-<UTC time>.bak` for the default store. Copy the exact path the plan prints. The command must exit 0 and the file must show a new modified time before installing the upgrade.
   If there are more than five resume hints, the text plan prints the total and shows the five with the most recent caller evidence. Use `peerhub update --plan --json` for the full list.
2. **Stop `peerhub monitor`**. Stop any active monitor process before upgrading. A running monitor locks `peerhub.exe` on Windows and keeps old code running. See [Windows upgrade troubleshooting](#upgrades-and-executable-locks) for locked files and interrupted installs.
3. **Run upgrade**. Use the installer you originally used. The plan lists `uv tool upgrade peerhub` and `python -m pip install -U peerhub` as alternatives to the pipx example below.
   ```powershell
   pipx upgrade peerhub
   ```
   > [!NOTE]
   > If pip says no matching version right after a release, retry after a few minutes or install the file URL directly (PyPI index lag).
4. **Check or restore**. `peerhub diag health` must report OK for the store you upgraded. If the new version cannot open the store, reinstall the old version and stop every client. Run the printed restore command. It names the interpreter that runs PeerHub, so it also works for pipx and uv installs. The command validates the backup, fences old clients by rotating `workspace.generation`, and runs `peerhub diag health` after the restore succeeds.
5. **Restart monitor** after the health check reports OK. Restart any other clients you stopped.
   ```powershell
   peerhub monitor
   ```

## Uninstall

```powershell
pipx uninstall peerhub
# or
uv tool uninstall peerhub
# or
python -m pip uninstall peerhub
```

> **Note**: Uninstalling the package removes executable entrypoints but retains the local database and artifacts in `.peerhub/`. To delete store data, remove the `.peerhub/` directory manually.

## Upgrades and executable locks

Follow the [upgrade procedure](#upgrade). If Windows reports WinError 32, check which processes use the target venv. Filter by executable path.

```powershell
Get-CimInstance Win32_Process -Filter "Name='peerhub.exe'" | Where-Object { $_.ExecutablePath -like '<venv>\Scripts\*' }
```

Wait for those processes and active asks to exit. An ask can hold a dependency
such as `pydantic_core` open and leave an in-place upgrade half-installed.
If PeerHub raises `ModuleNotFoundError` after an upgrade, reinstall it and
check the result records before re-sending an ask. If pip uses a stale cached
wheel, retry with `--no-cache-dir`.

## Background Services & Unverified Recipes

> [!WARNING]
> **UNVERIFIED:** Registering `peerhub monitor` as a Windows Scheduled Task or Windows Service (e.g. via NSSM) has not been verified end-to-end. On Windows, running `peerhub monitor` in a dedicated terminal window is the recommended and verified approach.

> [!WARNING]
> **UNVERIFIED:** Running PeerHub over PowerShell Remoting (WinRM `Enter-PSSession` or `Invoke-Command`) with Kerberos hop delegation is unverified; use local execution or key-based OpenSSH as documented in [docs/remote-ask.md](remote-ask.md).
