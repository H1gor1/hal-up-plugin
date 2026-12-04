"""Prova o contrato com um Git temporário. --live exige imagens públicas já em cache."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener


PACKAGE = Path(__file__).resolve().parents[1]
OWNER = "dev.hal-isolado.owner"


def run(*args, env=None, expected=0):
    result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert result.returncode == expected, (args[:3], result.returncode, result.stdout, result.stderr)
    return result.stdout


def write(path, value):
    path.write_text(value, encoding="utf-8")


def configs():
    yield "postgresql", {"database": "app"}
    yield "oracle", {
        "database": "APP_PDB", "user": "IMPORTER", "schema": "APP", "directory": "HAL_STAGE",
        "stagePath": "/opt/oracle/hal-stage",
    }
    yield "sqlserver", {
        "database": "app", "stagePath": "/var/opt/mssql/hal-stage", "dataPath": "/var/opt/mssql/data",
        "files": {"app": "data", "app_log": "log"},
    }


def cleanup(env, projects):
    for project, owner in projects.items():
        for resource, commands in (("container", ("rm", "-f")), ("network", ("rm",)), ("volume", ("rm",))):
            args = ("--all",) if resource == "container" else ()
            ids = run("docker", resource, "ls", *args, "--quiet", "--filter", f"label={OWNER}={owner}",
                      env=env).splitlines()
            for resource_id in ids:
                labels_path = ".Config.Labels" if resource == "container" else ".Labels"
                observed = run("docker", resource, "inspect", "--format",
                               '{{index ' + labels_path + ' "' + OWNER + '"}}', resource_id, env=env).strip()
                assert observed == owner, project
                run("docker", resource, *commands, resource_id, env=env)


def live_proof(env, hal, git_dir, work_a, work_b, scratch, config_dir, postgres_image):
    for image in ("nginx:alpine", postgres_image):
        run("docker", "image", "inspect", "--format", "{{.Id}}", image, env=env)
    projects = {}
    for work in (work_a, work_b):
        admin = Path(run("git", "-C", str(work), "rev-parse", "--absolute-git-dir", env=env).strip()).resolve()
        owner = hashlib.sha256(os.fsencode(admin)).hexdigest()
        project = f"halwt-{owner[:24]}"
        assert admin.parent == git_dir / "worktrees"
        assert not run("docker", "ps", "--all", "--quiet", "--filter",
                       f"label=com.docker.compose.project={project}", env=env)
        for resource, suffix in (("network", "_default"), ("network", "_ingress"), ("volume", "_dbdata")):
            names = run("docker", resource, "ls", "--filter", f"name={project}{suffix}",
                        "--format", "{{.Name}}", env=env).splitlines()
            assert project + suffix not in names
        projects[project] = owner
    first, second = projects

    def db_id(project):
        return run("docker", "ps", "--quiet", "--no-trunc",
                   "--filter", f"label=com.docker.compose.project={project}",
                   "--filter", "label=com.docker.compose.service=db", env=env).strip()

    def sql(project, statement):
        return run("docker", "exec", db_id(project), "psql", "-U", "postgres", "-d", "app",
                   "-Atq", "-v", "ON_ERROR_STOP=1", "-c", statement, env=env).strip()

    def endpoint(output):
        return re.search(r"Gateway (http://127\.0\.0\.1:[0-9]+)", output)[1]

    collision = run("docker", "network", "create", f"{first}_ingress", env=env).strip()
    try:
        assert "outro proprietário" in hal(work_a, "up", expected=1)
    finally:
        run("docker", "network", "rm", collision, env=env)

    try:
        a = endpoint(hal(work_a, "up"))
        b = endpoint(hal(work_b, "up"))
        assert a != b
        for project in (first, second):
            logging = run("docker", "inspect", "--format", "{{.HostConfig.LogConfig.Type}}", db_id(project), env=env)
            assert logging.strip() == "none"
            assert not run("docker", "port", db_id(project), env=env)
        opener = build_opener(ProxyHandler({}))
        for url in (a, b):
            with opener.open(url, timeout=5) as response:
                assert response.status == 200
        sql(first, "create table fixture (id int); insert into fixture values (42)")
        assert sql(second, "select to_regclass('public.fixture')") == ""
        archive = scratch / "fixture.dump"
        with archive.open("xb") as output:
            subprocess.run(["docker", "exec", db_id(first), "pg_dump", "-U", "postgres", "-Fc", "app"],
                           env=env, stdout=output, stderr=subprocess.DEVNULL, check=True)
        original = (config_dir / "compose.yaml").read_text()
        write(config_dir / "compose.yaml", "compose inválido temporário")
        hal(work_b, "stop")
        write(config_dir / "compose.yaml", original)
        assert "running" in hal(work_a, "status")
        assert "exited" in hal(work_b, "status")
        hal(work_b, "up")
        assert sql(second, "select to_regclass('public.fixture')") == ""
        hal(work_b, "stop")
        hal(work_b, "refresh", "--backup-file", str(archive))
        hal(work_b, "up")
        assert sql(second, "select id from fixture") == "42"
        sql(first, "update fixture set id = 57")
        assert sql(second, "select id from fixture") == "42"
        hal(work_b, "stop")
        config = config_dir / "project.json"
        current = json.loads(config.read_text())
        current["database"]["source"] = {"container": f"{first}-db-1", "connection": {"database": "app"}}
        write(config, json.dumps(current))
        hal(work_b, "refresh", "--from-source")
        hal(work_b, "up")
        assert sql(second, "select id from fixture") == "57"
        hal(work_b, "stop")
        hal(work_b, "up")
        assert sql(second, "select id from fixture") == "57"
        assert sql(first, "select id from fixture") == "57"
        hal(work_b, "stop")
        invalid = scratch / "invalid.dump"
        write(invalid, "arquivo inválido")
        assert "Leitura do catálogo PostgreSQL" in hal(work_b, "refresh", "--backup-file", str(invalid), expected=1)
        assert "incompleta" in hal(work_b, "status")
        assert "Atualização anterior incompleta" in hal(work_b, "up", expected=1)
        hal(work_b, "refresh", "--backup-file", str(archive))
        hal(work_b, "up")
        assert sql(second, "select id from fixture") == "42"
        print("Docker real: gateways, isolamento, rótulos, parada/reuso, restore por arquivo e nativo, recuperação.")
    finally:
        cleanup(env, projects)


def automatic_proof(env, hal, primary, worktree, config_dir, image, secret):
    config_dir.rename(config_dir.with_name("manual-profile"))
    (primary / ".variables.env").write_text(f"PILOT_DB_PASSWORD='{secret}'\n")
    (primary / ".hal.json").write_text('{"routes":{"compras":"http://localhost"}}')
    (primary / "docker-database.yml").write_text(f"""services:
  database:
    image: {image}
    env_file: [variables.env]
    environment:
      POSTGRES_DB: app
      POSTGRES_PASSWORD: ${{PILOT_DB_PASSWORD}}
    ports: ['5432:5432']
    volumes: [pg:/var/lib/postgresql/data]
