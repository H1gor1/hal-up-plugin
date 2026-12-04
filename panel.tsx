import {
  atom, Badge, Box, Button, Callout, Collapsible, EmptyState, Heading, IconButton,
  Link, List, ListItem, on, plugin, read, Row, Select, Separator, set, Spinner, Stack,
  Text, type PanelContext
} from 'orca'

type Worktree = { id: string; name: string; branch: string | null; primary: boolean }
type Project = { id: string; name: string; worktrees: Worktree[] }
type Action = 'up' | 'up-with-data' | 'stop' | 'refresh'
type Job = { state: 'running' | 'done' | 'error'; action: Action; message: string }
type Details = {
  primary?: boolean
  remote?: boolean
  root?: string
  mode?: 'automatic' | 'profile' | 'missing'
  engine?: string | null
  clone?: boolean
  hasData?: boolean
  setupError?: string
  url?: string | null
  services?: { name: string; state: string }[]
  job: Job | null
}

declare module 'orca' {
  interface PluginRequests {
    'hal.projects': { input: Record<string, never>; output: { activeId: string | null; projects: Project[] } }
    'hal.inspect': { input: { id: string }; output: Details }
    'hal.action': { input: { id: string; action: Action }; output: Job }
    'hal.openWorktree': { input: { id: string }; output: { opened: boolean } }
  }
  interface PluginPanelEvents {
    'hal.finished': { id: string }
  }
}

const projects = atom<Project[] | null>(null)
const projectId = atom('')
const worktreeId = atom('')
const details = atom<Details | null>(null)
const error = atom('')
const sending = atom(false)
const confirmClone = atom(false)
let request = 0

const engines: Record<string, string> = { postgresql: 'PostgreSQL', oracle: 'Oracle', sqlserver: 'SQL Server' }
const actionLabels: Record<Action, string> = {
  up: 'Subindo ambiente',
  'up-with-data': 'Clonando e subindo ambiente',
  refresh: 'Clonando dados da raiz',
  stop: 'Parando ambiente'
}

function report(failure: unknown) {
  set(error, failure instanceof Error ? failure.message : 'Operação indisponível.')
}

async function inspect(id: string, reset = false) {
  const sequence = ++request
  if (reset) {
    set(details, null)
    set(error, '')
    set(confirmClone, false)
  }
  if (!id) return
  try {
    const info = await plugin.request('hal.inspect', { id })
    if (sequence === request) {
      set(details, info)
      set(error, '')
    }
  } catch (failure) {
    if (sequence === request) report(failure)
  }
}

function selectWorktree(id: string) {
  set(worktreeId, id)
  return inspect(id, true)
}

function selectProject(project: Project, preferred?: string | null) {
  set(projectId, project.id)
  return selectWorktree(project.worktrees.find((row) => row.id === preferred)?.id
    ?? project.worktrees.find((row) => !row.primary)?.id ?? project.worktrees[0]?.id ?? '')
}

async function load() {
  try {
    set(error, '')
    const result = await plugin.request('hal.projects', {})
    set(projects, result.projects)
    const previous = result.projects.find((project) => project.id === read(projectId))
    const current = previous ?? result.projects.find((project) => project.worktrees.some((row) =>
      row.id === result.activeId)) ?? result.projects[0]
    if (current) await selectProject(current, previous ? read(worktreeId) : result.activeId)
    else {
      set(projectId, '')
      await selectWorktree('')
    }
  } catch (failure) {
    set(projects, [])
    report(failure)
  }
}

async function runAction(action: Action) {
  const id = read(worktreeId)
  set(confirmClone, false)
  set(sending, true)
  set(error, '')
  try {
    await plugin.request('hal.action', { id, action })
    if (id === read(worktreeId)) await inspect(id)
  } catch (failure) {
    if (id === read(worktreeId)) report(failure)
  } finally {
    set(sending, false)
  }
}

async function openWorktree(id: string) {
  try {
    await plugin.request('hal.openWorktree', { id })
  } catch (failure) {
    report(failure)
  }
}

export function setup(ctx: PanelContext) {
  ctx.subscriptions.push(
    plugin.on('hal.finished', ({ id }) => {
      if (id === read(worktreeId)) void inspect(id)
    }),
    on('workspace.changed', () => { void load() })
  )
  void load()
}

