from contextlib import contextmanager
from pathlib import PurePosixPath
import re
from uuid import uuid4

from hal_compose import NAME, decode, name, require


ENGINES = {
    "postgresql": ("dump", 5432, "POSTGRES_PASSWORD"),
    "oracle": ("dmp", 1521, "HAL_ORACLE_PASSWORD"),
    "sqlserver": ("bak", 1433, "MSSQL_SA_PASSWORD"),
}
PG = r"""
key=$1
shift
export PGPASSWORD="$(printenv "$key" || true)"
if [ -z "$PGPASSWORD" ] && [ -n "${POSTGRES_PASSWORD_FILE:-}" ]; then
  export PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"
fi
exec "$@"
"""
ORACLE = """
key=$1
shift
password=$(printenv "$key") || exit 1
test -n "$password" || exit 1
printf '%s\\n' "$password" | "$@"
"""
SQLSERVER = """
key=$1
shift
export SQLCMDPASSWORD="$(printenv "$key")"
test -n "$SQLCMDPASSWORD" || exit 1
tool=$(command -v sqlcmd || true)
if [ -z "$tool" ]; then
  for candidate in /opt/mssql-tools18/bin/sqlcmd /opt/mssql-tools/bin/sqlcmd; do
    if [ -x "$candidate" ]; then tool=$candidate; break; fi
  done
fi
test -n "$tool" || exit 1
exec "$tool" "$@"
"""
STAGE_CHECK = """
test -d "$1"
test "$(stat -c %a "$1")" = 700
test -w "$1"
"""


def port(value):
    require(type(value) is int and 1 <= value <= 65535, "Porta inválida.")
    return value


def container_path(value):
    require(isinstance(value, str) and re.fullmatch(r"/[a-zA-Z0-9_./-]+", value),
            "Caminho interno do banco inválido.")
    path = PurePosixPath(value)
    require(".." not in path.parts and str(path) == value, "Caminho interno do banco inválido.")
    return path


def db_settings(engine, raw, *, source=False):
    suffix, default_port, default_password = ENGINES[engine]
    allowed = {"database", "user", "passwordEnv", "port"}
    if engine != "postgresql":
        allowed.add("stagePath")
    if engine == "oracle":
        allowed |= {"directory", "schema"}
        if not source:
            allowed.add("archiveSchema")
    if engine == "sqlserver" and not source:
        allowed |= {"dataPath", "files"}
    require(isinstance(raw, dict) and set(raw) <= allowed, "Campos inválidos na conexão do banco.")
    database = name(raw.get("database"), "Nome do banco ou serviço Oracle inválido.")
    require(database.lower() not in {"postgres", "template0", "template1", "master", "model", "msdb", "tempdb"},
            "Escolha um banco de aplicação dedicado.")
    password_env = raw.get("passwordEnv", default_password)
    require(isinstance(password_env, str) and re.fullmatch(r"[A-Z_][A-Z_0-9]*", password_env),
            "Informe só o nome da variável de senha.")
    settings = {
        "engine": engine, "suffix": suffix, "database": database,
        "port": port(raw.get("port", default_port)), "passwordEnv": password_env,
        "user": name(raw.get("user", {"postgresql": "postgres", "sqlserver": "sa"}.get(engine)),
                     "Usuário do banco inválido."),
    }
    if engine != "postgresql":
        settings["stagePath"] = container_path(raw.get("stagePath"))
    if engine == "oracle":
        for key in ("directory", "schema", *(() if source else ("archiveSchema",))):
            value = raw.get(key, raw.get("schema") if key == "archiveSchema" else None)
            require(isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,29}", value),
                    "Use identificadores Oracle em maiúsculas para schema e DIRECTORY.")
            settings[key] = value
    if engine == "sqlserver" and not source:
        settings["dataPath"] = container_path(raw.get("dataPath"))
        files = raw.get("files")
        require(isinstance(files, dict) and files and set(files.values()) == {"data", "log"},
                "Informe o mapeamento dos nomes lógicos de todos os arquivos SQL Server.")
        for logical in files:
            require(isinstance(logical, str) and re.fullmatch(r"[a-zA-Z0-9_ .-]{1,128}", logical),
                    "Nome lógico de arquivo SQL Server inválido.")
        settings["files"] = files
    return settings


