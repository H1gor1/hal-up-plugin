#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

from hal_compose import Compose, HalError, OWNER, name, require
from hal_auto import discover_hal, gateway_route, resolve_hal
from hal_database import Database, ENGINES, container_path, db_settings, port


def git(directory, *args, required=True):
    result = subprocess.run(
        ["git", "-C", str(directory), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={key: os.environ[key] for key in ("HOME", "PATH") if key in os.environ}, check=False,
    )
    if result.returncode == 0:
        return os.fsdecode(result.stdout).rstrip("\n")
    require(not required, "Use uma worktree Git acessível.")
    return None


def private(path, *, directory=False, local_config=None):
    require(isinstance(path, (Path, str)) and Path(path).is_absolute(), "Use um caminho absoluto para arquivos privados.")
    raw = Path(path)
    resolved = raw.resolve(strict=True)
    info = resolved.stat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(raw == resolved and kind(info.st_mode), "Use caminhos privados reais e do tipo esperado, sem symlinks.")
    require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
            "Use arquivo privado 0600 e diretório privado 0700 pertencentes ao usuário atual.")
    location = resolved if directory else resolved.parent
    if local_config is not None and location.is_relative_to(local_config):
        return resolved
    require(not any(os.path.lexists(parent / ".git") for parent in (location, *location.parents))
            and git(location, "rev-parse", "--absolute-git-dir", required=False) is None,
            "Arquivos privados, estado e backups devem ficar fora de todo repositório Git.")
    return resolved


def private_file(path, *, local_config=None):
    require(isinstance(path, (Path, str)) and Path(path).is_absolute(), "Informe um caminho privado absoluto.")
    private(Path(path).parent, directory=True, local_config=local_config)
    return private(path, local_config=local_config)


def git_identity(path, *, allow_primary=False):
    worktree = Path(path).resolve(strict=True)
    require(Path(git(worktree, "rev-parse", "--show-toplevel")).resolve() == worktree,
            "Selecione a raiz de uma worktree.")
    admin = Path(git(worktree, "rev-parse", "--absolute-git-dir")).resolve()
    common = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    linked = admin.parent == common / "worktrees"
    require(allow_primary or linked, "Use uma worktree vinculada. Na raiz, continue usando hal up.")
    first = git(worktree, "worktree", "list", "--porcelain", "-z").split("\0", 1)[0]
    require(first.startswith("worktree "), "O Git não informou o checkout principal.")
    primary = Path(first.removeprefix("worktree ")).resolve(strict=True)
    primary_top = git(primary, "rev-parse", "--show-toplevel", required=False)
    require(primary_top is not None and Path(primary_top).resolve() == primary,
            "O repositório precisa de um checkout principal acessível.")
    owner = hashlib.sha256(os.fsencode(admin)).hexdigest()
    return worktree, primary, common, f"halwt-{owner[:24]}", owner, linked


def config_file(directory, value, local_config):
    require(isinstance(value, str) and value, "Informe um arquivo Compose/env privado.")
    candidate = directory / value
    require(candidate.resolve(strict=True).is_relative_to(directory), "Mantenha Compose/env na pasta de configuração.")
    return private_file(candidate, local_config=local_config)


