#!/usr/bin/env python3
import argparse
import atexit
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests

TOOL_TIMEOUT = 300
HEAVY_TIMEOUT = 1800
HTTP_TIMEOUT = 60
MAX_WORKERS = 16
UA = {"User-Agent": "Mozilla/5.0"}

CHAOS_KEY = os.environ.get("CHAOS_KEY", "")
NETLAS_KEY = os.environ.get("NETLAS_KEY", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
WORDLIST_PATH = os.environ.get("SUBENUM_WORDLIST", "")
RESOLVERS_PATH = os.environ.get("SUBENUM_RESOLVERS", "")
RESOLVERS_TRUSTED_PATH = os.environ.get("SUBENUM_RESOLVERS_TRUSTED", "")

RATES = {"normal": (100, 50), "vps": (1000, 500)}
SHUFFLE_THREADS = {"normal": 15, "vps": 500}
FFUF_THREADS = {"normal": 15, "vps": 350}
HTTPX_THREADS = 150

HIGH_VALUE = [
    "admin", "api", "dev", "staging", "stage", "test", "uat", "portal", "internal", "vpn",
    "jenkins", "grafana", "dashboard", "manage", "mgmt", "corp", "intranet", "secure", "auth",
    "login", "prod", "beta", "preprod", "gate", "gateway", "proxy", "ci", "cd",
]

COLORS = {
    "blue": "\033[94m", "green": "\033[92m", "yellow": "\033[93m", "red": "\033[91m",
    "bold": "\033[1m", "dim": "\033[2m", "reset": "\033[0m",
}
ICONS = {
    "INFO": ("ℹ", "blue"), "OK": ("✔", "green"), "WARN": ("⚠", "yellow"), "ERROR": ("✖", "red"),
}

_children = set()
_children_lock = threading.Lock()
_shutting_down = threading.Event()
_temp_dirs = []


class Skip(Exception):
    pass


def paint(text, *styles):
    return "".join(COLORS[s] for s in styles) + str(text) + COLORS["reset"]


def log(msg, level="INFO"):
    glyph, color = ICONS.get(level, ICONS["INFO"])
    ts = paint(datetime.now().strftime("%H:%M:%S"), "dim")
    print(f"{ts} {paint(glyph, color)} {msg}", flush=True)


def binary(name):
    return os.environ.get(f"SUBENUM_{name.upper()}") or shutil.which(name)


def need(name):
    path = binary(name)
    if not path:
        raise Skip(f"{name} not installed")
    return path


def script_path(name):
    path = os.environ.get(f"SUBENUM_{name}")
    if not path or not os.path.isfile(path):
        raise Skip(f"set SUBENUM_{name} to the script path")
    return path


def _register(proc):
    with _children_lock:
        _children.add(proc)


def _unregister(proc):
    with _children_lock:
        _children.discard(proc)


def _kill_tree(proc):
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _kill_all():
    with _children_lock:
        procs = list(_children)
    for p in procs:
        _kill_tree(p)


def _cleanup_dirs():
    for d in _temp_dirs:
        shutil.rmtree(d, ignore_errors=True)


def _on_signal(signum, frame):
    if _shutting_down.is_set():
        os._exit(130)
    _shutting_down.set()
    sys.stderr.write("\n")
    log(f"Caught signal {signum}, killing child processes", "WARN")
    _kill_all()
    _cleanup_dirs()
    os._exit(130)


def install_signal_handlers():
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    atexit.register(_kill_all)
    atexit.register(_cleanup_dirs)


def run(args, timeout=None, cwd=None, env=None, stdin_file=None, capture=True):
    timeout = TOOL_TIMEOUT if timeout is None else timeout
    out = ""
    proc = None
    stdin = open(stdin_file) if stdin_file else None
    try:
        proc = subprocess.Popen(
            args,
            stdin=stdin,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
        _register(proc)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out, _ = proc.communicate(timeout=5)
            except Exception:
                out = ""
            log(f"timed out after {timeout}s, keeping partial output: {os.path.basename(args[0])}", "WARN")
    except OSError as e:
        log(f"could not run {args[0]}: {e}", "WARN")
    finally:
        if proc is not None:
            _unregister(proc)
        if stdin:
            stdin.close()
    return [line.strip() for line in (out or "").splitlines() if line.strip()]


class Spinner:
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self):
        self.lock = threading.Lock()
        self.running = {}
        self.finished = []
        self.stop_event = threading.Event()
        self.thread = None
        self.tty = sys.stdout.isatty()
        self.frame = 0

    def start_tool(self, name):
        with self.lock:
            self.running[name] = time.time()
        if not self.tty:
            log(f"{paint(name, 'bold')} starting", "INFO")

    def finish_tool(self, name, count):
        with self.lock:
            started = self.running.pop(name, time.time())
            elapsed = time.time() - started
            self.finished.append((name, elapsed, count))
        if not self.tty:
            log(f"{paint(name, 'bold')} done: {paint(count, 'green' if count else 'yellow')} "
                f"subdomains ({elapsed:.0f}s)", "OK")

    def _render(self):
        with self.lock:
            running = dict(self.running)
            finished = list(self.finished)
        now = time.time()
        width = shutil.get_terminal_size((120, 24)).columns
        frame = self.FRAMES[self.frame % len(self.FRAMES)]
        self.frame += 1
        items = [f"{n}:{int(now - t)}s" for n, t in list(running.items())[:3]]
        if len(running) > 3:
            items.append(f"+{len(running) - 3}")
        text = f"  {frame}  {'  '.join(items) if items else 'waiting'}"
        if finished:
            text += "  " + "  ".join(f"{n}({c})" for n, _, c in finished[-2:])
        text = text[: width - 2]
        sys.stdout.write("\r" + text.ljust(width - 1))
        sys.stdout.flush()

    def _loop(self):
        while not self.stop_event.is_set():
            self._render()
            time.sleep(0.12)
        width = shutil.get_terminal_size((120, 24)).columns
        sys.stdout.write("\r" + " " * (width - 1) + "\r")
        sys.stdout.flush()

    def start(self):
        if self.tty:
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def summary(self):
        with self.lock:
            finished = list(self.finished)
        print()
        for name, elapsed, count in finished:
            print(f"  {paint('✔', 'green')} {paint(name.ljust(20), 'bold')} "
                  f"{paint(f'{count:4d}', 'green' if count else 'yellow')} subdomains   "
                  f"{paint(f'{elapsed:.0f}s', 'dim')}")


def clean(s):
    return s.strip().lower().lstrip("*.").rstrip(".")


def is_valid(name, domain):
    n = clean(name)
    return n == domain or n.endswith("." + domain)


def host_part(raw):
    d = raw.strip().lower()
    if not d or d.startswith("#"):
        return ""
    if "://" in d:
        d = d.split("://", 1)[1]
    if "@" in d:
        d = d.split("@", 1)[1]
    for sep in ("/", "?", "#"):
        d = d.split(sep, 1)[0]
    d = d.split(":", 1)[0]
    return d.strip(".")


def normalize_target(raw):
    d = host_part(raw)
    if "*" in d:
        d = d.rsplit("*.", 1)[1] if "*." in d else d.replace("*", "")
    return d.strip(".")


def extract_pattern(raw):
    d = host_part(raw)
    return d if "*" in d else None


def pattern_to_regex(pattern):
    return re.compile("^" + re.escape(pattern).replace(r"\*", "[^.]+") + "$")


def read_lines(path):
    if not os.path.isfile(path):
        return []
    with open(path) as f:
        return [line.strip() for line in f if line.strip()]


def write_lines(path, items):
    with open(path, "w") as f:
        f.write("\n".join(sorted(items)) + "\n")


def read_names(path, domain):
    return {clean(line) for line in read_lines(path) if is_valid(line, domain)}


def banner(domain):
    line = paint("=" * 60, "dim")
    print(f"\n{line}\n  Target : {paint(domain, 'bold')}\n{line}\n")


def stage(spinner, name, domain, fn):
    spinner.start_tool(name)
    try:
        names = {clean(n) for n in (fn() or []) if n and is_valid(n, domain)}
    except Skip as e:
        log(f"{name} skipped: {e}", "WARN")
        names = set()
    except Exception as e:
        log(f"{name} failed: {e}", "WARN")
        names = set()
    spinner.finish_tool(name, len(names))
    return names


# Passive recon

def src_subfinder(domain, workdir):
    return run([need("subfinder"), "-d", domain, "-silent", "-all", "-t", "50"])


def src_assetfinder(domain, workdir):
    return run([need("assetfinder"), "--subs-only", domain])


def src_findomain(domain, workdir):
    return run([need("findomain"), "-t", domain, "-q"])


def src_chaos(domain, workdir):
    if not CHAOS_KEY:
        raise Skip("CHAOS_KEY not set")
    if binary("chaos"):
        names = run([binary("chaos"), "-d", domain, "-silent"],
                    env={**os.environ, "PDCP_API_KEY": CHAOS_KEY})
        if names:
            return names
    r = requests.get(f"https://dns.projectdiscovery.io/dns/{domain}/subdomains",
                     headers={"Authorization": CHAOS_KEY}, timeout=HTTP_TIMEOUT)
    if r.status_code in (401, 404):
        return []
    r.raise_for_status()
    return [f"{label}.{domain}" for label in r.json().get("subdomains", []) if label]


def src_certspotter(domain, workdir):
    r = requests.get("https://api.certspotter.com/v1/issuances",
                     params={"domain": domain, "include_subdomains": "true", "expand": "dns_names"},
                     timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return [name for entry in r.json() for name in entry.get("dns_names", [])]


def src_crtsh(domain, workdir):
    r = requests.get("https://crt.sh/", params={"q": f"%.{domain}", "output": "json"},
                     headers=UA, timeout=30)
    r.raise_for_status()
    names = []
    for entry in r.json():
        names.extend(entry.get("name_value", "").split())
    return names


def src_hackertarget(domain, workdir):
    r = requests.get("https://api.hackertarget.com/hostsearch/", params={"q": domain},
                     timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return [line.split(",", 1)[0] for line in r.text.splitlines() if "," in line]


def src_rapiddns(domain, workdir):
    r = requests.get(f"https://rapiddns.io/subdomain/{domain}", params={"full": "1"},
                     headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return re.findall(rf"<td>([a-z0-9._-]+\.{re.escape(domain)})</td>", r.text, re.I)


def src_anubis(domain, workdir):
    r = requests.get(f"https://jldc.me/anubis/subdomains/{domain}", timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return [str(x) for x in r.json()]


def src_urlscan(domain, workdir):
    r = requests.get("https://urlscan.io/api/v1/search/",
                     params={"q": f"domain:{domain}", "size": 200},
                     headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return [(res.get("page") or {}).get("domain", "") for res in r.json().get("results", [])]


def src_netlas(domain, workdir):
    if not NETLAS_KEY:
        raise Skip("NETLAS_KEY not set")
    r = requests.get("https://app.netlas.io/api/domains/",
                     params={"q": f"domain:*.{domain}", "source_type": "include",
                             "start": 0, "fields": "domain"},
                     headers={"X-API-Key": NETLAS_KEY}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return [(item.get("data") or {}).get("domain", "") for item in r.json().get("items", [])]


def src_alienvault(domain, workdir):
    names = []
    for page in range(1, 51):
        r = requests.get(f"https://otx.alienvault.com/api/v1/indicators/domain/{domain}/passive_dns",
                         params={"limit": 500, "page": page}, headers=UA, timeout=20)
        if r.status_code != 200:
            break
        data = r.json()
        names.extend(e.get("hostname", "") for e in data.get("passive_dns", []))
        if not data.get("has_next"):
            break
    return names


def src_sublist3r(domain, workdir):
    path = script_path("SUBLIST3R")
    out = os.path.join(workdir, "sublist3r.txt")
    run([sys.executable, path, "-d", domain, "-o", out, "-n"], cwd=workdir, capture=False)
    return read_lines(out)


def src_tugarecon(domain, workdir):
    path = script_path("TUGARECON")
    return run([sys.executable, path, "-d", domain], cwd=workdir)


def src_deepsubs(domain, workdir):
    path = script_path("DEEPSUBS")
    return run([sys.executable, path, domain], cwd=workdir, timeout=600)


def src_github(domain, workdir):
    if not GITHUB_TOKEN:
        raise Skip("GITHUB_TOKEN not set")
    return run([need("github-subdomains"), "-d", domain, "-t", GITHUB_TOKEN, "-raw"], cwd=workdir)


PASSIVE_SOURCES = [
    ("subfinder", src_subfinder),
    ("assetfinder", src_assetfinder),
    ("findomain", src_findomain),
    ("chaos", src_chaos),
    ("certspotter", src_certspotter),
    ("crtsh", src_crtsh),
    ("hackertarget", src_hackertarget),
    ("rapiddns", src_rapiddns),
    ("anubis", src_anubis),
    ("urlscan", src_urlscan),
    ("netlas", src_netlas),
    ("alienvault", src_alienvault),
    ("sublist3r", src_sublist3r),
    ("tugarecon", src_tugarecon),
    ("deepsubs", src_deepsubs),
    ("github", src_github),
]


def enumerate_domain(domain, workdir):
    banner(domain)
    spinner = Spinner()
    spinner.start()
    names = set()
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = [
            ex.submit(stage, spinner, name, domain, (lambda f=fn: f(domain, workdir)))
            for name, fn in PASSIVE_SOURCES
        ]
        for fut in as_completed(futures):
            names |= fut.result()
    spinner.stop()
    spinner.summary()
    log(f"{paint(domain, 'bold')} — {paint(len(names), 'green')} unique subdomains (passive)", "OK")
    return names


# Active recon

def has_wildcard(domain):
    probe = f"wc-{secrets.token_hex(8)}.{domain}"
    try:
        socket.gethostbyname(probe)
        return True
    except OSError:
        return False


def resolver_paths():
    if not (RESOLVERS_PATH and RESOLVERS_TRUSTED_PATH):
        raise Skip("set SUBENUM_RESOLVERS and SUBENUM_RESOLVERS_TRUSTED")
    return RESOLVERS_PATH, RESOLVERS_TRUSTED_PATH


def wordlist_path(args):
    wl = args.wordlist or WORDLIST_PATH
    if not wl or not os.path.isfile(wl):
        raise Skip("wordlist not found, pass --wordlist or set SUBENUM_WORDLIST")
    return wl


def resolve_file(domain, in_file, out_file, rate):
    puredns = need("puredns")
    resolvers, trusted = resolver_paths()
    run([puredns, "resolve", in_file, "-r", resolvers, "--resolvers-trusted", trusted,
         "--rate-limit", str(rate[0]), "--rate-limit-trusted", str(rate[1]),
         "-w", out_file, "-q"], capture=False)


def resolve_names(domain, names, workdir, rate):
    if not names:
        return set()
    src = os.path.join(workdir, "resolve_in.txt")
    dst = os.path.join(workdir, "resolve_out.txt")
    write_lines(src, names)
    resolve_file(domain, src, dst, rate)
    return read_names(dst, domain)


def bruteforce(domain, workdir, args, rate, threads):
    wl = wordlist_path(args)
    resolvers, trusted = resolver_paths()
    out = os.path.join(workdir, "brute_out.txt")
    if args.vps and binary("shuffledns"):
        run([binary("shuffledns"), "-d", domain, "-w", wl, "-r", resolvers, "-tr", trusted,
             "-mode", "bruteforce", "-t", str(threads), "-rl", str(rate[0]),
             "-o", out, "-silent"], timeout=HEAVY_TIMEOUT, capture=False)
    else:
        puredns = need("puredns")
        run([puredns, "bruteforce", wl, domain, "-r", resolvers, "--resolvers-trusted", trusted,
             "--rate-limit", str(rate[0]), "--rate-limit-trusted", str(rate[1]),
             "-w", out, "-q"], timeout=HEAVY_TIMEOUT, capture=False)
    return read_names(out, domain)


def high_value(names, domain):
    suffix = "." + domain
    picked = set()
    for n in names:
        n = clean(n)
        if not n.endswith(suffix):
            continue
        for tok in re.split(r"[.\-]", n[: -len(suffix)]):
            tok = re.sub(r"\d+$", "", tok)
            if tok in HIGH_VALUE or any(len(k) >= 4 and tok.startswith(k) for k in HIGH_VALUE):
                picked.add(n)
                break
    return set(sorted(picked, key=lambda s: (len(s), s))[:1000])


def alterx_permute(domain, names, workdir, rate):
    alterx = need("alterx")
    hv = high_value(names, domain)
    if not hv:
        return set()
    hv_file = os.path.join(workdir, "alterx_in.txt")
    perm_file = os.path.join(workdir, "alterx_perm.txt")
    out = os.path.join(workdir, "alterx_out.txt")
    write_lines(hv_file, hv)
    run([alterx, "-silent", "-limit", "5000", "-o", perm_file], stdin_file=hv_file, capture=False)
    perms = read_lines(perm_file)
    if not perms:
        return set()
    resolve_file(domain, perm_file, out, rate)
    return read_names(out, domain) - set(names)


def ffuf_wildcard(pattern, workdir, args, threads):
    ffuf = need("ffuf")
    wl = wordlist_path(args)
    out = os.path.join(workdir, "ffuf.json")
    host = pattern.replace("*", "FUZZ", 1)
    run([ffuf, "-u", f"https://{host}/", "-w", f"{wl}:FUZZ", "-mc", "all", "-ac",
         "-t", str(threads), "-timeout", "8", "-rate", "200", "-s", "-of", "json", "-o", out],
        timeout=HEAVY_TIMEOUT, capture=False)
    if not os.path.isfile(out):
        return set()
    with open(out) as f:
        data = json.load(f)
    found = set()
    for r in data.get("results", []):
        word = (r.get("input") or {}).get("FUZZ", "")
        if word:
            found.add(clean(pattern.replace("*", word, 1)))
    return found


def active_recon(domain, passive, workdir, args):
    mode = "vps" if args.vps else "normal"
    rate = RATES[mode]
    spinner = Spinner()
    spinner.start()
    wildcard = has_wildcard(domain)
    if wildcard:
        log(f"Wildcard DNS detected on {domain}: bruteforce and permutations skipped", "WARN")
    found = set(passive)
    found |= stage(spinner, "puredns-resolve", domain,
                   lambda: resolve_names(domain, passive, workdir, rate))
    if not wildcard:
        found |= stage(spinner, "bruteforce", domain,
                       lambda: bruteforce(domain, workdir, args, rate, SHUFFLE_THREADS[mode]))
        found |= stage(spinner, "alterx", domain,
                       lambda: alterx_permute(domain, found, workdir, rate))
    spinner.stop()
    spinner.summary()
    new = found - set(passive)
    log(f"Active phase complete: {paint(len(new), 'green')} new unique subdomains", "OK")
    return new


def pattern_bruteforce(domain, subs, patterns, workdir, args):
    found = set()
    threads = FFUF_THREADS["vps" if args.vps else "normal"]
    for pat in patterns:
        rx = pattern_to_regex(pat)
        if any(rx.match(s) for s in subs):
            log(f"Pattern {paint(pat, 'bold')}: matching host already found, ffuf skipped", "OK")
            continue
        if args.no_ffuf:
            log(f"Pattern {paint(pat, 'bold')}: no match, ffuf disabled (--no-ffuf)", "WARN")
            continue
        log(f"Pattern {paint(pat, 'bold')}: no match, bruteforcing '*' with ffuf", "WARN")
        spinner = Spinner()
        spinner.start()
        found |= stage(spinner, "ffuf-wildcard", domain,
                       lambda p=pat: ffuf_wildcard(p, workdir, args, threads))
        spinner.stop()
        spinner.summary()
    return found


# Live host probing

def dnsx_prefilter(input_file, total, workdir):
    dnsx = binary("dnsx")
    if not dnsx:
        log("dnsx not found, probing full list (slower)", "WARN")
        return input_file
    log(f"Resolving {paint(total, 'bold')} hosts with dnsx before probe", "INFO")
    timeout = min(900, max(120, total // 50))
    resolved = run([dnsx, "-l", input_file, "-silent", "-t", "200", "-rl", "1000"], timeout=timeout)
    live = sorted({clean(r) for r in resolved})
    if not live:
        log("dnsx resolved 0 hosts, probing full list", "WARN")
        return input_file
    out = os.path.join(workdir, "dnsx_live.txt")
    write_lines(out, live)
    pct = round(len(live) / total * 100, 1) if total else 0
    log(f"dnsx: {paint(len(live), 'green')} / {paint(total, 'bold')} hosts resolve ({pct}%)", "OK")
    return out


def run_httpx(input_file, output_file, workdir):
    httpx = binary("httpx")
    if not httpx:
        log("httpx not found, skipping probe", "WARN")
        return -1
    total = len(read_lines(input_file))
    if total == 0:
        log("httpx input is empty, skipping probe", "WARN")
        return 0
    probe = dnsx_prefilter(input_file, total, workdir)
    live_in = len(read_lines(probe))
    if live_in == 0:
        return 0
    log(f"Probing {paint(live_in, 'bold')} hosts with httpx", "INFO")
    timeout = min(1800, max(120, live_in // 20))
    run([httpx, "-l", probe, "-o", output_file, "-t", str(HTTPX_THREADS), "-rl", "300",
         "-timeout", "5", "-retries", "1", "-silent"], timeout=timeout, capture=False)
    live = len(read_lines(output_file))
    if live == 0:
        log("httpx: 0 live hosts found", "WARN")
    else:
        pct = round(live / total * 100, 1)
        log(f"Live: {paint(live, 'green')} / {paint(total, 'bold')} ({pct}%) → {paint(output_file, 'bold')}", "OK")
    return live


def parse_args():
    p = argparse.ArgumentParser(description="Subdomain enumeration: passive sources, optional active DNS, live probing")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("-d", "--domain", help="single target domain")
    g.add_argument("-f", "--file", help="file with targets")
    p.add_argument("--github-token", default=None, help="overrides GITHUB_TOKEN")
    p.add_argument("--active", action="store_true", help="run DNS resolution, bruteforce and permutations")
    p.add_argument("--vps", action="store_true", help="use high-concurrency settings")
    p.add_argument("--wordlist", default=None, help="overrides SUBENUM_WORDLIST")
    p.add_argument("--no-ffuf", action="store_true", help="disable ffuf wildcard bruteforce")
    p.add_argument("--timeout", type=int, default=300, metavar="SECONDS",
                   help="per-tool time limit in seconds (default: 300)")
    return p.parse_args()


def load_targets(args):
    if args.domain:
        raw_lines = [args.domain]
    else:
        with open(args.file) as f:
            raw_lines = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
    domains = {}
    patterns = {}
    for raw in raw_lines:
        nd = normalize_target(raw)
        if not nd:
            continue
        domains.setdefault(nd, None)
        pat = extract_pattern(raw)
        if pat:
            plist = patterns.setdefault(nd, [])
            if pat not in plist:
                plist.append(pat)
    return list(domains), patterns, len(raw_lines)


def main():
    global TOOL_TIMEOUT, GITHUB_TOKEN
    args = parse_args()
    TOOL_TIMEOUT = args.timeout
    if args.github_token:
        GITHUB_TOKEN = args.github_token
    install_signal_handlers()

    targets, patterns, raw_count = load_targets(args)
    if not targets:
        log("No valid domains after normalization", "ERROR")
        sys.exit(1)
    if raw_count > len(targets):
        log(f"Normalized {paint(raw_count, 'bold')} input lines → {paint(len(targets), 'green')} unique targets "
            f"({paint(raw_count - len(targets), 'yellow')} duplicates or wildcards collapsed)", "INFO")

    workdir = tempfile.mkdtemp(prefix="subenum-")
    _temp_dirs.append(workdir)
    outdir = os.getcwd()
    started = datetime.now()
    everything = set()

    for domain in targets:
        subs = enumerate_domain(domain, workdir)
        if args.active:
            subs |= active_recon(domain, subs, workdir, args)
        subs |= pattern_bruteforce(domain, subs, patterns.get(domain, []), workdir, args)
        everything |= subs
        if args.file:
            path = os.path.join(outdir, f"{domain}.txt")
            write_lines(path, subs)
            log(f"Saved {paint(os.path.basename(path), 'bold')}: {paint(len(subs), 'green')} subs", "OK")

    all_path = os.path.join(outdir, "all_subs.txt")
    live_path = os.path.join(outdir, "live_subs.txt")
    write_lines(all_path, everything)
    log(f"all_subs.txt: {paint(len(everything), 'green')} unique subdomains saved", "OK")
    log(f"To resume the probe: httpx -l all_subs.txt -o live_subs.txt", "INFO")

    run_httpx(all_path, live_path, workdir)

    elapsed = int((datetime.now() - started).total_seconds())
    log(f"Total time: {paint(elapsed, 'bold')}s", "OK")


if __name__ == "__main__":
    main()
