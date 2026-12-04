"""Build an isolated Compose model from the main checkout's HAL definitions."""

import json
from pathlib import Path, PurePosixPath
import re

from hal_compose import decode, escape_dollars, require
from hal_database import db_settings


DATABASE_SERVICES = {"database", "postgres", "postgresql", "oracle", "mssql", "sqlserver"}


def discover_hal(primary):
    dependencies = primary / "docker-dependencies.yml"
    generated = primary / ".docker-database.yml"
    database = generated if generated.is_file() else primary / "docker-database.yml"
    files = [database, dependencies]
    files.extend(primary / file for file in ("docker-development.yml", "docker-project.yml")
                 if (primary / file).is_file())
    if not database.is_file() or not dependencies.is_file():
        return None
    env_file = next((primary / file for file in ("variables.env", ".variables.env")
                     if (primary / file).is_file()), None)
    return {"files": files, "env": env_file}


def resolve_hal(compose, primary, worktree, discovery):
    env_file = discovery["env"]
    require(env_file is not None, "O checkout principal precisa de variables.env ou .variables.env.")
    prefix = ["compose", "--project-name", compose.project, "--project-directory", str(primary),
              "--env-file", str(env_file)]
    files = [arg for path in discovery["files"] for arg in ("-f", str(path))]
    raw = compose.docker(*prefix, *files, "config", "--no-env-resolution", "--format", "json",
                         step="Leitura dos arquivos HAL do checkout principal", capture=True)
    model = decode(raw, "Compose HAL")
    for service in model.get("services", {}).values():
        for entry in service.get("env_file", []):
            path = Path(entry["path"])
            if path == primary / "variables.env" and not path.is_file():
                entry["path"] = str(env_file)
    resolved = compose.docker(*prefix, "-f", "-", "config", "--format", "json",
                              step="Resolução das variáveis do HAL", capture=True,
                              stdin=json.dumps(escape_dollars(model)).encode())
    model = decode(resolved, "Compose HAL")
    database = isolate(model, compose.project, primary, worktree)
    compose.gateway = {"service": "hal-gateway", "port": database.pop("gatewayPort"),
                       "scheme": database.pop("gatewayScheme")}
    compose.database.update(database)
    compose.use_model(model, (worktree, primary))


def identify_engine(service, image):
    if service == "oracle" or "oracle/database" in image:
        return "oracle"
    if service in {"mssql", "sqlserver"} or "mssql/server" in image:
        return "sqlserver"
    if service in DATABASE_SERVICES or re.search(r"(?:^|/)postgres(?:ql)?(?:[:@]|$)", image):
        return "postgresql"
    return None


def db_health(engine):
    checks = {
        "postgresql": "pg_isready -q -h 127.0.0.1",
        "oracle": "lsnrctl status >/dev/null",
        "sqlserver": (
            "tool=$(command -v sqlcmd || true); "
            'if [ -z "$tool" ]; then '
            "for f in /opt/mssql-tools18/bin/sqlcmd /opt/mssql-tools/bin/sqlcmd; do "
            '[ ! -x "$f" ] || { tool=$f; break; }; done; fi; '
            'test -n "$tool" && SQLCMDPASSWORD="$$MSSQL_SA_PASSWORD" "$tool" '
            "-S 127.0.0.1 -U sa -C -b -Q 'SELECT 1' >/dev/null"
        ),
    }
    return {"test": ["CMD-SHELL", checks[engine].replace("$$", "$")],
            "interval": "3s", "timeout": "3s", "retries": 40}


