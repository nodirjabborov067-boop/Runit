"""Conservative project inspection and isolated Docker execution."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile


@dataclass
class Plan:
    source: str
    language: str
    runtime: str
    package_manager: str
    install: str
    start: str
    env: list[str]
    port: int | None
    warnings: list[str]
    build: str | None = None


class DetectionError(ValueError):
    """Raised when project metadata is insufficient or invalid."""


def _read(path: Path, name: str) -> str:
    try:
        return (path / name).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _port_hint(text: str) -> int | None:
    match = re.search(r"(?:PORT\s*[=:]\s*|localhost:|127\.0\.0\.1:|0\.0\.0\.0:)(\d{2,5})", text, re.I)
    if match and 1 <= int(match.group(1)) <= 65535:
        return int(match.group(1))
    return None


def inspect(path: Path, source: str | None = None) -> Plan:
    files = {p.name for p in path.iterdir() if p.is_file()}
    warnings: list[str] = []
    if "package.json" in files:
        language = "Node.js"
        try:
            package = json.loads(_read(path, "package.json"))
        except json.JSONDecodeError as exc:
            raise DetectionError(f"package.json is invalid: {exc}") from exc
        if not isinstance(package, dict):
            raise DetectionError("package.json must contain a JSON object")
        scripts = package.get("scripts", {})
        start = scripts.get("start") if isinstance(scripts, dict) else None
        if not isinstance(start, str) or not start.strip():
            raise DetectionError("Node project has no scripts.start; refusing to guess a start command.")
        engines = package.get("engines", {})
        node_requirement = engines.get("node", "20") if isinstance(engines, dict) else "20"
        versions = re.findall(r"\d+(?:\.\d+)?", str(node_requirement))
        runtime = versions[0] if versions else "20"
        manager = "pnpm" if "pnpm-lock.yaml" in files else "yarn" if "yarn.lock" in files else "npm"
        if manager == "npm" and "package-lock.json" not in files:
            warnings.append("No package-lock.json found; npm install will resolve dependencies without a frozen lockfile")
        install = {"npm": "npm install", "pnpm": "corepack pnpm install --frozen-lockfile", "yarn": "corepack yarn install --immutable"}[manager]
        command = "npm run start" if manager == "npm" else f"{manager} start"
        build = f"{manager} run build" if isinstance(scripts, dict) and scripts.get("build") else None
        metadata = json.dumps(package)
    elif "pyproject.toml" in files or "requirements.txt" in files or "Pipfile" in files:
        language = "Python"
        requirements = _read(path, "requirements.txt")
        pyproject = _read(path, "pyproject.toml")
        runtime = "3.12"
        for version_file in (".python-version", "runtime.txt"):
            version_value = _read(path, version_file).strip()
            version_match = re.search(r"(?:python[- ]?)?(\d+\.\d+)", version_value, re.I)
            if version_match:
                runtime = version_match.group(1)
                break
        match = re.search(r"requires-python\s*=\s*[\"']([^\"']+)", pyproject)
        if match:
            nums = re.findall(r"\d+(?:\.\d+)?", match.group(1))
            if nums:
                runtime = nums[0]
        manager = "pipenv" if "Pipfile" in files else "pip"
        if "app.py" in files:
            command = "python app.py"
        elif "main.py" in files:
            command = "python main.py"
        elif "pyproject.toml" in files:
            # Package entry points cannot be safely inferred from arbitrary TOML.
            raise DetectionError("Python package found but no app.py/main.py entry point. Add an explicit runit.json configuration.")
        else:
            raise DetectionError("Python project found but no app.py/main.py entry point. Add an explicit runit.json configuration.")
        if manager == "pipenv":
            install = "pip install pipenv && pipenv install --deploy --system"
        elif "requirements.txt" in files:
            install = "pip install -r requirements.txt"
            if not requirements.strip():
                warnings.append("requirements.txt is empty")
        else:
            install = "pip install ."
        metadata = pyproject + "\n" + requirements
        build = None
    else:
        raise DetectionError("Could not identify a supported Python or Node.js project.")
    env_text = _read(path, ".env.example") or _read(path, ".env.sample") or _read(path, ".env.template")
    env = [line.split("=", 1)[0].strip() for line in env_text.splitlines() if line.strip() and not line.lstrip().startswith("#") and "=" in line]
    if (path / ".env").exists():
        warnings.append(".env exists; host values are intentionally not copied into the container")
    if not env:
        warnings.append("No environment names found in .env.example, .env.sample, or .env.template")
    port = _port_hint(_read(path, "README.md") + "\n" + metadata)
    if port is None:
        warnings.append("No port detected; the app will run without a published host port")
    return Plan(source or str(path), language, runtime, manager, install, command, env, port, warnings, build)


def _github_parts(source: str) -> tuple[str, str, str | None]:
    parsed = urlparse(source)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise DetectionError("Only public https://github.com/owner/repository URLs are supported")
    parts = parsed.path.strip("/").split("/")
    if len(parts) < 2:
        raise DetectionError("Use https://github.com/owner/repository")
    owner, repo = parts[0], parts[1].removesuffix(".git")
    branch = None
    if len(parts) >= 4 and parts[2] == "tree":
        branch = "/".join(parts[3:])
    return owner, repo, branch


def resolve_source(source: str) -> tuple[Path, tempfile.TemporaryDirectory | None]:
    if "github.com" in source:
        owner, repo, branch = _github_parts(source)
        temp = tempfile.TemporaryDirectory(prefix="runit-")
        try:
            if branch:
                branches = [branch]
            else:
                api = f"https://api.github.com/repos/{owner}/{repo}"
                request = Request(api, headers={"Accept": "application/vnd.github+json", "User-Agent": "runit-cli"})
                try:
                    with urlopen(request, timeout=15) as response:
                        branches = [json.load(response).get("default_branch", "main")]
                except HTTPError:
                    page = urlopen(Request(f"https://github.com/{owner}/{repo}", headers={"User-Agent": "runit-cli"}), timeout=15).read().decode("utf-8", "replace")
                    match = re.search(r'"defaultBranch"\s*:\s*"([^" ]+)"', page)
                    if not match:
                        raise DetectionError("Could not determine the repository default branch from GitHub")
                    branches = [match.group(1)]
            error = None
            for candidate in branches:
                archive_url = f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{candidate}"
                try:
                    request = Request(archive_url, headers={"User-Agent": "runit-cli"})
                    with urlopen(request, timeout=30) as response:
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


def choose_host_port(port: int) -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        return port


def run_container(plan: Plan, path: Path, yes: bool = False) -> int:
    image = f"python:{plan.runtime}-slim" if plan.language == "Python" else f"node:{plan.runtime}-slim"
    args = ["docker", "run", "--rm", "--network", "bridge", "--memory", "1g", "--cpus", "1", "--pids-limit", "256", "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "1000:1000", "--tmpfs", "/tmp:rw,nosuid,size=128m", "--tmpfs", "/home/runit:rw,nosuid,size=128m", "--env", "HOME=/home/runit", "-v", f"{path}:/workspace:ro", "-w", "/workspace"]
    if plan.port:
        try:
            host_port = choose_host_port(plan.port)
        except OSError:
            host_port = 0
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                host_port = sock.getsockname()[1]
            print(f"Port {plan.port} is busy; using host port {host_port} mapped to container port {plan.port}.")
        args += ["-p", f"127.0.0.1:{host_port}:{plan.port}"]
    if not yes:
        print("Security note: Docker reduces access to your host, but kernel/runtime bugs and network access remain possible.")
        if input("Run this untrusted project? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Cancelled.")
            return 1
    volume = "runit-deps-" + secrets.token_hex(8)
    try:
        init = subprocess.run(["docker", "volume", "create", volume], capture_output=True, text=True)
        if init.returncode:
            print("Could not create a temporary Docker volume. Check Docker permissions and available disk space.")
            return init.returncode
        owner_setup = subprocess.run(["docker", "run", "--rm", "--user", "0:0", "-v", f"{volume}:/deps", image, "sh", "-lc", "mkdir -p /deps && chown -R 1000:1000 /deps"], check=False)
        if owner_setup.returncode:
            print("Could not prepare the temporary dependency volume for the unprivileged user.")
            return owner_setup.returncode
        dependency_path = "/deps"
        if plan.language == "Python":
            install_cmd = f"PYTHONUSERBASE=/deps pip install --user -r requirements.txt" if "requirements.txt" in {p.name for p in path.iterdir()} else "PYTHONUSERBASE=/deps pip install --user ."
            dependency_path = "/deps"
        elif plan.package_manager == "npm":
            install_cmd = "mkdir -p /deps/node_modules && cp package.json /deps/package.json && if [ -f package-lock.json ]; then cp package-lock.json /deps/package-lock.json; fi && cd /deps && npm install"
            dependency_path = "/deps"
        elif plan.package_manager == "pnpm":
            install_cmd = "corepack pnpm install --dir /workspace --store-dir /deps/store --frozen-lockfile"
            dependency_path = "/workspace/node_modules"
        elif plan.package_manager == "yarn":
            install_cmd = "corepack yarn install --immutable --modules-folder /deps/node_modules"
        build = subprocess.run(["docker", "run", "--rm", "--network", "bridge", "--memory", "1g", "--cpus", "1", "--pids-limit", "256", "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "1000:1000", "--tmpfs", "/tmp:rw,nosuid,size=256m", "--tmpfs", "/home/runit:rw,nosuid,size=256m", "-e", "HOME=/home/runit", "-e", "PYTHONUSERBASE=/deps", "-v", f"{path}:/workspace:ro", "-v", f"{volume}:/deps", "-w", "/workspace", image, "sh", "-lc", install_cmd], check=False)
        if build.returncode:
            print("Dependency installation failed. Check the package manifest, lockfile, runtime version, and network access.")
            return build.returncode
        if plan.build:
            build_args = ["docker", "run", "--rm", "--network", "bridge", "--memory", "1g", "--cpus", "1", "--pids-limit", "256", "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "1000:1000", "--tmpfs", "/tmp:rw,nosuid,size=256m", "--tmpfs", "/home/runit:rw,nosuid,size=256m", "-e", "HOME=/home/runit", "-v", f"{path}:/source:ro", "-v", f"{volume}:/workspace", "-w", "/workspace"]
            copy_and_build = "cp -a /source/. /workspace/ && " + plan.build
            if plan.language == "Node.js":
                build_args += ["-e", "NODE_PATH=/deps/node_modules"]
            build_result = subprocess.run([*build_args, image, "sh", "-lc", copy_and_build], check=False)
            if build_result.returncode:
                print("The project build step failed. Check compiler output and project build instructions.")
                return build_result.returncode
        run_args = ["docker", "run", "--rm", "--network", "bridge", "--memory", "1g", "--cpus", "1", "--pids-limit", "256", "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--user", "1000:1000", "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", "--tmpfs", "/home/runit:rw,nosuid,size=64m", "-e", "HOME=/home/runit", "-v", f"{path}:/source:ro", "-w", "/workspace"]
        if plan.build:
            run_args += ["-v", f"{volume}:/workspace:ro"]
        else:
            run_args += ["--tmpfs", "/workspace:rw,nosuid,size=64m", "-v", f"{volume}:{dependency_path}:ro"]
        if plan.language == "Python":
            run_args += ["-e", "PYTHONUSERBASE=/deps"]
        if plan.language == "Node.js":
            run_args += ["-e", "NODE_PATH=/deps/node_modules"]
        if plan.port:
            run_args += ["-p", f"127.0.0.1:{host_port}:{plan.port}"]
        start_command = "cp -a /source/. /workspace/ && " + plan.start if plan.build else f"mkdir -p /workspace && cp -a /source/. /workspace/ && cd /workspace && {plan.start}"
        result = subprocess.run([*run_args, image, "sh", "-lc", start_command], check=False)
        if result.returncode:
            print("The application failed after dependencies installed. Likely causes include incompatible or unpinned dependencies, a missing environment value, or an invalid start command. Review the first traceback above and the project's setup documentation.")
        return result.returncode
    except FileNotFoundError:
        print("Docker CLI was not found. Install Docker and start its daemon.")
        return 127
    finally:
        subprocess.run(["docker", "volume", "rm", "-f", volume], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
