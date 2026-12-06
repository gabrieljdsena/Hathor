import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { usePendingEditApplied } from './hooks/usePendingEditApplied'
import { usePlayer } from './store/player'
import type { PendingEdit } from './api/client'

const { mockPending, mockEvict, mockRefresh } = vi.hoisted(() => ({
  mockPending: vi.fn(),
  mockEvict: vi.fn(),
  mockRefresh: vi.fn(),
}))

vi.mock('./api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('./api/client')>()
  return {
    ...mod,
    api: { ...mod.api, pendingEdits: mockPending },
  }
})

vi.mock('./components/ui/CoverArt', async (importOriginal) => {
  const mod = await importOriginal<typeof import('./components/ui/CoverArt')>()
  return { ...mod, evictCoverCache: mockEvict }
})

const queued: PendingEdit = {
  file: 's.mp3',
  isPodcast: false,
  title: 'Queued',
  artist: null,
  album: null,
  year: null,
  genre: null,
  coverArt: 'REMOVE',
  createdUtc: '2026-10-07T00:00:00Z',
}

function Probe() {
  usePendingEditApplied()
  return null
}

beforeEach(() => {
  vi.clearAllMocks()
  mockRefresh.mockResolvedValue(undefined)
  usePlayer.setState({
    refresh: mockRefresh,
  } as Partial<ReturnType<typeof usePlayer.getState>>)
})

describe('usePendingEditApplied', () => {
  it('evicts the cover and refreshes the library when an edit applies', async () => {
    mockPending.mockResolvedValueOnce([queued]).mockResolvedValueOnce([])
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidate = vi.spyOn(client, 'invalidateQueries')

    render(
      <QueryClientProvider client={client}>
        <Probe />
      </QueryClientProvider>,
    )

    await waitFor(() =>
      expect(client.getQueryData(['pending-edits'])).toEqual([queued]),
    )
    expect(mockEvict).not.toHaveBeenCalled()

    await act(async () => {
      await client.refetchQueries({ queryKey: ['pending-edits'] })
    })

    await waitFor(() => expect(mockEvict).toHaveBeenCalledWith('s.mp3'))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['songs'] })
    expect(mockRefresh).toHaveBeenCalled()
  })

  it('does nothing when nothing was queued', async () => {
    mockPending.mockResolvedValue([])
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <QueryClientProvider client={client}>
        <Probe />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(mockPending).toHaveBeenCalled())
    await act(async () => {
      await client.refetchQueries({ queryKey: ['pending-edits'] })
    })
    expect(mockEvict).not.toHaveBeenCalled()
  })
})
