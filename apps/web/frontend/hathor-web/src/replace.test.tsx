import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ReplaceSongModal from './components/ui/ReplaceSongModal'
import { usePlayer } from './store/player'
import type { Song } from './api/client'

const song: Song = {
  file: 'keep.mp3',
  artist: 'Old Artist',
  title: 'Keep Me',
  album: 'Old Album',
  year: '1999',
  duration: 200,
  coverArt: null,
  dateDownload: '2024-01-01T00:00:00Z',
}

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

function stubFetch(handler: (input: unknown, init?: RequestInit) => unknown) {
  const calls: { input: unknown; init?: RequestInit }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: unknown, init?: RequestInit) => {
      calls.push({ input, init })
      return jsonResponse(await handler(input, init))
    }),
  )
  return calls
}

function renderModal(spy = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ReplaceSongModal song={song} onClose={() => {}} onReplaced={spy} />
    </QueryClientProvider>,
  )
  return spy
}

beforeEach(() => {
  usePlayer.setState({
    currentSong: null,
    isPlaying: false,
    queue: [],
  } as Partial<ReturnType<typeof usePlayer.getState>>)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('ReplaceSongModal', () => {
  it('searches, selects and submits the identity-preserving replace job', async () => {
    const calls = stubFetch((input) => {
      const url = String(input)
      if (url.includes('/youtube/search')) {
        return [
          {
            id: 'vid123',
            title: 'Better Take',
            uploader: 'M83',
            durationSec: 240,
            thumbnail: '',
          },
        ]
      }
      if (url.includes('/songs/keep.mp3/replace')) return { qid: 'q1' }
      if (url.endsWith('/downloads/q1')) {
        return {
          qid: 'q1',
          url: 'https://www.youtube.com/watch?v=vid123',
          title: 'Keep Me',
          artist: 'Old Artist',
          status: 'done',
          progress: 1,
          error: null,
          filename: 'keep.mp3',
          isPodcast: false,
          mode: 'replace',
        }
      }
      if (url.endsWith('/player/state')) {
        return {
          currentSong: null,
          isPlaying: false,
          positionSec: 0,
          volume: 1,
          shuffle: false,
          repeat: false,
          queue: [],
          source: null,
          firstPlay: true,
        }
      }
      return []
    })
    const spy = renderModal()

    expect(await screen.findByText('Better Take')).toBeInTheDocument()
    fireEvent.click(screen.getAllByText('Select')[0])
    fireEvent.click(screen.getByRole('button', { name: 'Replace selected' }))
    expect(screen.getByText('Replace audio?')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Replace' }))

    expect(
      await screen.findByText(/Audio replaced\. Title, artist, cover/),
    ).toBeInTheDocument()
    const post = calls.find(
      (call) =>
        String(call.input).includes('/songs/keep.mp3/replace') &&
        call.init?.method === 'POST',
    )
    expect(String(post?.init?.body)).toContain(
      '"Url":"https://www.youtube.com/watch?v=vid123"',
    )
    expect(spy).toHaveBeenCalled()
  })

  it('accepts a direct YouTube URL without searching', async () => {
    const calls = stubFetch((input) => {
      const url = String(input)
      if (url.includes('/songs/keep.mp3/replace')) return { qid: 'q2' }
      if (url.endsWith('/downloads/q2')) {
        return {
          qid: 'q2',
          url: 'https://youtu.be/direct123',
          title: 'Keep Me',
          artist: 'Old Artist',
          status: 'done',
          progress: 1,
          error: null,
          filename: 'keep.mp3',
          isPodcast: false,
          mode: 'replace',
        }
      }
      if (url.endsWith('/player/state')) {
        return {
          currentSong: null,
          isPlaying: false,
          positionSec: 0,
          volume: 1,
          shuffle: false,
          repeat: false,
          queue: [],
          source: null,
          firstPlay: true,
        }
      }
      return []
    })
    renderModal()

    // The modal auto-searches on open; clear those calls before the direct
    // URL interaction so the assertion below only covers this flow.
    await screen.findByText(/No YouTube results\./)
    calls.length = 0
    const input = screen.getByPlaceholderText('YouTube search or direct URL')
    fireEvent.change(input, {
      target: { value: 'https://youtu.be/direct123' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Search YouTube' }))
    expect(await screen.findByText('Direct YouTube URL')).toBeInTheDocument()
    fireEvent.click(screen.getAllByText('Select')[0])
    fireEvent.click(screen.getByRole('button', { name: 'Replace selected' }))
    fireEvent.click(screen.getByRole('button', { name: 'Replace' }))

    expect(
      await screen.findByText(/Audio replaced\. Title, artist, cover/),
    ).toBeInTheDocument()
    const post = calls.find(
      (call) =>
        String(call.input).includes('/songs/keep.mp3/replace') &&
        call.init?.method === 'POST',
    )
    expect(String(post?.init?.body)).toContain(
      '"Url":"https://youtu.be/direct123"',
    )
    expect(
      calls.some((call) => String(call.input).includes('/youtube/search')),
    ).toBe(false)
  })

  it('shows a replacement failure without closing', async () => {
    stubFetch((input) => {
      const url = String(input)
      if (url.includes('/youtube/search')) {
        return [
          {
            id: 'vid123',
            title: 'Better Take',
            uploader: 'M83',
            durationSec: 240,
            thumbnail: '',
          },
        ]
      }
      if (url.includes('/songs/keep.mp3/replace')) return { qid: 'q3' }
      if (url.endsWith('/downloads/q3')) {
        return {
          qid: 'q3',
          url: 'https://www.youtube.com/watch?v=vid123',
          title: 'Keep Me',
          artist: 'Old Artist',
          status: 'failed',
          progress: 0.9,
          error: 'Replace failed: file is locked',
          filename: null,
          isPodcast: false,
          mode: 'replace',
        }
      }
      return []
    })
    renderModal()

    expect(await screen.findByText('Better Take')).toBeInTheDocument()
    fireEvent.click(screen.getAllByText('Select')[0])
    fireEvent.click(screen.getByRole('button', { name: 'Replace selected' }))
    fireEvent.click(screen.getByRole('button', { name: 'Replace' }))

    expect(await screen.findByText(/file is locked/)).toBeInTheDocument()
    expect(screen.getByText('Replace song source')).toBeInTheDocument()
  })
})
