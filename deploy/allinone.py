"""Run the whole SE Engine in ONE container (DeployOn / Kubernetes).

preflight -> data volume -> PostgreSQL -> Valkey -> migrations + roles -> app roles,
behind one nginx router on $PORT. Everything else listens on 127.0.0.1 only.
Each role gets exactly the variables roles.yaml gives it. If any process stops,
the container stops and the platform restarts it. Needs no root and no fixed uid.
"""
import fcntl
import glob
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import preflight  # noqa: E402

HERE = Path(__file__).parent
# DeployOn sets DEPLOYON_SQLITE_PATH when the app has its persistent volume. The
# volume is what we use (for PostgreSQL); there is no SQLite database here.
SQLITE_PATH = os.environ.get("DEPLOYON_SQLITE_PATH")
VOLUME = Path(SQLITE_PATH).parent if SQLITE_PATH else Path(os.environ.get("DATA_DIR", "/var/lib/deployon/data"))
DATA = VOLUME / "se-engine"
# Scratch space: /tmp, or the data volume on a read-only root without a /tmp mount.
RUN = (Path("/tmp") if os.access("/tmp", os.W_OK) else VOLUME) / "se"
APP = HERE.parent
ROLES = yaml.safe_load((HERE / "roles.yaml").read_text())
LONG_RUNNING = [name for name, role in ROLES.items() if "port" in role]
DB_ROLES = ["OWNER", "RW", "RO", "ADMIN", "MCP", "API"]
# Measured: about 430 MiB idle. Killed at 384 MiB, starts at 448 MiB.
MIN_MEMORY = 512_000_000
CGROUP_MEMORY = ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes")
procs = {}
stopping = False


def log(message):
    print(f"[allinone] {message}", flush=True)


def write_private(path, text):
    """Replace a file in one step: a crash leaves the old file or the new one, never half of one."""
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)  # an unfinished earlier attempt
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def memory_limit():
    """The memory limit of this container in bytes, or None without one (or when it cannot be read)."""
    for path in CGROUP_MEMORY:
        try:
            value = Path(path).read_text().strip()
        except OSError:
            continue
        if value.isdigit() and int(value) < 1 << 60:  # "max", or cgroup v1's huge number, is no limit
            return int(value)
        return None
    return None


def check_memory():
    """Before the port opens: otherwise the platform sees a healthy app that is killed seconds later."""
    limit = memory_limit()
    log("memory limit: " + (f"{limit >> 20} MiB" if limit else "none"))
    if limit and limit < MIN_MEMORY:
        sys.exit(f"[allinone] the memory limit is {limit >> 20} MiB, and the app needs at least 512 MB. Not starting. "
                 "Ask DeployOn for 1 GiB or more. The data is untouched.")


def generated_secrets():
    """Internal secrets: from the environment, else created once on the data volume."""
    path, saved = DATA / "secrets.env", {}
    if path.exists():
        saved = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
    names = ["POSTGRES_PASSWORD", "REDIS_PASSWORD", "INTERNAL_AUTH_SECRET", "ADMIN_SESSION_SECRET",
             "MCP_TOKEN_PEPPER", "DASHBOARD_URL_SECRET"] + [f"APP_{r}_PASSWORD" for r in DB_ROLES]
    # Database passwords live inside the database, so the saved one always wins. They are
    # never made again for a database that exists: it would not accept the new ones.
    fixed = {n for n in names if n.endswith("_PASSWORD")}
    damaged = [n for n in fixed if not re.fullmatch(r"[0-9a-f]{48}", saved.get(n, ""))]
    if damaged and (DATA / "pgdata").exists():
        raise SystemExit(f"[allinone] {path} is missing or damaged, but the database exists. Not starting. "
                         "Nothing was changed and the data is intact.")
    for n in damaged:
        saved.pop(n, None)
    values = {n: saved.get(n) or secrets.token_hex(24) for n in names}
    if values != {n: saved.get(n) for n in names}:
        write_private(path, "".join(f"{k}={v}\n" for k, v in values.items()))
    elif path.stat().st_uid == os.geteuid():
        path.chmod(0o600)  # a platform may have opened it to the group, see private_dir
    return {n: v if n in fixed else os.environ.get(n) or v for n, v in values.items()}


