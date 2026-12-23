"""Asks Claude for a verdict. Claude only gets text and no tools: it cannot run or change anything."""
import json, os, re, subprocess, tempfile, threading, time
from . import config, db

PASS_ON = ("LANG", "TZ")
PAUSE = 3600  # after a failed call (not logged in, usage limit) background work waits this long


class Budget(Exception):
    pass


def available():
    """Without Claude everything else keeps working; errors are then counted, but not judged."""
    return bool(config.CLAUDE_TOKEN or os.path.exists(os.path.join(config.CLAUDE_HOME, ".claude", ".credentials.json")))


_installing = threading.Lock()


def install():
    """Claude Code is not part of the image (it has its own licence); it is downloaded from Anthropic into the data folder."""
    if not available() or os.path.exists(config.CLAUDE_BIN) or os.environ.get("CLAUDE_BIN") or not _installing.acquire(blocking=False):
        return
    try:
        print("downloading Claude Code (first time only)", flush=True)
        os.makedirs(config.CLAUDE_HOME, exist_ok=True)
        with tempfile.TemporaryDirectory() as folder:
            script = os.path.join(folder, "install.sh")
            subprocess.run(["curl", "-fsSL", "--max-time", "60", "https://claude.ai/install.sh", "-o", script], check=True, timeout=90)
            subprocess.run(["bash", script], check=True, timeout=300, stdout=subprocess.DEVNULL, cwd=folder,
                           env={"HOME": config.CLAUDE_HOME, "PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        print("Claude Code is ready", flush=True)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"download of Claude Code failed ({type(e).__name__}); alerts work, analyses do not", flush=True)
    finally:
        _installing.release()


def keep_installed():
    """Runs all the time, because a token can be filled in later."""
    while True:
        install()
        time.sleep(20 if not available() or os.path.exists(config.CLAUDE_BIN) else 900)


def check_budget(kind):
    if not available():
        raise Budget("Claude is not set up")
    if not os.path.exists(config.CLAUDE_BIN):
        raise Budget("Claude Code has not been downloaded yet; this takes a few minutes")
    since = time.time() - 86400
    used = dict(db.rows("SELECT kind, count(*) FROM calls WHERE time > ? GROUP BY kind", (since,)))
    if sum(used.values()) >= config.MAX_CALLS_PER_DAY:
        raise Budget("daily limit for Claude reached")
    if kind == "review":
        if used.get("review", 0) >= config.MAX_REVIEWS_PER_DAY:
            raise Budget("daily limit for reviews reached")
        if time.time() < db.get("claude_pause", 0):
            raise Budget("paused after a failed call")


def ask(kind, prompt, system, timeout=300):
    check_budget(kind)
    model = config.REVIEW_MODEL if kind in ("review", "test") else config.CLAUDE_MODEL
    env = {k: os.environ[k] for k in PASS_ON if os.environ.get(k)}
    env |= {"HOME": config.CLAUDE_HOME, "PATH": os.path.dirname(config.CLAUDE_BIN) + ":/usr/local/bin:/usr/bin:/bin"}
    if token := config.CLAUDE_TOKEN:
        env["ANTHROPIC_API_KEY" if token.startswith("sk-ant-api") else "CLAUDE_CODE_OAUTH_TOKEN"] = token
    d, error = {}, None
    try:
        with tempfile.TemporaryDirectory() as empty:
            r = subprocess.run([config.CLAUDE_BIN, "-p", "--model", model, "--tools", "", "--strict-mcp-config",
                                "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
                                "--output-format", "json", "--system-prompt", system],
                               input=prompt, capture_output=True, text=True, timeout=timeout, cwd=empty, env=env)
        try:
            d = json.loads(r.stdout)
        except ValueError:
            error = (r.stderr or r.stdout).strip()[:200] or "no answer"
        if d.get("is_error") or not d.get("result"):
            error = error or str(d.get("result"))[:200]
    except (OSError, subprocess.TimeoutExpired) as e:
        error = type(e).__name__
    u = d.get("usage") or {}
    tokens_in = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    with db.connect() as c:
        c.execute("INSERT INTO calls(time,kind,model,input,output,usd,ok) VALUES(?,?,?,?,?,?,?)",
                  (int(time.time()), kind, model, tokens_in, u.get("output_tokens") or 0, d.get("total_cost_usd") or 0, int(not error)))
    if error:
        db.put("claude_pause", time.time() + PAUSE)
        raise RuntimeError("Claude: " + (error.replace(token, "(token)") if token else error))
    db.put("claude_pause", 0)
    return d["result"].strip()


def ask_json(*a, **kw):
    m = re.search(r"\{.*\}", ask(*a, **kw), re.S)
    if not m:
        raise RuntimeError("Claude gave no readable answer")
    return json.loads(m.group(0))
