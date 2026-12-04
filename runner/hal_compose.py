import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess


class HalError(Exception):
    pass


NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}\Z")
OWNER = "dev.hal-isolado.owner"
BRIDGE_MODE = "com.docker.network.bridge.gateway_mode_ipv4"
SERVICE_KEYS = {
    "image", "pull_policy", "command", "entrypoint", "environment", "env_file",
    "depends_on", "networks", "volumes", "ports", "expose", "healthcheck", "init",
    "logging", "labels", "user", "working_dir", "stop_grace_period", "platform",
    "hostname", "read_only", "tmpfs", "shm_size", "ulimits", "mem_limit", "cpus",
}


def require(condition, message):
    if not condition:
        raise HalError(message)


def name(value, message):
    require(isinstance(value, str) and NAME.fullmatch(value), message)
    return value


def run(args, *, step, env, capture=False, stdin=None, input_file=None, output=None):
    result = subprocess.run(
        args,
        env=env,
        stdin=(input_file if input_file is not None else subprocess.DEVNULL) if stdin is None else None,
        input=stdin,
        stdout=subprocess.PIPE if capture else (output if output is not None else subprocess.DEVNULL),
        stderr=subprocess.DEVNULL,
        check=False,
    )
    require(result.returncode == 0, f"{step} falhou (código {result.returncode}).")
    return result.stdout


def decode(raw, step):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise HalError(f"{step} retornou JSON inválido.") from None


def escape_dollars(value):
    if isinstance(value, str):
        return value.replace("$", "$$")
    if isinstance(value, list):
        return [escape_dollars(item) for item in value]
    if isinstance(value, dict):
        return {key: escape_dollars(item) for key, item in value.items()}
    return value


def ensure_bind(mount, roots):
    require(mount.get("read_only") is True, "Binds devem ser somente leitura.")
    require(not mount.get("bind", {}).get("propagation"), "Propagação de mounts não é permitida.")
    source = Path(mount["source"]).resolve(strict=True)
    require(
        source.is_absolute() and any(source.is_relative_to(root) for root in roots)
        and (source.is_file() or source.is_dir()),
        "Bind deve apontar para arquivo ou pasta da worktree ou do diretório assets privado.",
    )
    mount["source"] = str(source)
    mount["bind"] = {"create_host_path": False}