def build_env(public_url):
    env = dict(os.environ, **generated_secrets())
    base = urlsplit(public_url).path.rstrip("/")
    env.update(POSTGRES_USER="seengine", POSTGRES_DB="seengine", BASE_PATH=base,
               DASHBOARD_BASE_URL=public_url.rstrip("/"), PUBLIC_DOMAIN=urlsplit(public_url).hostname)
    for r in DB_ROLES:
        env[f"POSTGRES_DSN_APP_{r}"] = (
            f"postgresql+asyncpg://app_{r.lower()}:{env[f'APP_{r}_PASSWORD']}@127.0.0.1:5432/seengine")
    if env.get("ADMIN_PASSWORD"):
        import bcrypt
        env["ADMIN_BASIC_AUTH_PASS_HASH"] = bcrypt.hashpw(env["ADMIN_PASSWORD"].encode(), bcrypt.gensalt()).decode()
    else:  # "$$" is Compose escaping; outside Compose the hash needs single "$"
        env["ADMIN_BASIC_AUTH_PASS_HASH"] = env["ADMIN_BASIC_AUTH_PASS_HASH"].replace("$$", "$")
    env["PROMPTS_DIR"] = str(DATA / "prompts")
    env["SYSTEM_PROMPT_PATH"] = str(DATA / "prompts/system_prompt.txt")
    site = (env.get("SHAREPOINT_SITE_URL") or "").strip().rstrip("/")
    if site and not env.get("RAGAAS_CITATION_BASE_URL"):
        env["RAGAAS_CITATION_BASE_URL"] = f"{site}/Shared%20Documents"
    return env


def interpolate(value, env):
    def one(m):
        return env.get(m[1]) or (m[3] if m[2] == "-" else "") or ""
    return re.sub(r"\$\{(\w+)(?::([-?])([^}]*))?\}", one, str(value))


