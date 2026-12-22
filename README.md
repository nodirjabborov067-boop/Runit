# runit

Inspect a Python or Node.js project, review its setup plan, then run it in a resource-limited Docker container with one command.

## Install

Requires Python 3.10+ and Docker Desktop (or Docker Engine) running.

```sh
python -m pip install .
```

## 30-second example

```sh
runit https://github.com/pallets/flask --dry-run
runit ./my-project
```

Review the detected language, runtime, package manager, install/build/start commands, environment variable names, and port. Confirm before execution. Override uncertain decisions with `--start` and `--port`.

## Supported cases

- Python with `requirements.txt`, `pyproject.toml`, `Pipfile`, or `manage.py`; entry points include `app.py`, `main.py`, `server.py`, and `run.py`.
- Node.js with `package.json`; npm, pnpm, and Yarn lockfiles are recognized. `start`, `dev`, `serve`, and common entry files are detected. A declared build script is run before start.
- Runtime hints from `.python-version`, `runtime.txt`, `.nvmrc`, `.node-version`, and package metadata.
- Environment variable names from `.env.example`, `.env.sample`, and `.env.template`.
- Port hints for common frameworks and README/package metadata. Busy host ports use an available alternative and print the URL.
- Linux, macOS, and Windows hosts with Docker.

Detection is best effort. Unknown projects need `--start`; multi-service projects and databases are not started. Lockfiles for uv and Poetry are currently reported but installs use pip. Environment values are prompted for and passed only when entered; they are never read from the host `.env`. Do not provide secrets to code you do not trust: the container has network access.

## Security

Repository code runs inside Docker as UID 1000 with all Linux capabilities dropped, `no-new-privileges`, CPU/memory/process limits, and a read-only workspace during application start. The project source is mounted read-only. runit does not mount your home directory, host `.env`, or Docker socket. Installation and build happen in a temporary Docker volume that runit removes after the process exits.

Docker isolation is not a complete security boundary. Kernel or Docker vulnerabilities can allow escape. The container has network access, so untrusted code may contact the internet and exfiltrate any values explicitly provided to it. Resource limits do not eliminate all host impact, and secrets committed inside the repository remain visible to the container.

`--dry-run` only reads project metadata and prints a plan; it runs no repository commands. GitHub source inspection downloads a public repository archive to a temporary directory. Private repositories are not supported.

## Limitations

No GUI, cloud deployment, other languages, or multi-service orchestration. Runtime and port detection are heuristic. Installation may fail when projects require system libraries, older runtimes, or services that are not included. Cross-platform Docker behavior has not been verified on every OS.

## Development

```sh
python -m unittest discover -s tests -v
```

Licensed under the MIT License.
