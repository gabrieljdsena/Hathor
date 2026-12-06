import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, type DownloadJob, type Song, type VideoHit } from '../../api/client'
import { engine } from '../../audio/engine'
import { usePlayer } from '../../store/player'
import CoverArt from './CoverArt'
import Icon from './icons'
import Modal from './Modal'
import ConfirmModal from './ConfirmModal'
import { GhostButton, PrimaryButton } from './fields'
import VideoPreview from './VideoPreview'
import { evictCoverCache } from './CoverArt'
import { formatTime } from '../../store/player'

type Candidate = VideoHit & { url: string }

function youtubeId(value: string): string | null {
  const match = value.trim().match(
    /(?:youtu\.be\/|[?&]v=|\/embed\/|\/shorts\/|\/live\/)([A-Za-z0-9_-]{6,})/,
  )
  return match ? match[1] : null
}

function defaultQuery(song: Song): string {
  const artist = song.artist && song.artist !== 'Unknown' ? song.artist : ''
  return `${song.title} ${artist}`.trim()
}

// Web parity with desktop/mobile Replace: search a YouTube candidate,
// preview it, then enqueue a server-side identity-preserving swap. The
// server keeps the old tag/cover/date/playlists; only the YouTube link and
// audio bytes change. Inspired by ui/js/replace-song.js + ReplaceSongDialog.
export default function ReplaceSongModal({
  song,
  onClose,
  onReplaced,
}: {
  song: Song
  onClose: () => void
  onReplaced?: () => void
}) {
  const [query, setQuery] = useState(() => defaultQuery(song))
  const [candidates, setCandidates] = useState<Candidate[] | null>(null)
  const [searching, setSearching] = useState(false)
  const [selected, setSelected] = useState<Candidate | null>(null)
  const [preview, setPreview] = useState<Candidate | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [job, setJob] = useState<DownloadJob | null>(null)
  const [done, setDone] = useState(false)
  const seq = useRef(0)
  const alive = useRef(true)
  const previewWasPlaying = useRef(false)
  const queryClient = useQueryClient()

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const direct = /^https?:\/\//i.test(query.trim())

  const search = async (value = query) => {
    const term = value.trim()
    if (!term) {
      setError('Type a song name or a YouTube URL first.')
      return
    }
    setSelected(null)
    setMessage(null)
    setError(null)
    if (direct) {
      // Cancel any in-flight text search so it cannot overwrite this row.
      seq.current += 1
      setSearching(false)
      const id = youtubeId(term)
      setCandidates([
        {
          id: id ?? term,
          title: 'Direct YouTube URL',
          uploader: term,
          durationSec: 0,
          thumbnail: '',
          url: term,
        },
      ])
      return
    }
    const generation = ++seq.current
    setSearching(true)
    setCandidates(null)
    try {
      const hits = await api.youtubeSearch(term, 8)
      if (generation !== seq.current) return
      const rows: Candidate[] = hits.map((hit) => ({
        ...hit,
        url: `https://www.youtube.com/watch?v=${hit.id}`,
      }))
      setCandidates(rows)
      if (rows.length === 0) setError('No YouTube results.')
    } catch (e) {
      if (generation !== seq.current) return
      setCandidates([])
      setError(e instanceof Error ? e.message : 'Search failed.')
    } finally {
      if (generation === seq.current) setSearching(false)
    }
  }

  // Prefill and search once, like desktop/mobile opening the dialog.
  useEffect(() => {
    void search(defaultQuery(song))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const togglePreview = (hit: Candidate) => {
    if (preview?.id === hit.id) {
      setPreview(null)
      if (previewWasPlaying.current) {
        previewWasPlaying.current = false
        if (!usePlayer.getState().isPlaying) void usePlayer.getState().toggle()
      }
      return
    }
    previewWasPlaying.current = usePlayer.getState().isPlaying
    if (previewWasPlaying.current) void usePlayer.getState().toggle()
    setPreview(hit)
  }

  const close = () => {
    if (job && !done && job.status !== 'failed' && job.status !== 'cancelled') return
    if (previewWasPlaying.current) {
      previewWasPlaying.current = false
      if (!usePlayer.getState().isPlaying) void usePlayer.getState().toggle()
    }
    onClose()
  }

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['songs'] })
    void queryClient.invalidateQueries({ queryKey: ['song-count'] })
    void queryClient.invalidateQueries({ queryKey: ['songs-recent'] })
    void queryClient.invalidateQueries({ queryKey: ['songs-recently-played'] })
    void queryClient.invalidateQueries({ queryKey: ['artist-songs'] })
    void queryClient.invalidateQueries({ queryKey: ['album-songs'] })
    void queryClient.invalidateQueries({ queryKey: ['daily-mix'] })
    void queryClient.invalidateQueries({ queryKey: ['playlist-songs'] })
    void queryClient.invalidateQueries({ queryKey: ['playlists'] })
    void queryClient.invalidateQueries({ queryKey: ['podcasts'] })
    void queryClient.invalidateQueries({ queryKey: ['download-jobs'] })
    evictCoverCache(song.file)
  }

  const submit = async () => {
    if (!selected) return
    setConfirmOpen(false)
    setError(null)
    setDone(false)
    setPreview(null)

    // Current-track replace: pause first (desktop/mobile stop/reload) and
    // remember the spot so the same file can reload after Base64 swap.
    const position = engine.time()
    const wasPlaying = usePlayer.getState().isPlaying
    const isCurrent = usePlayer.getState().currentSong?.file === song.file
    if (isCurrent && wasPlaying) {
      try {
        await usePlayer.getState().toggle()
      } catch {
        // Pause is best effort; the server still swaps the bytes.
      }
    }

    let qid: string
    try {
      setJob({
        qid: '',
        url: selected.url,
        title: song.title,
        artist: song.artist,
        status: 'queued',
        progress: 0,
        error: null,
        filename: null,
        isPodcast: false,
        mode: 'replace',
      })
      const res = await api.replaceSongSource(song.file, selected.url)
      qid = res.qid
    } catch (e) {
      setJob(null)
      setError(e instanceof Error ? e.message : 'Replacement failed.')
      if (isCurrent && wasPlaying) void usePlayer.getState().toggle()
      return
    }

    while (alive.current) {
      try {
        const current = await api.downloadJob(qid)
        if (!alive.current) return
        setJob(current)
        if (current.status === 'done') {
          setDone(true)
          setMessage('Audio replaced. Title, artist, cover, playlists and history were kept.')
          invalidate()
          await usePlayer.getState().refresh().catch(() => {})
          if (isCurrent) {
            await usePlayer
              .getState()
              .reloadCurrent(position, wasPlaying)
              .catch(() => {})
          }
          onReplaced?.()
          window.setTimeout(() => {
            if (alive.current) onClose()
          }, 1200)
          return
        }
        if (current.status === 'failed' || current.status === 'cancelled') {
          setError(current.error || 'Replacement failed.')
          if (isCurrent && wasPlaying) void usePlayer.getState().toggle()
          return
        }
      } catch (e) {
        if (!alive.current) return
        setError(e instanceof Error ? e.message : 'Lost track of the replacement job.')
        return
      }
      await new Promise((resolve) => window.setTimeout(resolve, 800))
    }
  }

  const busy =
    !!job && job.status !== 'done' && job.status !== 'failed' && job.status !== 'cancelled'
  const progress = Math.round((job?.progress ?? 0) * 100)
  const statusText =
    job?.status === 'queued'
      ? 'Queued…'
      : job?.status === 'downloading'
        ? `Downloading replacement… ${progress}%`
        : job?.status === 'done'
          ? 'Replaced'
          : job?.status === 'failed'
            ? 'Replace failed'
            : job?.status === 'cancelled'
              ? 'Cancelled'
              : null

  return (
    <>
      <Modal open onClose={close} title="Replace song source" wide>
        <div className="flex items-center gap-3 rounded-xl border border-white/10 bg-white/[0.03] p-3">
          <CoverArt
            src={song.coverArt}
            file={song.file}
            isPodcast={song.isPodcast}
            alt={song.title}
            className="w-12 h-12 rounded-lg flex-shrink-0"
          />
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-zinc-100">{song.title}</div>
            <div className="truncate text-xs text-zinc-500">{song.artist}</div>
          </div>
        </div>

        <p className="mt-4 text-xs text-zinc-500">
          Audio and the YouTube link change. Title, artist, album, year, genre, cover,
          lyrics, playlists, history and the download date stay.
        </p>

        <div className="mt-4 flex flex-col gap-2 sm:flex-row">
          <input
            type="text"
            value={query}
            spellCheck={false}
            autoComplete="off"
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                void search()
              }
            }}
            placeholder="YouTube search or direct URL"
            className="min-w-0 flex-1 rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2.5 text-sm text-zinc-100 placeholder-zinc-500 outline-none focus:border-orange-500"
          />
          <PrimaryButton
            onClick={() => void search()}
            loading={searching}
            disabled={busy}
            className="justify-center"
          >
            Search YouTube
          </PrimaryButton>
        </div>

        {message && <p className="mt-3 text-xs text-green-300">{message}</p>}
        {error && <p className="mt-3 text-xs text-red-300">{error}</p>}
        {statusText && (
          <div className="mt-3">
            <div className="h-2 w-full overflow-hidden rounded-full bg-white/10">
              <div
                className="h-2 rounded-full bg-gradient-to-r from-orange-400 to-orange-500 transition-all"
                style={{ width: `${Math.max(2, progress)}%` }}
              />
            </div>
            <div className="mt-1 text-xs text-zinc-500">{statusText}</div>
          </div>
        )}

        <div className="mt-4 flex max-h-[38vh] flex-col gap-2 overflow-y-auto">
          {searching && (
            <div className="py-6 text-center text-sm text-zinc-500">Searching YouTube…</div>
          )}
          {!searching &&
            candidates?.map((hit) => {
              const isSelected = selected?.id === hit.id
              return (
                <div
                  key={hit.id}
                  className={`flex items-center gap-3 rounded-xl border p-2.5 transition-colors ${
                    isSelected
                      ? 'border-orange-500/70 bg-orange-500/[0.06]'
                      : 'border-white/10 bg-white/[0.03] hover:bg-white/[0.06]'
                  }`}
                >
                  <div className="h-14 w-24 flex-shrink-0 overflow-hidden rounded-lg bg-white/5">
                    {hit.thumbnail ? (
                      <img src={hit.thumbnail} alt="" loading="lazy" className="h-full w-full object-cover" />
                    ) : (
                      <div className="flex h-full w-full items-center justify-center text-zinc-600">
                        <Icon name="musicNote" className="h-6 w-6" />
                      </div>
                    )}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium text-zinc-100">{hit.title}</div>
                    <div className="truncate text-xs text-zinc-500">
                      {hit.uploader}
                      {hit.durationSec ? ` · ${formatTime(hit.durationSec)}` : ''}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => togglePreview(hit)}
                    className="rounded-full px-2.5 py-2 text-xs font-semibold text-orange-400 hover:bg-orange-500/10 cursor-pointer"
                  >
                    {preview?.id === hit.id ? 'Stop' : 'Preview'}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSelected(hit)
                      setError(null)
                    }}
                    className={`rounded-lg px-3 py-2 text-xs font-semibold cursor-pointer ${
                      isSelected
                        ? 'bg-orange-500 text-white'
                        : 'bg-white/[0.08] text-zinc-200 hover:bg-white/[0.14]'
                    }`}
                  >
                    {isSelected ? 'Selected' : 'Select'}
                  </button>
                </div>
              )
            })}
          {!searching && candidates?.length === 0 && !error && (
            <div className="py-6 text-center text-sm text-zinc-500">No candidates yet.</div>
          )}
        </div>

        <div className="mt-5 flex justify-end gap-2 border-t border-white/10 pt-4">
          <GhostButton onClick={close} disabled={busy}>
            Cancel
          </GhostButton>
          <PrimaryButton
            onClick={() => setConfirmOpen(true)}
            disabled={!selected || busy || done}
          >
            {busy ? 'Replacing…' : 'Replace selected'}
          </PrimaryButton>
          {job && !busy && !done && (
            <GhostButton
              onClick={() => {
                setJob(null)
                setError(null)
              }}
            >
              Try again
            </GhostButton>
          )}
        </div>
      </Modal>

      <Modal
        open={preview !== null}
        onClose={() => {
          setPreview(null)
          if (previewWasPlaying.current) {
            previewWasPlaying.current = false
            if (!usePlayer.getState().isPlaying) void usePlayer.getState().toggle()
          }
        }}
        title="Preview candidate"
        wide
      >
        {preview && <VideoPreview id={preview.id} title={preview.title} />}
      </Modal>

      <ConfirmModal
        open={confirmOpen && !!selected}
        title="Replace audio?"
        message={
          selected
            ? `Replace the audio of "${song.title}" with "${selected.title}"? Metadata, cover, lyrics, playlists and history stay. The YouTube link and audio bytes change.`
            : ''
        }
        confirmLabel="Replace"
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => void submit()}
      />
    </>
  )
}