def isolate(model, project, primary, worktree):
    services = model.get("services", {})
    gateway = services.get("hal-gateway")
    require(gateway is not None, "O Compose da raiz precisa declarar hal-gateway.")
    ports = {port["target"] for port in gateway.get("ports", [])}
    gateway_port = 80 if 80 in ports or not ports else 443 if 443 in ports else min(ports)
    candidates = [(key, identify_engine(key, svc.get("image", ""))) for key, svc in services.items()]
    candidates = [(key, engine) for key, engine in candidates if engine is not None]
    require(len(candidates) == 1, "O HAL precisa declarar exatamente um banco SQL no checkout principal.")
    db_name, engine = candidates[0]
    db = services[db_name]
    mount_root = {
        "postgresql": PurePosixPath("/var/lib/postgresql/data"),
        "oracle": PurePosixPath("/opt/oracle/oradata"),
        "sqlserver": PurePosixPath("/var/opt/mssql"),
    }[engine]
    data = next((mount for mount in db.get("volumes", []) if mount["type"] == "volume"
                 and (PurePosixPath(mount["target"]).is_relative_to(mount_root)
                      or mount_root.is_relative_to(PurePosixPath(mount["target"])))), None)
    require(data is not None, "O banco da raiz precisa declarar o volume de dados no Compose.")

    model["networks"] = {
        "default": {"name": f"{project}_default", "driver": "bridge", "internal": True},
        "ingress": {"name": f"{project}_ingress", "driver": "bridge"},
    }
    volumes = model.get("volumes", {})
    for key, volume in volumes.items():
        require(not volume.get("driver_opts") and volume.get("driver", "local") == "local",
                "O Compose da raiz precisa usar volumes Docker locais.")
        volumes[key] = {"name": f"{project}_{key}"}
    for key, service in services.items():
        service["networks"] = {"default": None}
        service.pop("ports", None)
        service.pop("container_name", None)
        # HAL's host aliases would escape the worktree's network.
        service.pop("extra_hosts", None)
        deploy = service.pop("deploy", None) or {}
        require(set(deploy) <= {"resources", "placement"} and not deploy.get("placement"),
                "Há uma configuração de deploy do HAL que exige um perfil explícito.")
        limits = (deploy.get("resources") or {}).get("limits") or {}
        require(set(limits) <= {"memory", "cpus"}, "Limites do HAL fora do modo automático.")
        for setting, value in (("mem_limit", limits.get("memory")), ("cpus", limits.get("cpus"))):
            if value is not None:
                service.setdefault(setting, value)
        for mount in service.get("volumes", []):
            if mount["type"] != "bind":
                continue
            source = Path(mount["source"]).resolve()
            require(source.is_relative_to(primary) and ".git" not in source.relative_to(primary).parts,
                    "Há um bind do HAL fora dos arquivos do checkout principal.")
            worktree_source = worktree / source.relative_to(primary)
            mount["source"] = str(worktree_source if worktree_source.exists() else source)
            mount["read_only"] = True
    gateway["networks"]["ingress"] = None
    gateway["ports"] = [{"target": gateway_port, "published": "0",
                         "host_ip": "127.0.0.1", "protocol": "tcp"}]
    if not db.get("healthcheck", {}).get("test"):
        db["healthcheck"] = db_health(engine)

    result = {"engine": engine, "service": db_name, "dataVolume": data["source"],
              "dataMount": PurePosixPath(data["target"]), "gatewayPort": gateway_port,
              "gatewayScheme": "https" if gateway_port == 443 else "http"}
    if engine == "postgresql":
        env = db.get("environment", {})
        hal_env = services.get("hal-config", {}).get("environment", {})
        database = env.get("DATABASE_NAME") or hal_env.get("DATABASE_NAME") or env.get("POSTGRES_DB")
        if database and database.lower() not in {"postgres", "template0", "template1"}:
            settings = db_settings(engine, {"database": database, "user": env.get("POSTGRES_USER") or "postgres"})
            result.update(target=settings, source={"service": db_name, "connection": settings})
    return result


def gateway_route(primary):
    try:
        routes = json.loads((primary / ".hal.json").read_text(encoding="utf-8")).get("routes")
    except (OSError, ValueError, AttributeError):
        return ""
    if isinstance(routes, dict) and len(routes) == 1:
        route = next(iter(routes))
        if re.fullmatch(r"[a-zA-Z0-9_-]+", route):
            return f"/{route}/"
    return ""
