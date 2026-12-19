"""Tiny fake vendor CLI (run as `python fake_cli.py <args>`). Mode via env FAKE_MODE; log via FAKE_LOG; kind via FAKE_KIND.
Modes: ok nonzero hang huge garbage secret_echo secret_fail vendor_error incomplete error_marked noread replay.
Help and version probes log to FAKE_HELP_LOG. The fake has no Codex sandbox.
Model turns log to FAKE_LAUNCH_LOG before reading stdin.
ag stream mode (--input-format in argv): like agy 1.5.29, prints init (permission_mode FAKE_AG_PERMISSION_MODE, default
request-review; `none` omits it; agent from --agent or FAKE_AG_AGENT) before reading stdin, then reads stdin to EOF, logs each message to FAKE_LOG, then logs
eof_seen. Without a message (a withheld prompt) it exits 0 after init.
replay: reads stdin to EOF, discards it, prints FAKE_REPLAY with FAKE_STDERR_FILE on stderr and exit FAKE_EXIT. On the
stream transport the replay's first line is printed before stdin is read, as agy prints init first; an empty stream
replay exits without reading stdin."""
import json
import os
import sys
import time

mode = os.environ.get("FAKE_MODE", "ok")
kind = os.environ.get("FAKE_KIND", "cc")
args = sys.argv[1:]
SELF_UPDATE_ENV = ("DISABLE_AUTOUPDATER", "AGY_CLI_DISABLE_AUTO_UPDATE")  # R-cli-no-self-update
CX_SWITCH = ["-c", "check_for_update_on_startup=false"]
lead = args[:2] if args[:2] == CX_SWITCH else []  # a launch argument of the provider, ahead of the subcommand
args = args[len(lead):]
if args[:2] == ["-c", "analytics.enabled=false"]:
    lead += args[:2]
    args = args[2:]
if kind == "cx" and args[4:6] == ["sandbox", "--"]:
    sys.exit(2)


def append(var, entry):
    path = os.environ.get(var)
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


# Every launch, probes included, logs the self-update switches it received: leading argv and environment.
append("FAKE_SWITCH_LOG", {"lead": lead, "args": args[:1], "env": {name: os.environ.get(name) for name in SELF_UPDATE_ENV}})

if args[:1] in (["--version"], ["--help"]):
    append("FAKE_HELP_LOG", {"probe": args[0]})
    if os.environ.get("FAKE_PROBE_HANG") == args[0]:
        time.sleep(600)
if args[:1] == ["--version"]:
    print(os.environ.get("FAKE_VERSION", "9.8.7 (fake)"))
    sys.exit(0)
if args[:1] == ["--help"]:
    print("usage: fake [--resume ID] [--conversation ID] resume" if os.environ.get("FAKE_HELP_RESUME", "1") == "1" else "usage: fake")
    if os.environ.get("FAKE_HELP_STREAM") == "1":
        print("  --input-format string   input format (text, stream-json); stream-json needs --output-format stream-json")
    sys.exit(int(os.environ.get("FAKE_HELP_EXIT", "0")))
append("FAKE_LAUNCH_LOG", {"argv": args})
append("FAKE_ENV_LOG", {name: os.environ.get(name) for name in ("PEERHUB_PEER", "PEERHUB_STREAM")})
if os.environ.get("FAKE_WRITE"):  # a provider that edits its workspace (#515)
    with open(os.environ["FAKE_WRITE"], "w", encoding="utf-8") as written:
        written.write("edited by the fake peer\n")
stream = "--input-format" in args
if mode == "noread":
    print("ready", flush=True)  # after the launch log, so a test can wait for it before killing
    time.sleep(600)
def _agent() -> str:
    # Like agy 1.6.x, init names the --agent the turn runs (FAKE_AG_AGENT overrides it; `none` omits it).
    return os.environ.get("FAKE_AG_AGENT") or (sys.argv[sys.argv.index("--agent") + 1] if "--agent" in sys.argv else "none")


def _with_agent(line: bytes) -> bytes:
    """A recorded init line from an agy that predates --agent gains the agent the replayed turn asked for."""
    try:
        event = json.loads(line)
    except ValueError:
        return line
    init = event.get("init") if isinstance(event, dict) and event.get("event") == "init" else None
    if not isinstance(init, dict) or "agent" in init or _agent() == "none":
        return line
    init["agent"] = _agent()
    return json.dumps(event).encode()


