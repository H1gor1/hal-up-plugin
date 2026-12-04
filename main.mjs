import { execFile } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const run = promisify(execFile)
const bundledRunner = fileURLToPath(new URL('./runner/hal_isolado.py', import.meta.url))
const actions = {
  up: [['up']],
  status: [['status']],
  stop: [['stop']],
  refresh: [['refresh', '--from-source']],
  'up-with-data': [['refresh', '--from-source'], ['up']]
}

function isPosixPath(value) {
  return (
    typeof value === 'string' &&
    value.startsWith('/') &&
    Array.from(value).every((char) => char.charCodeAt(0) >= 32 && char.charCodeAt(0) !== 127)
  )
}

function quote(value) {
  return `'${value.replaceAll("'", "'\"'\"'")}'`
}

export default function activate(orca) {
  const jobs = new Map()

  async function list(signal) {
    const [{ projects }, { workspaces }, context] = await Promise.all([
      orca.host.call('project.list', {}, { signal }),
      orca.host.call('workspace.list', {}, { signal }),
      orca.host.call('workspace.readContext', {}, { signal })
    ])
    return {
      activeId: context?.workspaceId ?? null,
      projects: projects.filter((project) => project.kind === 'git' && !project.hidden).map((project) => ({
        id: project.id,
        name: project.name,
        worktrees: workspaces.filter((row) => row.kind === 'worktree' && row.projectId === project.id
          && (row.hostId ?? 'local') === project.hostId).map((row) => ({
          id: row.id, name: row.name, branch: row.branch, primary: row.path === project.path
        }))
      }))
    }
  }

  async function workspace(id, signal) {
    const { workspaces } = await orca.host.call('workspace.list', {}, { signal })
    const row = workspaces.find((entry) => entry.id === id && entry.kind === 'worktree')
    if (!row || !isPosixPath(row.path)) throw new Error('Selecione uma worktree Git em Linux ou macOS.')
    return { ...row, hostId: row.hostId ?? 'local' }
  }

  async function runner(signal, remote = false) {
    const { settings } = await orca.host.call('settings.get', {}, { signal })
    const path = settings.runnerPath || (remote ? '' : bundledRunner)
    if (!isPosixPath(path)) throw new Error('Informe o caminho do runner no host da worktree.')
    return path
  }

  async function execute(path, worktree, command, timeout, signal) {
    try {
      const output = await run('python3', [path, '--worktree', worktree.path, ...command],
        { timeout, signal, maxBuffer: 1024 * 1024 })
      return output.stdout.trim()
    } catch (error) {
      const message = typeof error.stderr === 'string' ? error.stderr.trim() : ''
      throw new Error(message || (error.code === 'ENOENT' ? 'Python 3 não está disponível neste host.' :
        'O runner não conseguiu concluir a operação.'))
    }
  }

  orca.panels.handle('hal.projects', (_input, { signal }) => list(signal))
  orca.panels.handle('hal.inspect', async ({ id }, { signal }) => {
    const row = await workspace(id, signal)
    if (row.hostId !== 'local') return { remote: true, job: null }
    const job = jobs.get(id) ?? null
    const info = JSON.parse(await execute(await runner(signal), row, ['inspect'], 15000, signal))
    return { ...info, job: jobs.get(id) ?? job }
  })
  orca.panels.handle('hal.openWorktree', async ({ id }, { signal }) => {
    await workspace(id, signal)
    return orca.host.call('workspace.open', { workspaceId: id }, { signal })
  })
  orca.panels.handle('hal.action', async ({ id, action }, { signal }) => {
    if (!Object.hasOwn(actions, action) || action === 'status') throw new Error('Ação HAL inválida.')
    const row = await workspace(id, signal)
    if (row.hostId !== 'local') throw new Error('Use o painel em uma worktree local.')
    const path = await runner(signal)
    if (jobs.get(id)?.state === 'running') throw new Error('Já há uma operação nesta worktree.')
    const job = { state: 'running', action, message: '' }
    jobs.set(id, job)
    void (async () => {
      let result = ''
      try {
        for (const command of actions[action]) {
          result = await execute(path, row, command, 1800000)
        }
        jobs.set(id, { state: 'done', action, message: result })
      } catch (error) {
        jobs.set(id, { state: 'error', action, message: error.message })
      }
      orca.panels.post('hal.finished', { id })
    })()
    return job
  })

  for (const action of ['up', 'status', 'stop', 'refresh']) {
    orca.commands.register(`hal-isolado.${action}`, async (_args, { signal }) => {
      const context = await orca.host.call('workspace.readContext', {}, { signal })
      if (!context?.workspaceId) {
        throw new Error('Abra uma worktree Git do projeto HAL.')
      }
      const row = await workspace(context.workspaceId, signal)
      const path = await runner(signal, row.hostId !== 'local')
      const args = [path, '--worktree', row.path, ...actions[action][0]]
      await orca.host.call(
        'terminal.create',
        {
          workspaceId: row.id,
          title: 'HAL Isolado',
          command: `python3 ${args.map(quote).join(' ')}`
        },
        { signal }
      )
      return 'Acompanhe a operação no terminal HAL Isolado da worktree.'
    })
  }
}
