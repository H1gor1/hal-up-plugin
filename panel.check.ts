import { defineCheck } from 'orca/testing'

const projects = [
  {
    id: 'compras', name: 'Projeto Compras', worktrees: [
      { id: 'main', name: 'Projeto Compras', branch: 'develop', primary: true },
      { id: 'feature', name: 'Ajuste no cadastro', branch: 'feature/cadastro', primary: false },
      { id: 'review', name: 'Revisão de compras', branch: 'review/compras', primary: false }
    ]
  },
  {
    id: 'second', name: 'Outro projeto', worktrees: [
      { id: 'second-main', name: 'Outro projeto', branch: 'main', primary: true }
    ]
  }
]

const info = { primary: false, mode: 'automatic', engine: 'postgresql', clone: true } as const

export default defineCheck({
  'Pronto para subir': {
    requests: {
      'hal.projects': { projects, activeId: 'feature' },
      'hal.inspect': { ...info, services: [], url: null, job: null }
    }
  },
  'Ambiente ativo': {
    requests: {
      'hal.projects': { projects, activeId: 'review' },
      'hal.inspect': {
        ...info, job: null, url: 'http://127.0.0.1:32100/compras/',
        services: [
          { name: 'hal-gateway', state: 'running' },
          { name: 'compras-api', state: 'running' }
        ]
      }
    }
  }
})
