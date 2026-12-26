import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import VersionBadge from '../VersionBadge.vue'

const state = vi.hoisted(() => ({
  versionLoading: false,
  currentVersion: '0.1.1',
  latestVersion: '0.1.2',
  hasUpdate: true,
  releaseInfo: null,
  buildType: 'release',
  updateMode: 'container',
  updateRepository: 'agent-teams-ai/sub2api-standalone',
  updateWarning: 'Container updates are managed by the deployment owner',
  fetchVersion: vi.fn(),
  clearVersionCache: vi.fn()
}))
vi.mock('@/stores/app', () => ({ useAppStore: () => reactive(state) }))

const calls = vi.hoisted(() => ({ update: vi.fn(), rollback: vi.fn() }))
vi.mock('@/stores', () => ({
  useAuthStore: () => ({ isAdmin: true }),
  useAppStore: () => reactive(state)
}))
vi.mock('vue-i18n', async () => {
  const actual = await vi.importActual<typeof import('vue-i18n')>('vue-i18n')
  return { ...actual, useI18n: () => ({ t: (key: string) => key }) }
})
vi.mock('@/api/admin/system', () => ({
  performUpdate: calls.update,
  rollback: calls.rollback,
  getRollbackVersions: vi.fn().mockResolvedValue({ versions: [] }),
  restartService: vi.fn()
}))

let cleanup: (() => void) | undefined
beforeEach(() => {
  state.updateMode = 'container'
  state.updateWarning = 'Container updates are managed by the deployment owner'
  state.hasUpdate = true
  vi.clearAllMocks()
})
afterEach(() => { cleanup?.() })

async function openBadge() {
  const wrapper = mount(VersionBadge)
  cleanup = () => wrapper.unmount()
  await wrapper.get('button').trigger('click')
  await flushPromises()
  return wrapper
}

describe('VersionBadge distribution ownership', () => {
  it('shows container owner guidance without binary update controls or upstream links', async () => {
    const wrapper = await openBadge()
    expect(wrapper.text()).toContain(state.updateWarning)
    expect(wrapper.text()).toContain('version.containerModeHint')
    expect(wrapper.text()).not.toContain('version.updateNow')
    expect(wrapper.findAll('a').some(link => link.attributes('href')?.includes('sub2api-standalone'))).toBe(true)
    expect(wrapper.html()).not.toContain('Wei-Shaw/sub2api')
    expect(calls.update).not.toHaveBeenCalled()
  })

  it('reports unavailable releases instead of claiming the version is current', async () => {
    state.updateMode = 'binary'
    state.updateWarning = 'No compatible release found'
    state.hasUpdate = false
    const wrapper = await openBadge()
    expect(wrapper.text()).toContain('version.checkUnavailable')
    expect(wrapper.text()).toContain('No compatible release found')
    expect(wrapper.text()).not.toContain('version.upToDate')
  })
})
