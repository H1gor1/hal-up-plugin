# Validação do piloto

## Resultados

| Superfície                           | Evidência                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Orca 1.4.288                         | `plugin validate`, `plugin inspect` e `plugin check` aceitaram o manifesto e as contribuições do plugin `local.hal-isolado`. O perfil pede aprovação para ler workspaces, abrir terminais e ler as configurações próprias.                                                                                                                                                                                                                                                                                                                                                         |
| Compose v5.1.3                       | O CLI resolveu os modelos sintéticos configurados para PostgreSQL, Oracle e SQL Server. Recusou raiz Git, configuração com permissões abertas, porta fixa, bind IPv4 público, rede externa, volume externo, porta publicada pelo banco e serviço privilegiado.                                                                                                                                                                                                                                                                                                                          |
| Docker Engine 29.5.0 e PostgreSQL 16 | Duas worktrees descartáveis subiram dois gateways Nginx. Cada URL local respondeu HTTP 200 numa porta diferente. Um registro na primeira cópia ficou invisível na segunda. Parar a segunda manteve a primeira ativa. O teste passou pela parada com Compose inválido, restauração de arquivo, backup e restauração nativos e persistência após subir novamente. Um dump inválido bloqueou a subida, e a restauração posterior liberou a stack. O teste confirmou a recusa de uma rede homônima sem o rótulo de propriedade, o banco sem portas de host e o driver de logs desabilitado. |
| Escopo do Docker                     | A prova usou duas worktrees e um Git temporários, nomes Compose inéditos e imagens públicas que já estavam em cache. A limpeza removeu somente os containers, volumes e redes dessas duas identidades, depois de conferir os rótulos de propriedade.                                                                                                                                                                                                                                                                                                                                    |

A validação final confirmou os quatro comandos no Orca e repetiu a prova Docker com PostgreSQL 10.5, incluindo restore por arquivo e restore nativo. A restauração usa uma operação de remoção da cópia compatível com essa versão.

Na v0.2.0, a prova usou dois repositórios com worktrees de mesmo nome, e confirmou que cada uma carregou o perfil do seu checkout principal. Também verificou um Compose do checkout principal com override local e um arquivo inválido de mesmo nome na worktree ativa. O fluxo Docker com PostgreSQL 10.5 passou pelo caminho de configuração automática.

Na v0.3.0, o painel passou pelos cenários de ambiente parado e ativo no SDK do Orca, e um teste de interação selecionou outro projeto e confirmou o destino de **Subir com dados** e a URL resultante. O runner resolveu os 28 serviços do Compose de referência em modo de planejamento. A prova Docker com PostgreSQL 10.5 detectou os arquivos HAL na raiz, encontrou o banco ativo pelas etiquetas do Compose, restaurou a cópia e publicou apenas o gateway da worktree. A prova não subiu as imagens privadas nem verificou login ou rotas do projeto de referência.

## Como reproduzir

```sh
orca plugin validate /caminho/absoluto/hal-isolado --json
orca plugin inspect /caminho/absoluto/hal-isolado --json
orca plugin check /caminho/absoluto/hal-isolado --json
python3 fixtures/validate.py
python3 fixtures/validate.py --live
python3 fixtures/validate.py --live --postgres-image postgres:10.5-alpine
```

Execute os comandos Python na pasta do plugin. `--live` exige um daemon local e as imagens PostgreSQL selecionada e `nginx:alpine` em cache. A prova gera seus próprios arquivos de configuração, senha, banco e backup.

## Limites verificados

- Oracle e SQL Server foram exercitados apenas na validação da configuração. Falta testar os clientes nativos, o layout dos volumes, permissões e os processos de restore com as imagens reais escolhidas pelo projeto.
- O plugin foi validado pelas ferramentas do Orca sem instalá-lo. O fluxo completo na paleta de um Orca com o plugin aprovado não foi executado.
- O HAL instalado e um projeto existente serviram como referências de leitura. O piloto depende de um Compose privado de projeto e de ajustes locais no proxy, config, discovery, TLS e login. Nenhuma rota nem autenticação de um projeto real foi validada.
- O teste real foi executado em Linux. Outros hosts POSIX, encaminhamento de porta, acesso pelo cliente mobile e shells de terminal diferentes não foram exercitados.
