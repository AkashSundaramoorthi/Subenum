# Subenum

Subenum is a Python subdomain reconnaissance tool that combines passive intelligence sources, optional active DNS discovery, wildcard pattern brute forcing, and live HTTP host probing.

> Use Subenum only against domains you own or have explicit permission to test.

## Features

- Runs 16 passive subdomain sources concurrently
- Supports multiple targets from a file
- Supports wildcard target patterns such as `*.example.com`
- Optionally performs DNS resolution, wordlist brute forcing, and AlterX permutations
- Detects wildcard DNS and skips unsafe brute-force stages
- Optionally brute-forces unmatched wildcard patterns with ffuf
- Prefilters DNS with dnsx, then probes live HTTP hosts with httpx
- Outputs sorted, deduplicated subdomain lists

## Passive Sources

Subenum queries:

- subfinder
- assetfinder
- findomain
- Chaos
- CertSpotter
- crt.sh
- HackerTarget
- RapidDNS
- Anubis
- urlscan
- Netlas
- AlienVault OTX
- Sublist3r
- TugaRecon
- DeepSubs
- GitHub subdomain discovery

Sources with missing tools, scripts, or API credentials are skipped automatically.

## Requirements

- Python 3
- `requests` Python package
- Go-based tools available in `PATH` or configured through `SUBENUM_*` variables

Core optional tools:

| Tool | Used for |
| --- | --- |
| `httpx` | Live HTTP host probing |
| `dnsx` | DNS prefiltering |
| `subfinder`, `assetfinder`, `findomain` | Passive enumeration |
| `puredns` | DNS resolution and brute forcing |
| `shuffledns` | High-concurrency brute forcing in VPS mode |
| `alterx` | Subdomain permutation generation |
| `ffuf` | Wildcard pattern brute forcing |
| `github-subdomains` | GitHub-based discovery |

Install the Python dependency:

```bash
python3 -m pip install --user requests
```

## Installation

```bash
git clone https://github.com/AkashSundaramoorthi/Subenum.git
cd Subenum
chmod +x subenum.py
```

Run directly:

```bash
./subenum.py --domain example.com
```

Or with Python:

```bash
python3 subenum.py --domain example.com
```

## Usage

```text
usage: subenum.py (-d DOMAIN | -f FILE) [--github-token TOKEN]
                  [--active] [--vps] [--wordlist FILE]
                  [--no-ffuf] [--timeout SECONDS]
```

### Single domain

```bash
./subenum.py -d example.com
```

### Multiple domains

Create a text file containing one target per line:

```text
example.com
example.org
*.example.net
```

Then run:

```bash
./subenum.py -f domains.txt
```

Lines beginning with `#` are ignored. URLs, wildcard prefixes, ports, and paths are normalized to domain names.

### Active enumeration

```bash
./subenum.py -d example.com --active --wordlist wordlist.txt
```

Active mode uses:

- `puredns` to resolve passive subdomains
- A wordlist with `puredns` or `shuffledns` for brute forcing
- `alterx` to generate permutations from high-value discovered names

If wildcard DNS is detected, brute forcing and permutation stages are skipped.

### VPS mode

```bash
./subenum.py -d example.com --active --vps --wordlist wordlist.txt
```

VPS mode increases DNS, shuffle, ffuf, and HTTP probing concurrency.

### Wildcard pattern probing

A wildcard pattern can be supplied with `-d` or in the target file:

```bash
./subenum.py -d '*.example.com'
```

If a matching host is not already discovered, Subenum uses ffuf with the supplied wordlist. Disable this stage with:

```bash
./subenum.py -d '*.example.com' --no-ffuf --wordlist wordlist.txt
```

## Configuration

### API keys

```bash
export CHAOS_KEY="your-chaos-key"
export NETLAS_KEY="your-netlas-key"
export GITHUB_TOKEN="your-github-token"
```

`GITHUB_TOKEN` can also be supplied with:

```bash
./subenum.py -d example.com --github-token "$GITHUB_TOKEN"
```

### Wordlists

Pass a wordlist directly:

```bash
./subenum.py -d example.com --active --wordlist /path/to/subdomains.txt
```

Or set it globally:

```bash
export SUBENUM_WORDLIST=/path/to/subdomains.txt
```

### Resolver files

Active DNS operations require resolver and trusted-resolver lists:

```bash
export SUBENUM_RESOLVERS=/path/to/resolvers.txt
export SUBENUM_RESOLVERS_TRUSTED=/path/to/resolvers-trusted.txt
```

### Tool overrides

Subenum looks for tools in `PATH`. Override a tool binary or script with an environment variable:

```bash
export SUBENUM_HTTPX=/path/to/httpx
export SUBENUM_DNSX=/path/to/dnsx
export SUBENUM_PUREDNS=/path/to/puredns
export SUBENUM_SHUFFLEDNS=/path/to/shuffledns
export SUBENUM_ALTERX=/path/to/alterx
export SUBENUM_FFUF=/path/to/ffuf
export SUBENUM_GITHUB-SUBDOMAINS=/path/to/github-subdomains
export SUBENUM_SUBLIST3R=/path/to/Sublist3r.py
export SUBENUM_TUGARECON=/path/to/tugarecon.py
export SUBENUM_DEEPSUBS=/path/to/deepsubs.py
```

Environment variable names are derived from tool names with uppercase letters and hyphen replacement; for example, `github-subdomains` becomes `SUBENUM_GITHUB-SUBDOMAINS` in the table above.

## Options

| Option | Description |
| --- | --- |
| `-d`, `--domain` | Enumerate a single target domain |
| `-f`, `--file` | Read targets from a text file |
| `--github-token` | Override `GITHUB_TOKEN` |
| `--active` | Run DNS resolution, brute forcing, and permutations |
| `--vps` | Use higher-concurrency VPS settings |
| `--wordlist` | Override `SUBENUM_WORDLIST` |
| `--no-ffuf` | Disable ffuf wildcard brute forcing |
| `--timeout SECONDS` | Set the per-tool timeout; default is `300` |

## Output

Subenum writes files in the directory where it is run:

| File | Description |
| --- | --- |
| `all_subs.txt` | Deduplicated subdomains found across all targets |
| `live_subs.txt` | Hosts that returned a live HTTP response |
| `<domain>.txt` | Subdomains for an individual target when using `-f` |

All subdomain files contain one hostname per line, sorted alphabetically.

To rerun only the live-host probe:

```bash
httpx -l all_subs.txt -o live_subs.txt
```

## Timeout and Signal Handling

Use `--timeout` to change the per-tool timeout:

```bash
./subenum.py -d example.com --timeout 600
```

Subenum forwards termination signals to child processes and cleans up temporary files. Partial output is retained when a tool times out.

## Error Handling

Missing tools, missing scripts, missing credentials, network failures, and timed-out tools are reported and skipped without stopping the remaining sources.
