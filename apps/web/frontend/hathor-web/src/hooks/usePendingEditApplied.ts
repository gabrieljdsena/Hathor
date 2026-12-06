import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type PendingEdit } from '../api/client'
import { evictCoverCache } from '../components/ui/CoverArt'
import { usePlayer } from '../store/player'

// Deferred metadata edits are written server-side when the track changes
// (or playback stops). The client that saved one only gets a 202 and the
// old cover URL stays browser-cached (max-age=3600), so title/artist/cover
// edits appeared "not applied" until a manual refresh. Watch the shared
// pending list: any file that disappears was applied (or discarded), so
// evict its cover version and refresh the library reads.
const SONG_KEYS = [
  'songs',
  'song-count',
  'songs-recent',
  'songs-recently-played',
  'artist-songs',
  'album-songs',
  'daily-mix',
  'playlist-songs',
  'playlists',
  'podcasts',
]

export function usePendingEditApplied() {
  const queryClient = useQueryClient()
  const previous = useRef<Set<string> | null>(null)
  const { data } = useQuery({
    queryKey: ['pending-edits'],
    queryFn: api.pendingEdits,
    staleTime: 1000 * 30,
    // While something is queued, poll so an apply triggered by another
    // device (or the queue-exhausted stop path) is noticed without waiting
    // for the next user navigation.
    refetchInterval: (query) =>
      ((query.state.data as PendingEdit[] | undefined)?.length ?? 0) > 0 ? 5000 : false,
  })

  useEffect(() => {
    if (!data) return
    const current = new Set(data.map((entry) => entry.file))
    const before = previous.current
    previous.current = current
    if (!before) return

    const applied = [...before].filter((file) => !current.has(file))
    if (applied.length === 0) return

    for (const file of applied) evictCoverCache(file)
    for (const key of SONG_KEYS) {
      void queryClient.invalidateQueries({ queryKey: [key] })
    }
    void usePlayer.getState().refresh().catch(() => {})
  }, [data, queryClient])
}