def read_config(filename, common):
    local_config = common / "hal-isolado" if filename is None else None
    if local_config is not None:
        filename = local_config / "project.json"
        require(filename.is_file(), f"Crie a configuração do HAL no checkout principal: {filename}")
        private(local_config, directory=True, local_config=local_config)
    path = private_file(filename, local_config=local_config)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError):
        raise HalError("Configuração privada com JSON inválido.") from None
    require(isinstance(raw, dict) and set(raw) <= {
        "gitCommonDir", "rootComposeFiles", "composeFiles", "envFile", "gateway", "database"
    },
            "Campo de projeto fora do contrato.")
    if local_config is None or "gitCommonDir" in raw:
        expected = raw.get("gitCommonDir")
        require(isinstance(expected, str) and Path(expected).is_absolute()
                and common == Path(expected).resolve(strict=True),
                "Esta configuração pertence a outro projeto Git.")
    root_files = raw.get("rootComposeFiles", [])
    require(isinstance(root_files, list) and all(isinstance(item, str) and item for item in root_files),
            "Informe rootComposeFiles como lista de caminhos do checkout principal.")
    compose_files = raw.get("composeFiles")
    require(isinstance(compose_files, list) and compose_files, "Informe composeFiles em ordem.")
    gateway = raw.get("gateway")
    require(isinstance(gateway, dict) and set(gateway) == {"service", "port", "scheme"} and gateway["scheme"] in ("http", "https"),
            "Configure gateway.service, gateway.port e gateway.scheme.")
    name(gateway["service"], "Serviço do gateway inválido.")
    port(gateway["port"])
    db = raw.get("database")
    require(isinstance(db, dict) and set(db) <= {"engine", "service", "dataVolume", "dataMount", "target", "source"},
            "Configure a seção database.")
    engine = db.get("engine")
    require(isinstance(engine, str) and engine in ENGINES, "Selecione postgresql, oracle ou sqlserver.")
    db["service"] = name(db.get("service"), "Serviço do banco inválido.")
    db["dataVolume"] = name(db.get("dataVolume"), "Volume de dados inválido.")
    db["target"] = db_settings(engine, db.get("target"))
    default_mount = {"postgresql": "/var/lib/postgresql/data", "oracle": "/opt/oracle/oradata",
                     "sqlserver": "/var/opt/mssql"}[engine]
    db["dataMount"] = container_path(db.get("dataMount", default_mount))
    if engine == "sqlserver":
        require(db["target"]["dataPath"].is_relative_to(db["dataMount"]),
                "dataPath deve ficar dentro do dataMount SQL Server.")
    if "source" in db:
        source = db["source"]
        require(isinstance(source, dict) and set(source) == {"container", "connection"}, "Configure database.source.")
        source["container"] = name(source["container"], "Identificador do container de origem inválido.")
        source["connection"] = db_settings(engine, source["connection"], source=True)
    raw["dir"] = path.parent
    raw["localConfig"] = local_config
    return raw


def plan_compose(compose, config, worktree, primary):
    directory = config["dir"]
    local_config = config["localConfig"]
    files = []
    for file in config.get("rootComposeFiles", []):
        relative = Path(file)
        path = (primary / relative).resolve(strict=True)
        require(not relative.is_absolute() and path.is_relative_to(primary) and path.is_file()
                and not any(part == ".git" for part in path.relative_to(primary).parts),
                "Use arquivos Compose da raiz dentro do checkout principal.")
        files.append(path)
    files.extend(config_file(directory, file, local_config) for file in config["composeFiles"])
    env_file = config_file(directory, config.get("envFile"), local_config)
    compose.resolve(files, env_file, (worktree, directory / "assets"))