if mode == "replay":
    with open(os.environ["FAKE_REPLAY"], "rb") as replay:
        recorded = replay.read()
    head, newline, rest = recorded.partition(b"\n") if stream else (b"", b"", recorded)
    head = _with_agent(head) if stream and kind == "ag" else head
    sys.stdout.buffer.write(head + newline)
    sys.stdout.flush()
    if newline or not stream:  # a stream replay with no stdout stands for an agy that exits before init
        sys.stdin.buffer.read()
    sys.stdout.buffer.write(rest)
    sys.stdout.flush()
    stderr_file = os.environ.get("FAKE_STDERR_FILE")
    if stderr_file:
        with open(stderr_file, "rb") as err:
            sys.stderr.buffer.write(err.read())
        sys.stderr.flush()
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
if stream and kind == "ag":
    permission_mode = os.environ.get("FAKE_AG_PERMISSION_MODE", "request-review")
    init = {} if permission_mode == "none" else {"permission_mode": permission_mode}
    agent = _agent()
    if agent != "none":
        init["agent"] = agent
    print(json.dumps({"event": "init", "conversation_id": "c1", "init": init}), flush=True)
if stream:
    raw = sys.stdin.buffer.read()
    messages = [json.loads(line) for line in raw.decode("utf-8").split("\n") if line.strip()]
    for message in messages:
        append("FAKE_LOG", {"argv": args, "message": message, "raw_newlines": raw.count(b"\n"), "raw_ascii": raw.isascii()})
    append("FAKE_LOG", {"eof_seen": True})
    if not messages:
        sys.exit(0)
    prompt = messages[0]["message"]["content"]
else:
    prompt = sys.stdin.read() if kind in ("cc", "cx") else args[args.index("-p") + 1]
    log = os.environ.get("FAKE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"argv": args, "prompt_len": len(prompt), "cwd": os.getcwd(), "prompt": prompt}) + "\n")
secret = os.environ.get("FAKE_SECRET", "")


def emit(text):
    bad = mode in ("vendor_error", "error_marked")
    if kind == "cc":
        print(json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}))
        if mode != "incomplete":  # incomplete: the stream ends without the terminal result event
            print(json.dumps({"type": "result", "subtype": "success", "is_error": bad, "result": text, "session_id": "s1"}))
    elif kind == "cx":
        print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
        print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}))
        if mode == "error_marked":
            print(json.dumps({"type": "turn.failed", "error": {"message": "partial"}}))
        elif mode != "incomplete":
            print(json.dumps({"type": "turn.completed", "usage": {}}))
    elif stream:  # ag stream-json: init (printed above), then one terminal result (incomplete: no result)
        if mode != "incomplete":
            status = "ERROR" if mode == "error_marked" else "SUCCESS"
            print(json.dumps({"event": "result", "result": {"conversation_id": "c1", "status": status, "response": text,
                                                            "usage": {"input_tokens": 3, "output_tokens": 1}}}))
    else:  # ag has no streamed terminal event: "incomplete" = a truncated JSON document
        doc = json.dumps({"response": text, "conversation_id": "c1", **({"is_error": True} if mode == "error_marked" else {})})
        print(doc[:-1] if mode == "incomplete" else doc)


if mode == "hang":
    time.sleep(600)
elif mode == "huge":
    sys.stdout.write("x" * 5_000_000)
    sys.stdout.flush()
elif mode == "garbage":
    print("\x00\x01 not json at all {{{")
elif mode in ("background", "background_exit", "background_hang", "background_silent"):
    # cc: a tool call in the background, then the turn ends without a result (#545); the variants fail another way
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}))
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest", "run_in_background": True}}]}}))
    sys.stdout.flush()
    if os.environ.get("FAKE_READY"):  # tells the test the request line is written
        open(os.environ["FAKE_READY"], "w").close()
    if mode == "background_exit":
        sys.stderr.write("command interrupted\n")
        sys.exit(1)
    if mode in ("background_hang", "background_silent"):
        time.sleep(600)
elif mode == "nonzero":
    sys.stderr.write("boom: failure while handling: " + prompt + "\n")
    sys.exit(3)
elif mode == "secret_fail":
    sys.stderr.write(f"auth error token={secret} Bearer abcdefghijkl1234\n")
    sys.exit(2)
elif mode in ("terminal_error_split", "terminal_error_split_exit0"):
    # cc: a terminal error whose decoded text carries the secret split by a terminal control sequence (exit 1 or 0)
    split = secret[:len(secret) // 2] + "\x1b[31m" + secret[len(secret) // 2:]
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}))
    print(json.dumps({"type": "result", "subtype": "error", "is_error": True, "result": f"auth failed: {split} end"}))
    sys.exit(0 if mode.endswith("exit0") else 1)
elif mode == "secret_echo":
    emit(f"here is {secret}")
elif mode == "vendor_error":
    emit("quota exceeded")
elif mode in ("incomplete", "error_marked"):
    emit("PARTIAL")
else:
    emit("OK")