def role_env(name, env):
    """The variables roles.yaml gives this role, plus what every process needs."""
    out = {k: interpolate(v, env) for k, v in ROLES[name]["environment"].items()}
    for k in ("PATH", "LANG", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "GIT_SHA", "SPA_DIST_DIR",
              "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        if os.environ.get(k):
            out[k] = os.environ[k]
    no_proxy = ",".join(filter(None, [os.environ.get("NO_PROXY") or os.environ.get("no_proxy"), "127.0.0.1,localhost"]))
    out.update(HOME=str(RUN), TMPDIR=str(RUN), HOST="127.0.0.1", BASE_PATH=env["BASE_PATH"],
               NO_PROXY=no_proxy, no_proxy=no_proxy)
    return out


def spawn(name, command, env, stdin_text=None):
    p = subprocess.Popen(command, env=env, stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL)
    if stdin_text:
        p.stdin.write(stdin_text.encode())
        p.stdin.close()
    procs[name] = p
    log(f"started {name}")


def pg_bin(name):
    found = shutil.which(name) or next(iter(sorted(glob.glob(f"/usr/libexec/postgresql*/{name}"))), None)
    if not found:
        raise SystemExit(f"[allinone] PostgreSQL program {name} is missing from the image")
    return found


def wait_pg(env):
    for _ in range(120):
        if procs["postgres"].poll() is not None:
            break
        if subprocess.run([pg_bin("pg_isready"), "-q", "-h", str(RUN), "-U", "seengine", "-d", "postgres"], env=env).returncode == 0:
            return
        time.sleep(0.5)
    raise SystemExit("[allinone] PostgreSQL did not become ready")


def start_postgres(pgdata, env, listen):
    hba = RUN / "pg_hba.conf"
    hba.write_text("local all all trust\n" if not listen else
                   "local all all scram-sha-256\nhost all all 127.0.0.1/32 scram-sha-256\n")
    # Our own lock (see main) proves nobody else uses this directory, so a pid
    # file left by a killed container is stale.
    (pgdata / "postmaster.pid").unlink(missing_ok=True)
    spawn("postgres", [
        pg_bin("postgres"), "-D", str(pgdata), "-c", f"listen_addresses={'127.0.0.1' if listen else ''}",
        "-c", f"unix_socket_directories={RUN}", "-c", f"hba_file={hba}", "-c", "dynamic_shared_memory_type=mmap",
        "-c", "shared_buffers=64MB", "-c", "max_wal_size=128MB", "-c", "min_wal_size=32MB", "-c", "log_min_messages=warning",
    ], env)
    wait_pg(env)


def psql(env, *args, sql=None):
    subprocess.run([pg_bin("psql"), "-q", "-v", "ON_ERROR_STOP=1", "-U", "seengine", "-d", "seengine", *args],
                   env=env, check=True, text=True, input=sql)


def stop_one(name, sig=signal.SIGTERM, timeout=20):
    p = procs.pop(name, None)
    if p and p.poll() is None:
        p.send_signal(sig)
        try:
            p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def private_dir(path):
    """Kubernetes can give the whole volume to a group (fsGroup) for every new pod.
    PostgreSQL refuses a data directory its group can write, so take that back."""
    owner = path.stat().st_uid
    if owner != os.geteuid():
        raise SystemExit(f"[allinone] the database belongs to user id {owner}, but this container runs as "
                         f"{os.geteuid()}. Not starting. The data is intact.")
    path.chmod(0o700)


def prepare_database(env):
    pgdata, fresh = DATA / "pgdata", DATA / "pgdata.new"
    pgenv = {k: v for k, v in env.items() if k.startswith(("POSTGRES_", "APP_")) or k in ("PATH", "LANG")}
    pgenv.update(PGHOST=str(RUN), PGPASSWORD=env["POSTGRES_PASSWORD"], HOME=str(RUN))
    if not pgdata.exists():
        log("empty data volume: creating the database")
        shutil.rmtree(fresh, ignore_errors=True)  # an unfinished first start
        fresh.mkdir(mode=0o700)
        with tarfile.open(HERE / "pgtemplate.tar.gz") as t:
            t.extractall(fresh, filter="data")
        for d, _, _ in os.walk(fresh):
            os.chmod(d, 0o700)
        start_postgres(fresh, pgenv, listen=False)
        subprocess.run([pg_bin("psql"), "-q", "-v", "ON_ERROR_STOP=1", "-v", f"pw={env['POSTGRES_PASSWORD']}",
                        "-U", "seengine", "-d", "postgres"], env=pgenv, check=True, text=True,
                       input="ALTER ROLE seengine PASSWORD :'pw';\nCREATE DATABASE seengine;\n")
        for script in sorted((HERE / "db-init").iterdir()):
            if script.suffix == ".sql":
                psql(pgenv, "-f", str(script))
            elif script.suffix == ".sh":
                subprocess.run(["bash", str(script)], env=pgenv, check=True)
        stop_one("postgres", signal.SIGINT)
        fresh.rename(pgdata)  # only a complete database gets the final name
    private_dir(pgdata)
    start_postgres(pgdata, pgenv, listen=True)
    return pgenv


def pilot_registry_sql():
    """The table registrations, with the file ids from SHAREPOINT_FILE_IDS filled in."""
    ids = preflight.file_ids(os.environ)
    sql = (APP / "pilots/seeds/pilot-registry.template.sql").read_text()
    missing = []
    for path in sorted((APP / "dictionary/tables").glob("*.yaml")):
        spec = yaml.safe_load(path.read_text())
        slug, workbook = spec["engine"].upper().replace("-", "_"), spec["workbook"]
        if workbook not in ids:
            missing.append(workbook)
            continue
        sql = sql.replace(f"{{{{{slug}_FILE_ID}}}}", ids[workbook]).replace(f"{{{{{slug}_PATH}}}}", f"/{workbook}")
    if missing:
        raise SystemExit(f"[allinone] SHAREPOINT_FILE_IDS has no entry for: {', '.join(missing)}")
    return sql


def migrate(env, pgenv):
    menv = dict(role_env("migrate", env),
                POSTGRES_DSN_SUPERUSER=f"postgresql://seengine:{env['POSTGRES_PASSWORD']}@127.0.0.1:5432/seengine")
    subprocess.run(ROLES["migrate"]["command"], cwd=APP, env=menv, check=True, timeout=300)
    subprocess.run([sys.executable, str(HERE / "seed_roles.py")], env=menv, check=True)
    marker = DATA / ".pilot-seeded"
    if preflight.truthy(env.get("SEED_PILOT_DATA")) and not marker.exists():
        registry = pilot_registry_sql()
        psql(pgenv, "-f", str(APP / "pilots/seeds/pilot-roles.sql"))
        psql(pgenv, "-f", "-", sql=registry)
        psql(pgenv, "-f", str(APP / "pilots/seeds/daily-brief-demo.sql"))
        marker.touch()
        log("pilot roles, users and table registrations seeded")


def start_router(env):
    base = env["BASE_PATH"]
    rewrite = f"        rewrite ^{re.escape(base)}/?$ /;\n        rewrite ^{re.escape(base)}(/.*)$ $1;\n" if base else ""
    conf = (HERE / "nginx.conf.template").read_text()
    conf = conf.replace("/tmp/se/", f"{RUN}/").replace("@PORT@", os.environ.get("PORT", "8080")).replace("@REWRITE@", rewrite).replace("@BASE@", base)
    (RUN / "nginx.conf").write_text(conf)
    spawn("nginx", ["nginx", "-c", str(RUN / "nginx.conf"), "-e", "/dev/stderr"],
          {"PATH": os.environ["PATH"], "HOME": str(RUN)})


def shutdown(code):
    """Stop in order within the 30 seconds a platform normally gives. PostgreSQL goes last."""
    global stopping
    stopping = True
    log("stopping")
    apps = ["nginx", *LONG_RUNNING]
    for name in apps:
        if name in procs and procs[name].poll() is None:
            procs[name].terminate()
    deadline = time.monotonic() + 12
    for name in apps:
        stop_one(name, timeout=max(0.1, deadline - time.monotonic()))
    stop_one("valkey", timeout=4)
    stop_one("postgres", signal.SIGINT, timeout=10)  # fast, clean shutdown
    sys.exit(code)


def main():
    if preflight.main():
        sys.exit(1)
    check_memory()
    if not os.path.ismount(VOLUME):
        if not preflight.truthy(os.environ.get("ALLOW_NO_VOLUME")):
            sys.exit(f"[allinone] no volume is mounted at {VOLUME}. Not starting: every restart would erase all "
                     "data. On DeployOn, deploy with the SQLite database type and its confirmed settings.")
        log("WARNING: no volume. ALL DATA IS LOST at every restart. ALLOW_NO_VOLUME is for tests only.")
    signal.signal(signal.SIGTERM, lambda *_: stopping or shutdown(0))
    signal.signal(signal.SIGINT, lambda *_: stopping or shutdown(0))
    try:
        (DATA / "valkey").mkdir(parents=True, exist_ok=True)
        (DATA / "prompts").mkdir(exist_ok=True)
        RUN.mkdir(mode=0o700, exist_ok=True)
        lock = open(DATA / ".lock", "w")
    except OSError as e:
        sys.exit(f"[allinone] the data directory is not writable: {e}")
    for attempt in range(60):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if attempt == 0:
                log("another copy is still using the data volume, waiting")
            time.sleep(1)
    else:
        sys.exit("[allinone] another copy is running on this volume. Run exactly ONE replica (Recreate).")

    env = build_env(os.environ["PUBLIC_URL"].strip())
    prompt = DATA / "prompts/system_prompt.txt"
    if not prompt.exists():
        shutil.copyfile(APP / "pilots/seeds/system_prompt.seed.txt", prompt)
    start_router(env)
    pgenv = prepare_database(env)
    spawn("valkey", ["valkey-server", "-"], pgenv, (
        f"bind 127.0.0.1\nport 6379\ndir {DATA / 'valkey'}\nappendonly yes\nsave 60 100\n"
        f"requirepass {env['REDIS_PASSWORD']}\ndaemonize no\nauto-aof-rewrite-min-size 16mb\n"))
    migrate(env, pgenv)

    bot = preflight.truthy(os.environ.get("BOT_ENABLED"))
    for name in LONG_RUNNING:
        if name == "bot-adapter" and not bot:
            log("Webex bot is OFF (set BOT_ENABLED=true when no other copy uses the same bot)")
            continue
        spawn(name, ROLES[name]["command"], dict(role_env(name, env), PORT=str(ROLES[name]["port"])))
    log("all processes started")
    while True:
        for name, p in list(procs.items()):
            if p.poll() is not None:
                log(f"{name} stopped with code {p.returncode}: stopping the container")
                shutdown(1)
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if e.code and procs and not stopping:
            print(e.code, file=sys.stderr, flush=True)
            shutdown(1)
        raise
    except Exception as e:  # e.g. a migration failed: stop the database cleanly first
        print(f"[allinone] startup failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        shutdown(1)
