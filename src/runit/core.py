"""Static project detection and constrained Docker execution."""
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile


MAX_FILE = 1_000_000
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class Plan:
    source: str
    language: str
    runtime: str
    package_manager: str
    install: str
    start: str
    env: dict[str, str] = field(default_factory=dict)
    port: int | None = None
    warnings: list[str] = field(default_factory=list)
    build: str | None = None

    @property
    def image(self) -> str:
        return f"python:{self.runtime}-slim" if self.language == "Python" else f"node:{self.runtime}-slim"


class DetectionError(ValueError):
    """Raised when project metadata is insufficient or invalid."""


def read(path: Path, name: str) -> str:
    file = path / name
    try:
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_FILE:
            return ""
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def env_examples(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for name in (".env.example", ".env.sample", ".env.template"):
        for line in read(path, name).splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            key = key.strip()
            if sep and ENV_NAME.fullmatch(key):
                values.setdefault(key, value.strip().strip("\"'"))
    return values


def _port(text: str) -> int | None:
    match = re.search(r"(?:PORT\s*[=:]\s*|localhost:|127\.0\.0\.1:|0\.0\.0\.0:)(\d{2,5})", text, re.I)
    if match and 1 <= int(match.group(1)) <= 65535:
        return int(match.group(1))
    return None


def _node(path: Path, files: set[str], source: str, notes: list[str]) -> Plan:
    try:
        package = json.loads(read(path, "package.json"))
    except json.JSONDecodeError as exc:
        raise DetectionError(f"package.json is invalid: {exc}") from exc
    if not isinstance(package, dict):
        raise DetectionError("package.json must contain a JSON object")
    scripts = package.get("scripts") or {}
    deps = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
    if not isinstance(scripts, dict) or not isinstance(deps, dict):
        raise DetectionError("package.json scripts and dependencies must be objects")
    manager = "pnpm" if "pnpm-lock.yaml" in files else "yarn" if "yarn.lock" in files else "npm"
    if manager == "npm":
        install = "npm ci" if "package-lock.json" in files else "npm install"
        if install == "npm install":
            notes.append("No npm lockfile found; dependency versions may change between runs")
    elif manager == "pnpm":
        install = "corepack pnpm install --frozen-lockfile"
    else:
        install = "corepack yarn install --immutable" if "yarn.lock" in files else "corepack yarn install"
    pinned = read(path, ".nvmrc") or read(path, ".node-version")
    engine = str((package.get("engines") or {}).get("node", ""))
    version = next(iter(re.findall(r"\d+", pinned or engine)), "22")
    if int(version) < 18:
        notes.append(f"Requested Node.js {version} is old; using Node.js 22 may be safer")
    run = {"npm": "npm run", "pnpm": "corepack pnpm run", "yarn": "corepack yarn run"}[manager]
    script = next((candidate for candidate in ("dev", "start", "serve") if candidate in scripts), None)
    start = f"{run} {script}" if script else ""
    if not start:
        for entry in ("server.js", "index.js", "app.js"):
            if entry in files:
                start = f"node {entry}"
                break
    if not start:
        raise DetectionError("No start command detected. Add scripts.start or choose --start explicitly.")
    build = f"{run} build" if "build" in scripts and script != "dev" else None
    if "vite" in deps:
        port = 5173
        if script == "dev":
            start += " -- --host 0.0.0.0"
    elif deps.keys() & {"next", "express", "react-scripts", "fastify", "koa", "nuxt"}:
        port = 3000
    else:
        port = _port(read(path, "README.md") + json.dumps(package))
    if port is None:
        notes.append("No port detected; no host port will be published")
    return Plan(source, "Node.js", version, manager, install, start, port=port, warnings=notes, build=build)


def _python(path: Path, files: set[str], source: str, notes: list[str]) -> Plan:
    version = "3.12"
    for version_file in (".python-version", "runtime.txt"):
        match = re.search(r"\d+\.\d+", read(path, version_file))
        if match:
            version = match.group()
            break
    pyproject = read(path, "pyproject.toml")
    match = re.search(r"requires-python\s*=\s*[\"']([^\"']+)", pyproject)
    if match:
        found = re.search(r"\d+\.\d+", match.group(1))
        if found:
            version = found.group()
    if "Pipfile" in files:
        manager, install = "pipenv", "pip install pipenv && pipenv install --deploy --system"
    elif "uv.lock" in files:
        manager, install = "pip", "pip install -r requirements.txt" if "requirements.txt" in files else "pip install ."
        notes.append("uv.lock found; v0.1 currently installs with pip, so lock resolution may differ")
    elif "poetry.lock" in files:
        manager, install = "pip", "pip install -r requirements.txt" if "requirements.txt" in files else "pip install ."
        notes.append("poetry.lock found; v0.1 currently installs with pip, so lock resolution may differ")
    else:
        manager = "pip"
        install = "pip install -r requirements.txt" if "requirements.txt" in files else "pip install ."
    entry = next((name for name in ("app.py", "main.py", "server.py", "run.py") if name in files and not (path / name).is_symlink()), None)
    deps = (read(path, "requirements.txt") + pyproject).lower()
    start = ""
    port = None
    if "manage.py" in files:
        start, port = "python manage.py runserver 0.0.0.0:8000", 8000
        notes.append("Database migrations are not run automatically")
    elif entry:
        source_code = read(path, entry)
        if "streamlit" in source_code:
            start, port = f"streamlit run {entry} --server.address=0.0.0.0", 8501
        elif "FastAPI(" in source_code and "uvicorn" in deps:
            obj = re.search(r"^(\w+)\s*=\s*FastAPI\(", source_code, re.M)
            if obj:
                start, port = f"uvicorn {entry[:-3]}:{obj.group(1)} --host 0.0.0.0 --port 8000", 8000
        elif "Flask(" in source_code:
            start, port = f"flask --app {entry[:-3]} run --no-debugger --host 0.0.0.0 --port 5000", 5000
        if not start:
            start = f"python {entry}"
    if not start:
        raise DetectionError("No Python entry point detected. Add app.py/main.py or set --start explicitly.")
    if port is None:
        port = _port(read(path, "README.md") + pyproject)
    if port is None:
        notes.append("No port detected; no host port will be published")
    if "requirements.txt" in files and not read(path, "requirements.txt").strip():
        notes.append("requirements.txt is empty")
    return Plan(source, "Python", version, manager, install, start, port=port, warnings=notes)


def inspect(path: Path, source: str | None = None) -> Plan:
    if not path.is_dir():
        raise DetectionError(f"Project folder does not exist: {path}")
    files = {p.name for p in path.iterdir() if p.is_file() and not p.is_symlink()}
    notes: list[str] = []
    has_node = "package.json" in files
    has_python = bool(files & {"requirements.txt", "pyproject.toml", "Pipfile", "manage.py", "setup.py"})
    if not has_node and not has_python:
        if (path / "package.json").is_symlink() or any((path / name).is_symlink() for name in ("requirements.txt", "pyproject.toml", "Pipfile", "manage.py", "setup.py")):
            raise DetectionError("Project manifest is a symlink; symlinked manifests are not followed")
    if not has_node and not has_python:
        raise DetectionError("Could not identify a supported Python or Node.js project.")
    if has_node and has_python:
        notes.append("Both Python and Node.js project files found; Node.js was selected")
    plan = _node(path, files, source or str(path), notes) if has_node else _python(path, files, source or str(path), notes)
    plan.env = env_examples(path)
    if not plan.env:
        plan.warnings.append("No environment names found in .env.example, .env.sample, or .env.template")
    if (path / ".env").exists():
        plan.warnings.append("A host .env file exists; it will not be copied or passed to the container")
    return plan


def _github_parts(source: str) -> tuple[str, str, str | None]:
    parsed = urlparse(source)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise DetectionError("Only public https://github.com/owner/repository URLs are supported")
    parts = parsed.path.strip("/").split("/")
    if len(parts) < 2:
        raise DetectionError("Use https://github.com/owner/repository")
    branch = "/".join(parts[3:]) if len(parts) >= 4 and parts[2] == "tree" else None
    return parts[0], parts[1].removesuffix(".git"), branch


def resolve_source(source: str) -> tuple[Path, tempfile.TemporaryDirectory | None]:
    if "github.com" in source:
        owner, repo, branch = _github_parts(source)
        temp = tempfile.TemporaryDirectory(prefix="runit-")
        try:
            if branch:
                branches = [branch]
            else:
                request = Request(f"https://api.github.com/repos/{owner}/{repo}", headers={"Accept": "application/vnd.github+json", "User-Agent": "runit-cli"})
                try:
                    with urlopen(request, timeout=15) as response:
                        branches = [json.load(response).get("default_branch", "main")]
                except HTTPError:
                    page = urlopen(Request(f"https://github.com/{owner}/{repo}", headers={"User-Agent": "runit-cli"}), timeout=15).read().decode("utf-8", "replace")
                    match = re.search(r'"defaultBranch"\s*:\s*"([^" ]+)"', page)
                    if not match:
                        raise DetectionError("Could not determine the repository default branch from GitHub")
                    branches = [match.group(1)]
            error: Exception | None = None
            for candidate in branches:
                url = f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{candidate}"
                try:
                    with urlopen(Request(url, headers={"User-Agent": "runit-cli"}), timeout=30) as response:
                        data = response.read(100 * 1024 * 1024 + 1)
                    if len(data) > 100 * 1024 * 1024:
                        raise DetectionError("Repository archive exceeds the 100 MiB download limit")
                    archive = Path(temp.name) / "repo.zip"
                    archive.write_bytes(data)
                    with zipfile.ZipFile(archive) as zf:
                        root = Path(temp.name).resolve()
                        for member in zf.infolist():
                            target = (root / member.filename).resolve()
                            if root not in target.parents and target != root:
                                raise DetectionError("Repository archive contains an unsafe path")
                        zf.extractall(temp.name)
                    dirs = [p for p in Path(temp.name).iterdir() if p.is_dir()]
                    if not dirs:
                        raise DetectionError("GitHub archive did not contain a project directory")
                    return dirs[0], temp
                except HTTPError as exc:
                    error = exc
            raise DetectionError(f"Could not download GitHub repository branch: {error}")
        except (URLError, OSError, zipfile.BadZipFile) as exc:
            temp.cleanup()
            raise DetectionError(f"Could not download GitHub repository: {exc}") from exc
        except Exception:
            temp.cleanup()
            raise
    path = Path(source).expanduser().resolve()
    if not path.is_dir():
        raise DetectionError(f"Project folder does not exist: {path}")
    return path, None


def choose_host_port(port: int) -> tuple[int, str | None]:
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
        return port, None
    except OSError:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1], f"Port {port} is occupied; publishing the app on host port {sock.getsockname()[1]}."