function Environment({ info, row }: { info: Details; row: Worktree }) {
  if (info.remote) return <Callout title="Worktree em outro host" tone="warning">
    As ações do painel usam o Docker local. Nesse host, use os comandos HAL Isolado pelo terminal.
  </Callout>
  if (info.primary) return <Stack gap="sm">
    <Badge tone="accent">Checkout principal</Badge>
    <Text muted>Os arquivos e os dados de origem vêm deste checkout. Selecione uma worktree vinculada para subir um ambiente.</Text>
    <Button variant="outline" icon="folder" onPress={() => openWorktree(row.id)}>Abrir checkout</Button>
  </Stack>
  if (info.mode === 'missing') return <Callout title="HAL não encontrado" tone="warning">
    O checkout principal precisa dos arquivos Docker do HAL ou de um perfil de ambiente.
  </Callout>

  const services = info.services ?? []
  const prepared = Boolean(info.hasData) || services.length > 0
  const running = services.some((service) => ['running', 'restarting', 'paused'].includes(service.state))
  const busy = info.job?.state === 'running' || read(sending)
  const asking = read(confirmClone)
  return <Stack gap="sm">
    <Row wrap gap="xs">
      <Badge tone={info.url ? 'success' : running ? 'warning' : 'neutral'}>
        {busy ? 'Em andamento' : info.url ? 'Gateway ativo' : running ? 'Em execução' : 'Parado'}
      </Badge>
      {info.engine ? <Badge>{engines[info.engine] ?? info.engine}</Badge> : null}
      {info.mode === 'automatic' ? <Badge tone="accent">Detectado na raiz</Badge> : null}
    </Row>
    {busy ? <Spinner label={info.job?.action ? actionLabels[info.job.action] : 'Iniciando operação'} /> : null}
    {info.setupError ? <Callout title="Configuração do checkout principal" tone="warning">
      {info.setupError}
    </Callout> : null}
    {info.job?.state === 'error' ? <Callout title="A operação falhou" tone="danger">
      {info.job.message}
    </Callout> : null}
    {info.job?.state === 'done' && info.job.action === 'refresh'
      ? <Text tone="success">Dados clonados. O ambiente pode ser iniciado.</Text> : null}
    {info.url ? <Box padding="sm" border radius="sm" align="start">
      <Link href={info.url}>Abrir aplicação</Link>
      <Text muted size="xs" truncate>{info.url}</Text>
    </Box> : null}
    {asking ? <Callout title="Atualizar a cópia deste ambiente?" tone="warning">
      <Stack gap="xs">
        <Text>Os dados da worktree serão substituídos pela cópia da raiz.</Text>
        <Row wrap gap="xs">
          <Button size="sm" onPress={() => runAction('refresh')}>Clonar agora</Button>
          <Button size="sm" variant="ghost" onPress={() => set(confirmClone, false)}>Cancelar</Button>
        </Row>
      </Stack>
    </Callout> : <Row wrap gap="xs">
      {running
        ? <Button size="sm" variant="outline" icon="stop" disabled={busy} onPress={() => runAction('stop')}>Parar</Button>
        : <Button size="sm" icon="play" disabled={busy || Boolean(info.setupError)}
            onPress={() => runAction('up')}>Subir</Button>}
      {info.clone && !prepared
        ? <Button size="sm" variant="outline" icon="database" disabled={busy}
            onPress={() => runAction('up-with-data')}>Subir com dados</Button> : null}
      {info.clone && !running && prepared
        ? <Button size="sm" variant="outline" icon="download" disabled={busy}
            onPress={() => set(confirmClone, true)}>Clonar dados</Button> : null}
    </Row>}
    {!info.clone && info.mode === 'automatic'
      ? <Text muted size="xs">A clonagem deste banco requer o perfil do projeto.</Text> : null}
    {services.length > 0 ? <Collapsible title="Serviços" description={String(services.length)}>
      <List label="Estado dos serviços">
        {services.map((service) => <ListItem key={service.name} title={service.name}
          description={service.state === 'running' ? 'Em execução' : service.state} />)}
      </List>
    </Collapsible> : null}
  </Stack>
}

export default function HalPanel() {
  const available = read(projects)
  const project = available?.find((item) => item.id === read(projectId))
  const selected = project?.worktrees.find((row) => row.id === read(worktreeId))
  const info = read(details)
  const failure = read(error)
  return <Box direction="column" gap="md" padding="sm">
    <Row justify="between" align="center">
      <Heading level={2}>HAL Isolado</Heading>
      <IconButton icon="refresh" label="Atualizar ambientes" onPress={load} />
    </Row>
    {available === null ? <Spinner label="Carregando projetos" /> : null}
    {available?.length === 0 && !failure ? <EmptyState title="Nenhum projeto Git"
      description="Abra um projeto no OrcaBrains para ver suas worktrees." icon="folder" /> : null}
    {available && available.length > 0 ? <Select label="Projeto" value={read(projectId)}
      options={available.map((item) => ({ value: item.id, label: item.name }))}
      onChange={(id) => {
        const next = available.find((item) => item.id === id)
        if (next) void selectProject(next)
      }} /> : null}
    {project ? <Stack gap="xs">
      <Text weight="semibold" size="sm">Worktrees</Text>
      {project.worktrees.length === 0 ? <Text muted>Nenhuma worktree disponível.</Text> : <List label="Worktrees do projeto">
        {project.worktrees.map((row) => <ListItem key={row.id} icon={row.primary ? 'folder' : 'branch'}
          title={row.name} description={row.primary ? 'Checkout principal' : row.branch ?? undefined}
          current={row.id === selected?.id} onPress={() => selectWorktree(row.id)} />)}
      </List>}
    </Stack> : null}
    {selected ? <Separator /> : null}
    {failure ? <Callout tone="danger" title="HAL Isolado">{failure}</Callout> : null}
    {selected && !info && !failure ? <Spinner label="Consultando worktree" /> : null}
    {selected && info ? <Environment info={info} row={selected} /> : null}
  </Box>
}