class Database:
    def __init__(self, compose, container, settings):
        self.compose = compose
        self.container = container
        self.settings = settings
        self.engine = settings["engine"]

    def execute(self, script, *args, step, input_file=None, output=None):
        self.compose.docker("exec", "-i", self.container, "sh", "-ec", script, "hal", *args,
                            step=step, input_file=input_file, output=output)

    def postgres(self, program, *args, step, input_file=None, output=None):
        self.execute(PG, self.settings["passwordEnv"], program, "--no-password", "--host=127.0.0.1",
                     f"--port={self.settings['port']}", f"--username={self.settings['user']}",
                     *args, step=step, input_file=input_file, output=output)

    def oracle(self, program, *args, step):
        conn = f"{self.settings['user']}@//127.0.0.1:{self.settings['port']}/{self.settings['database']}"
        self.execute(ORACLE, self.settings["passwordEnv"], program, conn, *args, step=step)

    def sqlserver(self, query, step):
        self.execute(SQLSERVER, self.settings["passwordEnv"], "-S", f"127.0.0.1,{self.settings['port']}",
                     "-U", self.settings["user"], "-d", "master", "-C", "-b", "-x", "-Q", query, step=step)

    def ensure_writable_path(self, path):
        raw = self.compose.docker("inspect", "--type", "container", self.container, "--format", "{{json .Mounts}}",
                                  step="Leitura dos mounts do banco", capture=True)
        matches = [mount for mount in decode(raw, "Mounts do banco")
                   if path.is_relative_to(PurePosixPath(mount["Destination"]))]
        if matches:
            mount = max(matches, key=lambda item: len(item["Destination"]))
            require(mount["Type"] == "volume" and mount["RW"], "Use volume local para caminhos graváveis do banco.")
        self.execute('test "$(readlink -f "$1")" = "$1"', str(path), step="Validação do caminho interno do banco")

    @contextmanager
    def stage(self):
        directory = self.settings["stagePath"]
        self.ensure_writable_path(directory)
        self.execute(STAGE_CHECK, str(directory), step="Validação da pasta temporária do banco")
        leaf = f"hal_{uuid4().hex}.{self.settings['suffix']}"
        path = str(directory / leaf)
        try:
            yield path, leaf
        finally:
            self.execute('rm -f -- "$1"', path, step="Limpeza do arquivo temporário no banco")

    def backup(self, destination):
        dbname = self.settings["database"]
        with destination.open("xb") as output:
            if self.engine == "postgresql":
                self.postgres("pg_dump", "--format=custom", f"--dbname={dbname}", step="Backup PostgreSQL", output=output)
                return
            with self.stage() as (path, leaf):
                if self.engine == "oracle":
                    self.oracle("expdp", f"DIRECTORY={self.settings['directory']}", f"DUMPFILE={leaf}",
                                f"SCHEMAS={self.settings['schema']}", "NOLOGFILE=YES", step="Export Oracle Data Pump")
                else:
                    self.sqlserver(f"BACKUP DATABASE [{dbname}] TO DISK = N'{path}' WITH COPY_ONLY, CHECKSUM",
                                   "Backup SQL Server")
                self.execute('cat -- "$1"', path, step="Leitura do backup nativo", output=output)

    def restore(self, archive):
        dbname = self.settings["database"]
        with archive.open("rb") as backup:
            if self.engine == "postgresql":
                self.execute('exec pg_restore --list', step="Leitura do catálogo PostgreSQL", input_file=backup)
                backup.seek(0)
                self.postgres("dropdb", "--if-exists", dbname, step="Remoção da cópia PostgreSQL")
                self.postgres("createdb", "--template=template0", dbname, step="Criação da cópia PostgreSQL")
                self.postgres("pg_restore", "--single-transaction", "--no-owner", "--no-privileges",
                              f"--dbname={dbname}", step="Restauração PostgreSQL", input_file=backup)
                return
            with self.stage() as (path, leaf):
                self.execute('umask 077; set -C; cat > "$1"', path, step="Cópia do backup para o banco", input_file=backup)
                if self.engine == "oracle":
                    old_schema = self.settings["archiveSchema"]
                    schema = self.settings["schema"]
                    remap = (f"REMAP_SCHEMA={old_schema}:{schema}",) if old_schema != schema else ()
                    self.oracle("impdp", f"DIRECTORY={self.settings['directory']}", f"DUMPFILE={leaf}",
                                f"SCHEMAS={old_schema}", *remap, "TABLE_EXISTS_ACTION=REPLACE",
                                "NOLOGFILE=YES", step="Import Oracle Data Pump")
                else:
                    self.restore_sqlserver(dbname, path)

    def restore_sqlserver(self, dbname, path):
        data_path = self.settings["dataPath"]
        self.ensure_writable_path(data_path)
        moves = [
            f"MOVE N'{logical}' TO N'{data_path}/{dbname}_hal_{index}.{('mdf' if kind == 'data' else 'ldf')}'"
            for index, (logical, kind) in enumerate(sorted(self.settings["files"].items()), 1)
        ]
        options = ", ".join(moves)
        self.sqlserver(f"RESTORE VERIFYONLY FROM DISK = N'{path}' WITH {options}", "Validação do backup SQL Server")
        self.sqlserver(f"RESTORE DATABASE [{dbname}] FROM DISK = N'{path}' WITH {options}, REPLACE, RECOVERY",
                       "Restauração SQL Server")