def docker_available() -> str | None:
    if not shutil.which("docker"):
        return "Docker CLI was not found. Install Docker and start Docker Desktop."
    result = subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return None if result.returncode == 0 else "Docker is installed but its daemon is unavailable. Start Docker Desktop and retry."


def _container_base(image: str) -> list[str]:
    return ["docker", "run", "--rm", "--init", "--network", "bridge", "--memory", "1g", "--cpus", "1", "--pids-limit", "256", "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "1000:1000", "--tmpfs", "/tmp:rw,nosuid,size=256m", "--tmpfs", "/home/runit:rw,nosuid,size=128m", "-e", "HOME=/home/runit", image]


def run_container(plan: Plan, path: Path, yes: bool = False, start_override: str | None = None, port_override: int | None = None, env_values: dict[str, str] | None = None) -> int:
    port = port_override if port_override is not None else plan.port
    host_port = None
    if port:
        host_port, note = choose_host_port(port)
        if note:
            print(note)
    start = start_override or plan.start
    print("\nIsolation note: code runs as a non-root user with resource limits, no host home, no Docker socket, and no host env file. Docker/kernel escapes, network access, and malicious code inside the project remain possible.")
    if not yes and input("Run this untrusted project? [y/N] ").strip().lower() not in {"y", "yes"}:
        print("Cancelled.")
        return 1
    volume = "runit-work-" + secrets.token_hex(8)
    try:
        created = subprocess.run(["docker", "volume", "create", volume], stdout=subprocess.DEVNULL, check=False)
        if created.returncode:
            print("Could not create the temporary Docker workspace volume.")
            return created.returncode
        setup = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "-v", f"{volume}:/workspace", plan.image, "sh", "-lc", "chown -R 1000:1000 /workspace"], check=False)
        if setup.returncode:
            print("Could not prepare the temporary workspace volume.")
            return setup.returncode
        install_command = plan.install
        if plan.language == "Python":
            install_command = "python -m venv /workspace/.runit-venv && . /workspace/.runit-venv/bin/activate && " + plan.install
        elif plan.package_manager == "npm":
            install_command = "npm ci" if "package-lock.json" in {p.name for p in path.iterdir()} else "npm install"
        elif plan.package_manager == "pnpm":
            install_command = "cp -a /source/. /workspace/ && cd /workspace && corepack pnpm install --frozen-lockfile"
        elif plan.package_manager == "yarn":
            install_command = "cp -a /source/. /workspace/ && cd /workspace && corepack yarn install --immutable"
        # Copy project files as root before any repository command is executed,
        # then return ownership to the unprivileged install/build user.
        copy = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "-v", f"{path}:/source:ro", "-v", f"{volume}:/workspace", plan.image, "sh", "-lc", "cp -R /source/. /workspace/ && chown -R 1000:1000 /workspace"], check=False)
        if copy.returncode:
            print("Could not copy the project into the temporary workspace.")
            return copy.returncode
        install_command = "cd /workspace && " + install_command
        install_args = _container_base(plan.image)[:-1] + ["-v", f"{path}:/source:ro", "-v", f"{volume}:/workspace", "-w", "/workspace", plan.image, "sh", "-lc", install_command]
        installed = subprocess.run(install_args, check=False)
        if installed.returncode:
            print("Dependency installation failed. Check dependency versions, lockfiles, runtime requirements, and network access.")
            return installed.returncode
        if plan.build and plan.package_manager in {"npm", "pnpm", "yarn"}:
            build_cmd = "cd /workspace && " + plan.build
            built = subprocess.run(_container_base(plan.image)[:-1] + ["-v", f"{volume}:/workspace", "-w", "/workspace", plan.image, "sh", "-lc", build_cmd], check=False)
            if built.returncode:
                print("Project build failed. Review compiler output and the repository build instructions.")
                return built.returncode
        args = _container_base(plan.image)[:-1] + ["--read-only", "-v", f"{volume}:/workspace", "-w", "/workspace"]
        for key, value in (env_values or {}).items():
            args += ["-e", f"{key}={value}"]
        if plan.language == "Python":
            args += ["-e", "PATH=/workspace/.runit-venv/bin:/usr/local/bin:/usr/bin:/bin"]
        if host_port and port:
            args += ["-p", f"127.0.0.1:{host_port}:{port}", "-e", f"PORT={port}", "-e", "HOST=0.0.0.0"]
            print(f"App URL: http://localhost:{host_port}")
        result = subprocess.run([*args, plan.image, "sh", "-lc", start], check=False)
        if result.returncode:
            print("Application failed after dependency installation. Check the first error above for a missing module, incompatible dependency, missing environment value, or start command issue.")
        return result.returncode
    except FileNotFoundError:
        print("Docker CLI was not found. Install Docker and start its daemon.")
        return 127
    finally:
        subprocess.run(["docker", "volume", "rm", "-f", volume], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