@contextmanager
def lock_project(project):
    import fcntl

    state = Path.home().resolve() / ".local" / "state" / "hal-isolado"
    require(git(state.parent if state.parent.exists() else Path.home(), "rev-parse",
                "--absolute-git-dir", required=False) is None, "Guarde o estado em um HOME fora do Git.")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(state, directory=True)
    fd = os.open(state / f"{project}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HalError("Já há uma operação nesta worktree.") from None
        yield state


def native_backup(compose, source, destination):
    require(source, "Configure database.source para backup nativo.")
    if "service" in source:
        service = source["service"]
        ids = compose.docker(
            "ps", "--no-trunc", "--quiet",
            "--filter", f"label=com.docker.compose.project.working_dir={compose.primary}",
            "--filter", f"label=com.docker.compose.service={service}",
            step="Busca do banco no checkout principal", capture=True,
        ).decode().splitlines()
        require(len(ids) == 1, "Suba o banco do HAL no checkout principal para clonar os dados.")
        container = ids[0]
    else:
        container = source["container"]
    fields = compose.docker(
        "inspect", "--type", "container", container, "--format",
        '{{.Id}} {{.State.Running}} {{index .Config.Labels "' + OWNER + '"}}',
        step="Verificação da origem", capture=True,
    ).decode().strip().split()
    require(len(fields) >= 2 and re.fullmatch(r"[0-9a-f]{64}", fields[0]) and fields[1] == "true",
            "Origem nativa inválida ou parada.")
    require(all(container != fields[0] for container, _, _ in compose.containers()),
            "Origem do backup deve ser diferente da stack de destino.")
    if compose.database["engine"] == "oracle":
        require(source["connection"]["schema"] == compose.database["target"]["archiveSchema"],
                "Schema da origem Oracle difere do archiveSchema.")
    Database(compose, fields[0], source["connection"]).backup(destination)


def refresh(compose, state, marker, arguments):
    require(all(row[2] in ("exited", "created", "dead") for row in compose.containers()),
            "Pare a stack isolada antes de atualizar a cópia.")
    with tempfile.TemporaryDirectory(prefix="refresh-", dir=state) as temporary:
        if arguments.from_source:
            archive = Path(temporary) / ("database." + compose.database["target"]["suffix"])
            native_backup(compose, compose.database.get("source"), archive)
        else:
            archive = private_file(arguments.backup_file)
        require(archive.stat().st_size > 0, "O backup está vazio.")
        fd = os.open(marker, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        try:
            service = compose.database["service"]
            compose.up(service)
            containers = compose.containers()
            target = [row[0] for row in containers if row[1:] == (service, "running")]
            require(len(target) == 1 and sum(row[2] == "running" for row in containers) == 1,
                    "A restauração exige somente um container de banco isolado ativo.")
            Database(compose, target[0], compose.database["target"]).restore(archive)
        finally:
            compose.stop()
        marker.unlink()
    print("Cópia atualizada. A stack está parada.")


def main():
    parser = argparse.ArgumentParser(description="Opera uma stack HAL isolada em uma worktree vinculada.")
    parser.add_argument("--config", help="Caminho absoluto alternativo para uso pelo terminal.")
    parser.add_argument("--worktree", default=".", help="Raiz da worktree. Padrão: diretório atual.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "plan", "up", "status", "stop"):
        actions.add_parser(action)
    source = actions.add_parser("refresh").add_mutually_exclusive_group(required=True)
    source.add_argument("--from-source", action="store_true", help="Gera e aplica backup nativo da origem configurada.")
    source.add_argument("--backup-file", help="Aplica um arquivo de backup privado já existente.")
    arguments = parser.parse_args()

    require(sys.platform in ("linux", "darwin"), "Use Linux, macOS ou um host Linux via SSH/WSL.")
    os.umask(0o077)
    action = arguments.action
    worktree, primary, common, project, owner, linked = git_identity(
        arguments.worktree, allow_primary=action == "inspect"
    )
    private_profile = arguments.config is not None or (common / "hal-isolado" / "project.json").is_file()
    discovery = discover_hal(primary) if not private_profile else None
    config = read_config(arguments.config, common) if private_profile else {
        "gateway": {"service": "hal-gateway", "port": None, "scheme": "http"},
        "database": {},
    }
    compose = Compose(config, worktree, primary, project, owner)
    if action == "inspect":
        info = {
            "primary": not linked,
            "root": str(primary),
            "mode": "profile" if private_profile else "automatic" if discovery else "missing",
            "engine": config["database"].get("engine"),
            "clone": bool(config["database"].get("source")),
            "services": [],
            "url": None,
        }
        if linked and (private_profile or discovery):
            compose.check_daemon()
            info.update(compose.status_details())
            info["hasData"] = bool(compose.docker(
                "volume", "ls", "--quiet", "--filter", f"label={OWNER}={owner}",
                step="Consulta dos volumes isolados", capture=True,
            ).strip())
            if discovery:
                if info["url"]:
                    info["url"] += gateway_route(primary)
                try:
                    resolve_hal(compose, primary, worktree, discovery)
                    info.update(engine=compose.database["engine"], clone=bool(compose.database.get("source")))
                except HalError as error:
                    info["setupError"] = str(error)
        print(json.dumps(info))
        return
    require(private_profile or discovery or action in ("status", "stop"),
            "O checkout principal não tem os arquivos Docker do HAL nem um perfil local.")

    def resolve():
        if discovery:
            resolve_hal(compose, primary, worktree, discovery)
        else:
            plan_compose(compose, config, worktree, primary)

    print(f"Projeto isolado {project}", flush=True)
    if action == "plan":
        resolve()
        print(f"Compose validado. Banco: {compose.database['engine']}.")
        return
    with lock_project(project) as state:
        compose.check_daemon()
        marker = state / f"{project}.refresh-pending"
        if action in ("up", "refresh"):
            resolve()
            compose.check_resources()
            if action == "refresh":
                require("target" in compose.database, "A clonagem deste banco precisa de um perfil local.")
                refresh(compose, state, marker, arguments)
                return
        if action == "up":
            require(not marker.exists(), "Atualização anterior incompleta. Pare a stack e repita refresh.")
            compose.up()
        if action == "stop":
            compose.stop()
        if action in ("up", "status", "stop"):
            if marker.exists():
                print("Atualização da cópia incompleta.")
            compose.status()


if __name__ == "__main__":
    try:
        main()
    except HalError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        print("Falha de leitura, de execução ou no formato da configuração. Nenhum detalhe privado foi exibido.",
              file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Operação interrompida.", file=sys.stderr)
        sys.exit(130)
