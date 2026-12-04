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
  const commands = {
    up: ['up'],
    status: ['status'],
    stop: ['stop'],
    refresh: ['refresh', '--from-source']
  }
  for (const [action, command] of Object.entries(commands)) {
    orca.commands.register(`hal-isolado.${action}`, async (_args, { signal }) => {
      const context = await orca.host.call('workspace.readContext', {}, { signal })
      if (!context?.workspaceId) {
        throw new Error('Abra uma worktree Git do projeto HAL.')
      }
      const { workspaces } = await orca.host.call('workspace.list', {}, { signal })
      const workspace = workspaces.find(({ id }) => id === context.workspaceId)
      if (workspace?.kind !== 'worktree' || !isPosixPath(workspace.path)) {
        throw new Error('Selecione uma worktree Git em um host POSIX compatível.')
      }
      const { settings } = await orca.host.call('settings.get', {}, { signal })
      const { runnerPath, configPath } = settings
      if (!isPosixPath(runnerPath) || !isPosixPath(configPath)) {
        throw new Error(
          'Configure os caminhos absolutos do runner e do arquivo privado no HAL Isolado.'
        )
      }
      const args = [runnerPath, '--config', configPath, '--worktree', workspace.path, ...command]
      await orca.host.call(
        'terminal.create',
        {
          workspaceId: workspace.id,
          title: 'HAL Isolado',
          command: `python3 ${args.map(quote).join(' ')}`
        },
        { signal }
      )
      return 'Acompanhe a operação no terminal HAL Isolado da worktree.'
    })
  }
}