def validate_model(model, project, owner, gateway, database, roots):
    require(set(model) <= {"name", "services", "networks", "volumes"}, "Campos globais do Compose não suportados.")
    require(model.get("name") == project, "Identidade incorreta no modelo Compose.")
    networks = model.get("networks", {})
    require(set(networks) == {"default", "ingress"}, "Declare apenas a rede default e a ingress.")
    for key, network in networks.items():
        mode = "isolated" if key == "default" else "nat"
        require(
            network.get("name") == f"{project}_{key}" and network.get("driver") == "bridge"
            and bool(network.get("internal")) == (key == "default") and not network.get("ipam")
            and network.get("driver_opts", {BRIDGE_MODE: mode}) == {BRIDGE_MODE: mode}
            and set(network) <= {"name", "driver", "internal", "ipam", "driver_opts"},
            "A rede default deve ser bridge interna e a ingress bridge comum, ambas com nomes gerados.",
        )
        network["driver_opts"] = {BRIDGE_MODE: mode}
        network["labels"] = {OWNER: owner}
    volumes = model.get("volumes", {})
    for key, volume in volumes.items():
        name(key, "Nome de volume inválido.")
        require(
            volume == {"name": f"{project}_{key}"} or volume == {"name": f"{project}_{key}", "driver": "local"},
            "Declare volumes locais vazios, sem nomes fixos, opções de driver ou referências externas.",
        )
        volume["labels"] = {OWNER: owner}
    services = model["services"]
    require(gateway["service"] in services, "Serviço do gateway ausente no Compose.")
    require(database["service"] in services, "Serviço do banco ausente no Compose.")
    require(database["service"] != gateway["service"], "Banco e gateway devem ser serviços distintos.")
    expected_port = gateway["port"]
    for key, service in services.items():
        name(key, "Nome de serviço inválido.")
        require(set(service) <= SERVICE_KEYS, "Campo de serviço do Compose fora do contrato do piloto.")
        require(service.get("image"), "Todos os serviços precisam de uma imagem pronta.")
        expected_networks = {"default": None}
        if key == gateway["service"]:
            expected_networks["ingress"] = None
        require(service.get("networks") == expected_networks, "Somente o gateway pode usar a rede ingress.")
        require("env_file" not in service, "Arquivos env não resolvidos no modelo Compose.")
        for mount in service.get("volumes", []):
            if mount["type"] == "bind":
                ensure_bind(mount, roots)
            else:
                require(
                    mount["type"] == "volume" and mount.get("source") in volumes,
                    "Use apenas volumes declarados pelo projeto ou binds somente leitura.",
                )
                require(
                    set(mount.get("volume", {})) <= {"nocopy"},
                    "Opção de volume fora do contrato.",
                )
        ports = service.get("ports", [])
        if key == gateway["service"]:
            require(
                len(ports) == 1 and ports[0].get("target") == expected_port
                and ports[0].get("host_ip") == "127.0.0.1"
                and ports[0].get("protocol") == "tcp"
                and str(ports[0].get("published", "0")) == "0",
                "O gateway deve publicar uma porta TCP dinâmica apenas em 127.0.0.1.",
            )
        else:
            require(not ports, "Somente o gateway pode publicar portas.")
        service.setdefault("labels", {})[OWNER] = owner
        service["logging"] = {"driver": "none"}
    db_service = services[database["service"]]
    db_health = db_service.get("healthcheck", {})
    require(db_health.get("test") and db_health["test"][0] != "NONE", "O banco exige healthcheck ativo.")
    data_mount = str(database["dataMount"])
    mounts = db_service.get("volumes", [])
    require(any(mount.get("source") == database["dataVolume"] and mount["target"] == data_mount
                and not mount.get("read_only") for mount in mounts),
            "O banco exige dataVolume gravável no caminho dataMount.")
    require(all(mount["target"] == data_mount or not PurePosixPath(mount["target"]).is_relative_to(database["dataMount"])
                for mount in mounts), "O volume do banco não pode ser encoberto por outro mount.")
    if database["engine"] == "postgresql":
        pgdata = PurePosixPath(db_service.get("environment", {}).get("PGDATA", data_mount) or "")
        require(pgdata.is_relative_to(database["dataMount"]) and ".." not in pgdata.parts,
                "PGDATA deve ficar dentro de dataMount.")
    require(
        all(mount.get("source") != database["dataVolume"]
            for key, service in services.items() if key != database["service"]
            for mount in service.get("volumes", [])),
        "Somente o banco pode montar dataVolume.",
    )


