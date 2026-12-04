# HAL Isolado

Plugin local do Orca e runner para executar uma stack HAL em cada worktree Git vinculada. A branch pode mudar enquanto a worktree mantém seu projeto Compose e seus dados. Na raiz do Git, o fluxo continua sendo `hal up`.

## Instalação local

Requer Orca 1.4.248 ou superior, Python 3.10+, Git 2.31+, Docker Engine 28+ com socket Unix local e Docker Compose com `config --format json` e `up --wait`. O piloto foi executado em Linux. Em um host SSH ou WSL, rode o runner e o Docker no próprio host da worktree. Use um terminal com shell compatível com aspas POSIX.

1. Copie esta pasta para um local privado e estável. Instale pelo menu de Plugins do Orca ou execute `orca plugin install /caminho/absoluto/hal-isolado --json`. O Orca pede sua aprovação para ler workspaces, abrir um terminal e consultar as configurações do plugin.
2. Nas configurações do HAL Isolado, aponte `runnerPath` para `runner/hal_isolado.py` e `configPath` para o JSON privado do projeto. Use caminhos absolutos acessíveis no host da worktree. O plugin usa um projeto configurado por vez.
3. Selecione uma worktree vinculada ao projeto e use **HAL isolado: Preparar e subir**, **HAL isolado: Consultar** ou **HAL isolado: Parar** na paleta. O terminal aberto nessa worktree mostra o andamento e a URL do gateway.

## Configuração do projeto

Use uma pasta local fora de qualquer Git, com modo `0700`. Copie [project.json](examples/project.json) e [compose.yaml](examples/compose.yaml) como ponto de partida, com modo `0600`, e crie ali o `runtime.env` com o mesmo modo. Configure os valores nesse arquivo privado e obtenha `gitCommonDir` na raiz do projeto com `git rev-parse --path-format=absolute --git-common-dir`. Atualize a seção `database` para o banco escolhido. O Compose do exemplo é só uma demonstração com PostgreSQL e Nginx públicos.

- Use `composeFiles` para listar, em ordem, os arquivos Compose privados da stack. Use imagens prontas de confiança. Defina as variáveis locais de cada serviço para que os endpoints de banco, discovery, cache, filas e configuração apontem para os nomes dos serviços da rede `default`. O gateway também participa da rede `ingress` e publica um único destino TCP no loopback IPv4, com porta de host atribuída pelo Docker. A rede `default` fica em modo isolado e a rede separada do gateway permite a publicação.
- Use `HAL_ISOLATED_WORKTREE` em binds somente leitura para servir arquivos da worktree selecionada. O runner também aceita binds somente leitura de `assets/` na pasta privada para arquivos como proxy, TLS ou configuração do aplicativo. Use volumes locais declarados sem nomes fixos para dados de cada worktree. Configure o banco para usar `dataVolume` em `dataMount` e inclua um healthcheck de prontidão.
- Ajuste OIDC, redirect URIs, CORS, cookies, TLS e rotas do seu projeto no Compose, no arquivo de ambiente privado ou nos arquivos montados. Configure o proxy para encaminhar o host de entrada com a porta e recupere a origem com **Consultar** antes de registrar o callback. A porta pode mudar após uma parada. Em host remoto, a URL se refere ao loopback desse host.
- Use o modelo isolado em vez de reaplicar o Compose gerado pelo HAL. O runner recusa redes e volumes externos, portas extras, nomes fixos, perfis, serviços privilegiados, builds e binds graváveis. O Compose isolado precisa substituir essas propriedades na configuração resolvida. O HAL 4.17.0 e sua configuração da raiz seguem independentes.

O runner resolve e valida o Compose em memória. O Docker recebe esse modelo por stdin e cria somente recursos com a identidade da worktree. A saída de Docker e dos clientes de banco é capturada ou descartada e os containers usam o driver de log `none`. Guarde credenciais e artefatos fora da pasta do plugin e de qualquer Git. Use um daemon confiável e dados autorizados para desenvolvimento. Quem controla o Docker pode inspecionar o ambiente e o filesystem dos containers.

## Fluxo pelo terminal

Nos exemplos, a variável de shell `HAL_RUNNER` aponta para o arquivo Python e `HAL_CONFIG` aponta para a configuração privada. Execute a partir da raiz da worktree ou passe `--worktree /caminho/absoluto`.

```sh
python3 "$HAL_RUNNER" --config "$HAL_CONFIG" plan
python3 "$HAL_RUNNER" --config "$HAL_CONFIG" up
python3 "$HAL_RUNNER" --config "$HAL_CONFIG" status
python3 "$HAL_RUNNER" --config "$HAL_CONFIG" stop
```

`plan` lê o modelo sem criar recursos no Docker. `up` espera a prontidão declarada e reaproveita os volumes. `status` e `stop` consultam os containers que pertencem à worktree e funcionam mesmo se um arquivo Compose ficar inválido. Para esses comandos, mantenha o JSON de projeto válido e o gateway configurado como no deploy. O runner para containers e conserva os dados, a rede e os volumes.