volumes:
  pg: {{}}
networks:
  default: {{external: true, name: siganet}}
""")
    (primary / "docker-dependencies.yml").write_text("""services:
  hal-gateway:
    image: nginx:alpine
    ports: ['80:80']
""")
    main_info = json.loads(hal(primary, "inspect"))
    pending = json.loads(hal(worktree, "inspect"))
    assert main_info["primary"] and main_info["mode"] == "automatic"
    assert pending["engine"] == "postgresql" and pending["clone"] and pending["services"] == []
    admin = Path(run("git", "-C", str(worktree), "rev-parse", "--absolute-git-dir", env=env).strip())
    owner = hashlib.sha256(os.fsencode(admin)).hexdigest()
    project = f"halwt-{owner[:24]}"
    source = run(
        "docker", "run", "--detach", "--rm", "--network", "none",
        "--label", f"com.docker.compose.project.working_dir={primary}",
        "--label", "com.docker.compose.service=database",
        "--env", "POSTGRES_PASSWORD", "--env", "POSTGRES_DB=app", image,
        env={**env, "POSTGRES_PASSWORD": secret},
    ).strip()
    try:
        for _ in range(40):
            check = subprocess.run(
                ["docker", "exec", source, "pg_isready", "-q", "-h", "127.0.0.1"],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if check.returncode == 0:
                break
            time.sleep(0.25)
        else:
            raise AssertionError("O banco principal descartável não ficou pronto.")
        run("docker", "exec", source, "psql", "-U", "postgres", "-d", "app", "-q",
            "-c", "create table automatic_fixture as select 17 as id", env=env)
        hal(worktree, "refresh", "--from-source")
        hal(worktree, "up")
        info = json.loads(hal(worktree, "inspect"))
        assert re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/compras/", info["url"])
        target = run("docker", "ps", "--quiet", "--no-trunc", "--filter",
                     f"label={OWNER}={owner}", "--filter",
                     "label=com.docker.compose.service=database", env=env).strip()
        assert not run("docker", "port", target, env=env)
        assert run("docker", "exec", target, "psql", "-U", "postgres", "-d", "app",
                   "-Atq", "-c", "select id from automatic_fixture", env=env).strip() == "17"
        hal(worktree, "stop")
        print("HAL automático: encontrou o checkout principal, clonou PostgreSQL e abriu uma porta isolada.")
    finally:
        cleanup(env, {project: owner})
        run("docker", "rm", "-f", source, env=env)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--postgres-image", default="postgres:16-alpine",
                        choices=("postgres:16-alpine", "postgres:10.5-alpine"))
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="hal-fixture-") as path:
        scratch = Path(path).resolve()
        root, work_a, work_b = (scratch / name for name in ("root", "primeira worktree", "segunda worktree"))
        runner_home = scratch / "runner-home"
        runner_home.mkdir()
        env = {"HOME": str(runner_home), "PATH": os.environ["PATH"], "ORCA_BACKGROUND_LAUNCH": "1"}
        run("git", "init", "--quiet", str(root), env=env)
        run("git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--quiet", "--allow-empty", "-m", "fixture", env=env)
        for work, branch in ((work_a, "fixture-a"), (work_b, "fixture-b")):
            run("git", "-C", str(root), "worktree", "add", "--quiet", "-b", branch, str(work), env=env)
        compose = (PACKAGE / "examples" / "compose.yaml").read_text().replace(
            "postgres:16-alpine", args.postgres_image
        )
        config = json.loads((PACKAGE / "examples" / "project.json").read_text())
        config_dir = root / ".git" / "hal-isolado"
        config_dir.mkdir()
        config_path = config_dir / "project.json"
        compose_path = config_dir / "compose.yaml"
        secret = secrets.token_hex() + "$WORKTREE"
        write(config_dir / "runtime.env", f"PILOT_DB_PASSWORD='{secret}'\n")

        def hal(work, *operation, expected=0, explicit_config=None):
            profile = ["--config", str(explicit_config)] if explicit_config else []
            result = subprocess.run(
                [sys.executable, str(PACKAGE / "runner" / "hal_isolado.py"), *profile,
                 "--worktree", str(work), *operation], capture_output=True, text=True, env=env,
            )
            output = result.stdout + result.stderr
            assert secret not in output
            assert result.returncode == expected, (operation[0], result.returncode, output)
            return output

        for engine, target in configs():
            config["database"].update(engine=engine, target=target)
            mount = {
                "postgresql": "/var/lib/postgresql/data",
                "oracle": "/opt/oracle/oradata",
                "sqlserver": "/var/opt/mssql",
            }[engine]
            write(compose_path, compose.replace(":/var/lib/postgresql/data", ":" + mount))
            write(config_path, json.dumps(config))
            assert engine in hal(work_a, "plan")
        config["database"].update(engine="postgresql", target={"database": "app"})
        write(config_path, json.dumps(config))
        assert "worktree vinculada" in hal(root, "plan", expected=1)
        for changed, message in (
            (re.sub(r"published: ['\"]?0['\"]?", "published: 8080", compose), "porta TCP dinâmica"),
            (compose.replace("127.0.0.1", "0.0.0.0"), "porta TCP dinâmica"),
            (compose.replace("driver: bridge\n    internal: true", "name: siganet\n    external: true"), "rede default"),
            (compose.replace("dbdata: {}", "dbdata: {external: true}"), "volumes locais"),
            (compose.replace("    volumes:\n", '    ports: ["5432:5432"]\n    volumes:\n'), "Somente o gateway"),
            (compose.replace("    volumes:\n", "    privileged: true\n    volumes:\n"), "fora do contrato"),
        ):
            write(compose_path, changed)
            assert message in hal(work_a, "plan", expected=1)
        write(compose_path, compose)
        assert hal(work_a, "plan") == hal(work_a, "plan")
        assert hal(work_a, "plan") != hal(work_b, "plan")
        config_path.chmod(0o644)
        assert "0600" in hal(work_a, "plan", expected=1)
        config_path.chmod(0o600)
        write(root / "docker-compose.yaml", compose.replace("published: '0'", "published: '8080'"))
        write(work_a / "docker-compose.yaml", "Compose inválido da worktree ativa")
        config["rootComposeFiles"] = ["docker-compose.yaml"]
        write(config_path, json.dumps(config))
        write(compose_path, """services:
  gateway:
    ports: !override
      - target: 80
        published: '0'
        host_ip: 127.0.0.1
        protocol: tcp