class Compose:
    def __init__(self, config, worktree, primary, project, owner):
        self.project = project
        self.owner = owner
        self.primary = primary
        self.gateway = config["gateway"]
        self.database = config["database"]
        self.env = {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_CONFIG") if key in os.environ}
        self.env.update(
            HAL_ISOLATED_WORKTREE=str(worktree),
            HAL_ISOLATED_PRIMARY=str(primary),
            HAL_ISOLATED_PROJECT=project,
        )
        self.prefix = ["compose", "--project-directory", str(worktree), "--project-name", project]

    def resolve(self, compose_files, env_file, roots):
        files = [arg for path in compose_files for arg in ("-f", str(path))]
        model = decode(self.docker(*self.prefix, "--env-file", str(env_file), *files, "config", "--format", "json",
                                   step="Resolução do Compose", capture=True), "Compose")
        self.use_model(model, roots)

    def use_model(self, model, roots):
        validate_model(model, self.project, self.owner, self.gateway, self.database, roots)
        self.snapshot = json.dumps(escape_dollars(model)).encode()
        self.volumes = tuple(volume["name"] for volume in model.get("volumes", {}).values())
        self.networks = tuple(network["name"] for network in model["networks"].values())
        self.services = frozenset(model["services"])
        self.compose("config", "--quiet", step="Validação do snapshot Compose")

    def docker(self, *args, step, capture=False, stdin=None, input_file=None, output=None):
        return run(["docker", *args], step=step, env=self.env, capture=capture, stdin=stdin,
                   input_file=input_file, output=output)

    def compose(self, *args, step, capture=False):
        return self.docker(*self.prefix, "--env-file", os.devnull, "-f", "-", *args,
                           step=step, capture=capture, stdin=self.snapshot)

    def check_daemon(self):
        raw = self.docker("context", "inspect", "--format", "{{json .Endpoints.docker.Host}}",
                          step="Leitura do contexto Docker", capture=True)
        require(decode(raw, "Contexto Docker").startswith("unix://"), "Use um daemon Docker local via socket Unix.")

    def check_resources(self):
        version = self.docker("version", "--format", "{{.Server.Version}}",
                              step="Verificação da versão do Docker Engine", capture=True)
        match = re.match(rb"([0-9]+)\.", version)
        require(match and int(match[1]) >= 28, "Use Docker Engine 28 ou superior para publicar em loopback.")
        for kind, names in (("network", self.networks), ("volume", self.volumes)):
            for resource in names:
                existing = self.docker(kind, "ls", "--filter", f"name={resource}", "--format", "{{.Name}}",
                                       step="Leitura dos recursos Docker", capture=True).decode().splitlines()
                if resource in existing:
                    owner = self.docker(kind, "inspect", resource, "--format",
                                        '{{index .Labels "' + OWNER + '"}}',
                                        step="Verificação do recurso Docker", capture=True).decode().strip()
                    require(owner == self.owner, "Há um recurso Docker com o mesmo nome e outro proprietário.")
        require(all(service in self.services or state in {"exited", "created", "dead"}
                    for _, service, state in self.containers()),
                "Há serviços ativos da configuração anterior. Pare a stack antes de reaplicar.")

    def containers(self):
        raw = self.docker("ps", "--all", "--no-trunc", "--filter",
                          f"label=com.docker.compose.project={self.project}", "--format",
                          '{{.ID}} {{.Label "com.docker.compose.service"}} {{.State}} {{.Label "' + OWNER + '"}}',
                          step="Consulta dos containers", capture=True)
        containers = []
        for line in raw.decode().splitlines():
            fields = line.split()
            require(len(fields) == 4 and fields[3] == self.owner, "Container Compose sem o proprietário esperado.")
            container, service, state, _owner = fields
            require(re.fullmatch(r"[0-9a-f]{64}", container) and NAME.fullmatch(service),
                    "Identidade de container inválida.")
            require(state in {"created", "restarting", "running", "removing", "paused", "exited", "dead"},
                    "Estado de container desconhecido.")
            containers.append((container, service, state))
        return containers

    def up(self, *services):
        args = ("--no-deps", *services) if services else ()
        self.compose("up", "--detach", "--wait", "--wait-timeout", "180", *args, step="Subida da stack")

    def stop(self):
        active = [container for container, _service, state in self.containers()
                  if state in {"running", "restarting", "paused"}]
        if active:
            self.docker("stop", *active, step="Parada da stack")

    def status_details(self):
        containers = self.containers()
        result = {
            "services": [{"name": service, "state": state}
                         for _, service, state in sorted(containers, key=lambda row: row[1])],
            "url": None,
        }
        gateways = [container for container, service, state in containers
                    if service == self.gateway["service"] and state == "running"]
        if gateways:
            require(len(gateways) == 1, "Gateway duplicado.")
            target = self.gateway["port"]
            args = (f"{target}/tcp",) if target else ()
            raw = self.docker("port", gateways[0], *args, step="Consulta da porta do gateway", capture=True)
            endpoint = raw.decode().strip()
            scheme = self.gateway["scheme"]
            if not target:
                port, separator, endpoint = endpoint.partition(" -> ")
                require(separator and re.fullmatch(r"[0-9]+/tcp", port), "Endpoint do gateway inesperado.")
                scheme = "https" if port == "443/tcp" else "http"
            require(re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", endpoint), "Endpoint do gateway inesperado.")
            result["url"] = f"{scheme}://{endpoint}"
        return result

    def status(self):
        result = self.status_details()
        for service in result["services"]:
            print(f"{service['name']} {service['state']}")
        if not result["services"]:
            print("Stack ainda sem containers.")
        if result["url"]:
            print(f"Gateway {result['url']}")
