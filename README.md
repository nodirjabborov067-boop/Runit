# runit

Run a Python or Node.js project from a GitHub URL or folder in a resource-limited Docker container after reviewing the detected plan.

## Install

Requires Python 3.10+; Docker is required to run projects.

```sh
python -m pip install .
```

## 30-second example

```sh
runit https://github.com/pallets/flask --dry-run
runit ./my-project
```

Review the plan and type `y` to confirm. `--dry-run` does not run installation or project commands. GitHub downloads are inspected in a temporary folder.

## Supported cases

- Python projects with `requirements.txt`, `pyproject.toml`, or `Pipfile`, and an `app.py` or `main.py` entry point.
- Node.js projects with `package.json` and an explicit `scripts.start` entry. npm, pnpm, and Yarn lockfiles are recognized.
- Required environment variable names from `.env.example` or `.env.sample`.
- Port hints from README text or package metadata.
- Linux, macOS, and Windows hosts with Docker available.

Detection is intentionally conservative. Add `app.py`/`main.py` or `scripts.start` when the entry point cannot be inferred. Python defaults to 3.12 and Node defaults to 20 when no version is specified. Python version parsing is basic. Port and environment detection are best effort.

## Security

Install and start commands run in Docker as UID 1000 with CPU, memory, and process limits. The source is mounted read-only. runit does not mount your home directory, Docker socket, or host `.env` file. It asks before running by default.

This reduces exposure but is not a complete security boundary. Docker/kernel vulnerabilities, container runtime flaws, resource pressure beyond configured limits, and network access from the container remain possible. The container has network access for dependency installation and application behavior. Review the plan and use a disposable machine for highly suspicious code.

## Limitations

No multi-service projects, other languages, cloud deployment, or GUI. GitHub archive retrieval currently assumes the default branch is `main`; private repositories are not supported. Environment values are not collected or injected, so projects that require them may fail. Port detection is heuristic and port conflicts are reported by Docker rather than pre-checked. Custom start commands are not yet configurable.

## Development

```sh
python -m unittest discover -s tests -v
```

Licensed under the MIT License.