""")
        assert "postgresql" in hal(work_a, "plan")
        config.pop("rootComposeFiles")
        write(config_path, json.dumps(config))
        write(compose_path, compose)

        other_root = scratch / "outro projeto"
        other_work = scratch / "worktree do outro projeto"
        run("git", "init", "--quiet", str(other_root), env=env)
        run("git", "-C", str(other_root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--quiet", "--allow-empty", "-m", "fixture", env=env)
        run("git", "-C", str(other_root), "worktree", "add", "--quiet", "-b", "fixture-a", str(other_work), env=env)
        missing = json.loads(hal(other_work, "inspect"))
        assert missing["mode"] == "missing" and missing["root"] == str(other_root)
        assert "O checkout principal não tem os arquivos Docker" in hal(other_work, "plan", expected=1)
        other_config_dir = other_root / ".git" / "hal-isolado"
        other_config_dir.mkdir()
        write(other_config_dir / "project.json", json.dumps({
            **config, "database": {**config["database"], "engine": "sqlserver", "target": dict(configs())["sqlserver"]},
        }))
        write(other_config_dir / "compose.yaml", compose.replace(":/var/lib/postgresql/data", ":/var/opt/mssql"))
        write(other_config_dir / "runtime.env", f"PILOT_DB_PASSWORD='{secret}'\n")
        assert "sqlserver" in hal(other_work, "plan")
        assert "postgresql" in hal(work_a, "plan")

        external = scratch / "legacy-project.json"
        write(external, json.dumps({**config, "gitCommonDir": str(root / ".git")}))
        write(scratch / "compose.yaml", compose)
        write(scratch / "runtime.env", f"PILOT_DB_PASSWORD='{secret}'\n")
        assert "postgresql" in hal(work_a, "plan", explicit_config=external)
        assert "outro projeto Git" in hal(other_work, "plan", explicit_config=external, expected=1)

        print("Compose resolvido: três bancos, dois projetos, origem no checkout principal e modelos inseguros recusados.")
        if args.live:
            live_proof(env, hal, root / ".git", work_a, work_b, scratch, config_dir, args.postgres_image)
            automatic_proof(env, hal, root, work_a, config_dir, args.postgres_image, secret)


if __name__ == "__main__":
    main()