Atualize a cópia explicitamente com a stack parada. A ação **HAL isolado: Clonar dados da raiz** usa a origem configurada em `database.source`. O runner só sobe o banco de destino para aplicar o backup, depois o para. Use uma origem confiável e compatível com a versão do destino. Restaurar um backup pode executar código fornecido pelo próprio artefato, por exemplo funções no PostgreSQL. Se a restauração falhar após iniciar, `up` fica bloqueado até um `refresh` concluir. Se uma interrupção deixou o banco ativo, faça `stop` antes de repetir.

```sh
python3 "$HAL_RUNNER" --config "$HAL_CONFIG" refresh --from-source
python3 "$HAL_RUNNER" --config "$HAL_CONFIG" refresh --backup-file "$HAL_BACKUP"
```

Use uma dessas opções por execução. `--backup-file` exige caminho absoluto para arquivo regular privado num diretório privado, ambos fora do Git. Para `--from-source`, adicione `database.source` com `container` e `connection`. O container de origem deve estar ativo no mesmo daemon e fora desta stack. As conexões nativas usam o loopback dentro de cada container. Configure `database`, `user`, `port` e `passwordEnv` conforme o motor. `passwordEnv` contém somente o **nome** da variável já disponível no container. O arquivo nativo temporário é removido ao fim pelo runner. Uma interrupção forçada pode deixar arquivos em `~/.local/state/hal-isolado` ou no diretório de staging do banco.

| Motor        | Destino e ferramenta                                                                                                                                                                                                                                                                                                                    | Arquivo aceito                                                           |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| `postgresql` | `dataMount` padrão `/var/lib/postgresql/data`, usuário padrão `postgres`, porta 5432. O runner usa `pg_dump`, recria o banco de aplicação e usa `pg_restore` transacionalmente. Preveja extensões, roles e permissões de acesso do destino. Usa `POSTGRES_PASSWORD` ou `POSTGRES_PASSWORD_FILE` por padrão.                             | Dump custom `pg_dump -Fc` de um banco, sem cópia de roles globais.       |
| `oracle`     | `dataMount` padrão `/opt/oracle/oradata`, porta 1521, senha em `HAL_ORACLE_PASSWORD` por padrão. Configure dependências e grants na PDB e instale `expdp` e `impdp`. Substitui tabelas presentes no dump. Objetos removidos na origem ou metadados já existentes podem exigir recriação do schema de desenvolvimento antes de importar. | Um arquivo Data Pump em modo schema; o piloto usa `NOLOGFILE=YES`.       |
| `sqlserver`  | `dataMount` padrão `/var/opt/mssql`, porta 1433, usuário padrão `sa`, `MSSQL_SA_PASSWORD` por padrão. Instale o `sqlcmd` ODBC. Usa `BACKUP ... COPY_ONLY, CHECKSUM` e `RESTORE ... MOVE, REPLACE, RECOVERY`. Configure no destino o mapeamento de todos os arquivos lógicos da origem.                                                  | Um backup completo do banco, com um único backup set e um único arquivo. |

Exemplo de `database.target` Oracle. Defina `directory` como objeto `DIRECTORY` Oracle apontando para `stagePath`. A pasta precisa existir com modo `0700` e ser acessível pelo usuário da imagem e pelo processo do banco. Os identificadores `schema`, `archiveSchema` e `directory` usam maiúsculas. Configure a origem com os mesmos campos básicos, exceto `archiveSchema`. Quando omitido, `archiveSchema` tem o valor de `schema`.

```json
{
  "database": "APP_PDB",
  "user": "IMPORTER",
  "schema": "APP_LOCAL",
  "archiveSchema": "APP",
  "directory": "HAL_STAGE",
  "stagePath": "/opt/oracle/hal-stage"
}
```

Exemplo de `database.target` SQL Server. A pasta de staging precisa existir com modo `0700`. Use os nomes lógicos obtidos no backup como chaves de `files`. Na origem, configure só a conexão e `stagePath`. `dataPath` fica dentro de `dataMount`.

```json
{
  "database": "app",
  "stagePath": "/var/opt/mssql/hal-stage",
  "dataPath": "/var/opt/mssql/data",
  "files": {
    "app_data": "data",
    "app_log": "log"
  }
}
```

## Verificação do piloto

Veja [VALIDACAO.md](VALIDACAO.md) para os comandos, o que foi provado com Docker e os pontos ainda abertos antes de usar um projeto real.

Referências dos contratos usados. [Compose config](https://docs.docker.com/reference/cli/docker/compose/config/), [publicação de portas](https://docs.docker.com/engine/network/port-publishing/), [PostgreSQL pg_restore](https://www.postgresql.org/docs/current/app-pgrestore.html), [Oracle Data Pump](https://docs.oracle.com/en/database/oracle/oracle-database/19/sutil/datapump-import-utility.html), [SQL Server backup e restore](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-backup-and-restore-database).
