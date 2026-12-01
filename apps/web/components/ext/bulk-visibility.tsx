'use client'

/**
 * Garlomedia fork: show / hide videos from the client and share in bulk, on the
 * project page. The server (`apps/api/ext/bulk.py`) decides and enforces all of
 * it; these components only offer what the signed-in person may do.
 *
 * Visibility lives on each video. A folder is a quick way to reach every video
 * in it, its subfolders' included: "Hide everything in this folder" hides each
 * of them, and the client does not see a folder whose videos are all hidden.
 *
 * Mounted from `app/(dashboard)/projects/[id]/page.tsx` through three props of
 * `AssetGrid` (assetBadge, folderInfo, selectionExtras) and its `actions`.
 */

import * as React from 'react'
import useSWR from 'swr'
import * as Dialog from '@radix-ui/react-dialog'
import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import {
  ChevronDown, Eye, EyeOff, Link2, Send, SlidersHorizontal, Upload, UserPlus, X,
} from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { menuContentClass, menuItemClass, menuLabelClass } from '@/components/shared/item-menu'
import type { GridSelection } from '@/components/projects/asset-grid'
import type { Asset, Folder, ShareLinkListItem } from '@/types'

export type AssetVisibility = 'public' | 'internal'
export type VisibilityFilter = 'all' | 'public' | 'internal'

export interface Selection {
  asset_ids?: string[]
  folder_ids?: string[]
  whole_project?: boolean
}

interface SelectionSummary {
  total: number
  hidden: number
  visible: number
  unpublished_latest: number
}

interface FolderVisibility {
  folder_id: string
  total: number
  hidden: number
}

interface PublishResult {
  published: number
  already: number
  shown_assets: number
  skipped: { asset_id: string; name: string; reason: 'no_version' | 'not_ready' | 'unchecked'; unchecked: number }[]
}

/** Who may use what. The page knows the project role. */
export interface VisibilityRights {
  /** Owner or editor (or an admin): sees hidden videos, may hide and share. */
  team: boolean
  /** Owner (or an admin): may show to the client and publish. */
  manager: boolean
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

function errorText(err: unknown, fallback: string) {
  return err instanceof ApiError ? err.detail : fallback
}

// ── Data ───────────────────────────────────────────────────────────────────────

/** Hidden counts per folder, for the folder cards. Team only. */
export function useFolderVisibility(projectId: string, enabled: boolean) {
  const { data, mutate } = useSWR<FolderVisibility[]>(
    enabled ? `/ext/projects/${projectId}/folder-visibility` : null,
    (path: string) => api.get<FolderVisibility[]>(path),
  )
  const byId = React.useMemo(() => new Map((data ?? []).map((f) => [f.folder_id, f])), [data])
  return { byId, mutate }
}

export function filterByVisibility<T extends Pick<Asset, 'visibility'>>(assets: T[], filter: VisibilityFilter): T[] {
  if (filter === 'all') return assets
  return assets.filter((a) => (a.visibility ?? 'public') === filter)
}

// ── Marks ──────────────────────────────────────────────────────────────────────

export function HiddenMark({ asset }: { asset: Pick<Asset, 'visibility'> }) {
  if (asset.visibility !== 'internal') return null
  return (
    <span
      title="Hidden from the client"
      aria-label="Hidden from the client"
      data-testid="hidden-mark"
      className="mr-1 inline-flex align-[-2px] text-text-tertiary"
    >
      <EyeOff className="h-3.5 w-3.5" />
    </span>
  )
}

export function folderInfoFor(byId: Map<string, FolderVisibility>) {
  return function FolderHiddenInfo(folder: Folder): React.ReactNode {
    const f = byId.get(folder.id)
    if (!f || f.hidden === 0) return null
    const text = f.hidden === f.total ? 'hidden from client' : `${f.hidden} of ${f.total} hidden`
    return (
      <span data-testid="folder-hidden-info" className="inline-flex items-center gap-1" title="Videos hidden from the client, subfolders included">
        {' · '}
        <EyeOff className="inline h-3 w-3" />
        {text}
      </span>
    )
  }
}

// ── The one dialog every bulk action goes through ──────────────────────────────

type Action =
  | { kind: 'hide' | 'show' | 'publish'; selection: Selection; label: string }
  | { kind: 'add-to-link'; selection: Selection; label: string }
  | { kind: 'share-person'; selection: Selection; label: string }
  | { kind: 'links' }

interface ActionsContextValue {
  run: (action: Action) => void
}

const ActionsContext = React.createContext<ActionsContextValue | null>(null)

function useActions() {
  const ctx = React.useContext(ActionsContext)
  if (!ctx) throw new Error('Bulk visibility tools need <BulkVisibilityProvider>')
  return ctx
}

/**
 * Holds the open dialog. `onChanged` is called after anything changed, so the
 * page reloads its lists.
 */
export function BulkVisibilityProvider({
  projectId, rights, onChanged, onDone, children,
}: {
  projectId: string
  rights: VisibilityRights
  onChanged: () => void
  /** Shown after an action, e.g. a toast. */
  onDone: (message: string, isError?: boolean) => void
  children: React.ReactNode
}) {
  const [action, setAction] = React.useState<Action | null>(null)
  const value = React.useMemo(() => ({ run: setAction }), [])
  const close = () => setAction(null)
  return (
    <ActionsContext.Provider value={value}>
      {children}
      {action && (action.kind === 'hide' || action.kind === 'show' || action.kind === 'publish') && (
        <VisibilityDialog
          projectId={projectId} action={action} onClose={close}
          onChanged={onChanged} onDone={onDone}
        />
      )}
      {action?.kind === 'add-to-link' && (
        <AddToLinkDialog projectId={projectId} action={action} onClose={close} onDone={onDone} />
      )}
      {action?.kind === 'share-person' && (
        <SharePersonDialog projectId={projectId} action={action} onClose={close} onDone={onDone} />
      )}
      {action?.kind === 'links' && (
        <ManageLinksDialog projectId={projectId} onClose={close} onDone={onDone} rights={rights} />
      )}
    </ActionsContext.Provider>
  )
}

function Shell({
  title, description, onClose, children, wide = false,
}: { title: string; description?: React.ReactNode; onClose: () => void; children: React.ReactNode; wide?: boolean }) {
  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open) onClose() }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm" />
        <Dialog.Content
          className={cn(
            'fixed left-1/2 top-1/2 z-50 w-full -translate-x-1/2 -translate-y-1/2 rounded-xl border border-border bg-bg-secondary p-5 shadow-xl',
            wide ? 'max-w-2xl' : 'max-w-md',
          )}
        >
          <Dialog.Close className="absolute right-3 top-3 text-text-tertiary hover:text-text-primary" aria-label="Close">
            <X className="h-4 w-4" />
          </Dialog.Close>
          <Dialog.Title className="text-sm font-semibold text-text-primary">{title}</Dialog.Title>
          {description && (
            <Dialog.Description className="mt-1.5 text-sm leading-relaxed text-text-tertiary">
              {description}
            </Dialog.Description>
          )}
          <div className="mt-4">{children}</div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

function useSummary(projectId: string, selection: Selection) {
  const key = JSON.stringify(selection)
  return useSWR<SelectionSummary>(
    ['bulk-resolve', projectId, key],
    () => api.post<SelectionSummary>(`/ext/projects/${projectId}/bulk/resolve`, selection),
    { revalidateOnFocus: false },
  )
}

function VisibilityDialog({
  projectId, action, onClose, onChanged, onDone,
}: {
  projectId: string
  action: Extract<Action, { kind: 'hide' | 'show' | 'publish' }>
  onClose: () => void
  onChanged: () => void
  onDone: (message: string, isError?: boolean) => void
}) {
  const { data: summary, error: summaryError } = useSummary(projectId, action.selection)
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [showAssets, setShowAssets] = React.useState(true)
  const [force, setForce] = React.useState(false)

  const title = {
    hide: `Hide ${action.label} from the client`,
    show: `Show ${action.label} to the client`,
    publish: `Publish the latest versions of ${action.label}`,
  }[action.kind]

  let description: React.ReactNode = 'Counting videos…'
  if (summaryError) description = errorText(summaryError, 'Could not count the videos')
  else if (summary) {
    if (action.kind === 'hide') {
      description = summary.visible === 0
        ? `All ${plural(summary.total, 'video')} are hidden already.`
        : `${plural(summary.visible, 'video')} will be hidden from the client, with every version and comment on ${summary.visible === 1 ? 'it' : 'them'}. Share links stop showing ${summary.visible === 1 ? 'it' : 'them'}; the team still sees everything.`
    } else if (action.kind === 'show') {
      description = summary.hidden === 0
        ? `All ${plural(summary.total, 'video')} are visible already.`
        : `${plural(summary.hidden, 'video')} will become visible to the client and on every share link that includes ${summary.hidden === 1 ? 'it' : 'them'}. Only published versions are shown${summary.unpublished_latest ? `; ${plural(summary.unpublished_latest, 'video')} still ${summary.unpublished_latest === 1 ? 'has' : 'have'} an unpublished newest version` : ''}.`
    } else {
      description = summary.unpublished_latest === 0 && summary.hidden === 0
        ? `The newest version of all ${plural(summary.total, 'video')} is already with the client.`
        : `${plural(summary.unpublished_latest, 'newest version')} will be published to the client.`
    }
  }

  const nothingToDo = !!summary && (
    (action.kind === 'hide' && summary.visible === 0) ||
    (action.kind === 'show' && summary.hidden === 0) ||
    (action.kind === 'publish' && summary.unpublished_latest === 0 && (!showAssets || summary.hidden === 0))
  )

  async function confirm() {
    setBusy(true)
    setError(null)
    try {
      if (action.kind === 'publish') {
        const r = await api.post<PublishResult>(`/ext/projects/${projectId}/bulk/publish-latest`, {
          selection: action.selection, show_assets: showAssets, force,
        })
        const parts = [`Published ${plural(r.published, 'version')}`]
        if (r.shown_assets) parts.push(`showed ${plural(r.shown_assets, 'video')}`)
        if (r.skipped.length) {
          const unchecked = r.skipped.filter((s) => s.reason === 'unchecked').length
          parts.push(`skipped ${r.skipped.length}${unchecked ? ` (${unchecked} with earlier comments not fix-checked)` : ''}`)
        }
        onDone(parts.join(', '))
      } else {
        const r = await api.post<{ changed: number }>(`/ext/projects/${projectId}/bulk/visibility`, {
          selection: action.selection, visibility: action.kind === 'hide' ? 'internal' : 'public',
        })
        onDone(`${action.kind === 'hide' ? 'Hid' : 'Showed'} ${plural(r.changed, 'video')}`)
      }
      onChanged()
      onClose()
    } catch (err) {
      setError(errorText(err, 'That did not work'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Shell title={title} description={description} onClose={onClose}>
      {action.kind === 'publish' && (
        <div className="space-y-2 text-sm text-text-secondary">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={showAssets} onChange={(e) => setShowAssets(e.target.checked)} />
            Also show hidden videos to the client{summary?.hidden ? ` (${summary.hidden})` : ''}
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
            Publish even where earlier comments are not fix-checked yet
          </label>
        </div>
      )}
      {error && <p role="alert" className="mt-3 text-xs text-status-error">{error}</p>}
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="secondary" size="sm" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button
          size="sm" onClick={confirm} loading={busy}
          disabled={!summary || nothingToDo}
          variant={action.kind === 'hide' ? 'secondary' : 'primary'}
        >
          {{ hide: 'Hide', show: 'Show to client', publish: 'Publish' }[action.kind]}
        </Button>
      </div>
    </Shell>
  )
}

function useProjectLinks(projectId: string) {
  const links = useSWR<ShareLinkListItem[]>(
    `/projects/${projectId}/share-links`, (p: string) => api.get<ShareLinkListItem[]>(p),
  )
  const hidden = useSWR<{ link_id: string; hidden: number }[]>(
    `/ext/projects/${projectId}/share-links/hidden`, (p: string) => api.get<{ link_id: string; hidden: number }[]>(p),
  )
  const hiddenById = React.useMemo(
    () => new Map((hidden.data ?? []).map((h) => [h.link_id, h.hidden])), [hidden.data],
  )
  return { links, hiddenById, refresh: () => { links.mutate(); hidden.mutate() } }
}

function AddToLinkDialog({
  projectId, action, onClose, onDone,
}: {
  projectId: string
  action: Extract<Action, { kind: 'add-to-link' }>
  onClose: () => void
  onDone: (message: string, isError?: boolean) => void
}) {
  const { links } = useProjectLinks(projectId)
  const [query, setQuery] = React.useState('')
  const [busy, setBusy] = React.useState<string | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const shown = (links.data ?? []).filter((l) => !query || l.title.toLowerCase().includes(query.toLowerCase()))

  async function add(link: ShareLinkListItem) {
    setBusy(link.id)
    setError(null)
    try {
      const r = await api.post<{ added: number; already_included: number }>(`/ext/share-links/${link.id}/items`, {
        asset_ids: action.selection.asset_ids ?? [], folder_ids: action.selection.folder_ids ?? [],
      })
      onDone(`Added ${plural(r.added, 'item')} to “${link.title}”${r.already_included ? `, ${r.already_included} already in it` : ''}`)
      onClose()
    } catch (err) {
      setError(errorText(err, 'Could not add to the link'))
    } finally {
      setBusy(null)
    }
  }

  return (
    <Shell title={`Add ${action.label} to a share link`} description="Hidden videos are added too; the link shows them once they are shown to the client." onClose={onClose}>
      <Input placeholder="Search links" value={query} onChange={(e) => setQuery(e.target.value)} />
      <div className="mt-3 max-h-72 overflow-y-auto rounded-lg border border-border">
        {!links.data && <p className="p-3 text-sm text-text-tertiary">Loading…</p>}
        {links.data && shown.length === 0 && <p className="p-3 text-sm text-text-tertiary">No share links yet.</p>}
        {shown.map((l) => (
          <button
            key={l.id}
            onClick={() => add(l)}
            disabled={busy !== null}
            className="flex w-full items-center gap-2 border-b border-border px-3 py-2 text-left text-sm last:border-b-0 hover:bg-bg-hover disabled:opacity-50"
          >
            <Link2 className="h-4 w-4 shrink-0 text-text-tertiary" />
            <span className="min-w-0 flex-1 truncate text-text-primary">{l.title || l.target_name}</span>
            {!l.is_enabled && <span className="text-xs text-text-tertiary">off</span>}
            {busy === l.id && <span className="text-xs text-text-tertiary">Adding…</span>}
          </button>
        ))}
      </div>
      {error && <p role="alert" className="mt-3 text-xs text-status-error">{error}</p>}
    </Shell>
  )
}

function SharePersonDialog({
  projectId, action, onClose, onDone,
}: {
  projectId: string
  action: Extract<Action, { kind: 'share-person' }>
  onClose: () => void
  onDone: (message: string, isError?: boolean) => void
}) {
  const [email, setEmail] = React.useState('')
  const [permission, setPermission] = React.useState<'view' | 'comment' | 'approve'>('comment')
  const [notify, setNotify] = React.useState(true)
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)

  async function share() {
    setBusy(true)
    setError(null)
    try {
      const r = await api.post<{ shared: number }>(`/ext/projects/${projectId}/bulk/direct-share`, {
        selection: action.selection, email: email.trim(), permission, notify,
      })
      onDone(`Shared ${plural(r.shared, 'item')} with ${email.trim()}`)
      onClose()
    } catch (err) {
      setError(errorText(err, 'Could not share'))
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    setBusy(true)
    setError(null)
    try {
      const r = await api.post<{ removed: number }>(`/ext/projects/${projectId}/bulk/direct-share/remove`, {
        selection: action.selection, email: email.trim(),
      })
      onDone(`Removed ${email.trim()}'s direct access from ${plural(r.removed, 'item')}`)
      onClose()
    } catch (err) {
      setError(errorText(err, 'Could not remove access'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Shell
      title={`Share ${action.label} with a person`}
      description="They get direct access to each selected folder and video, and one email for the lot. Hidden videos stay out of their sight until shown."
      onClose={onClose}
    >
      <div className="space-y-3">
        <Input type="email" placeholder="name@company.com" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />
        <div className="flex items-center gap-2 text-sm text-text-secondary">
          <span>Can</span>
          <select
            value={permission}
            onChange={(e) => setPermission(e.target.value as typeof permission)}
            className="rounded border border-border bg-bg-tertiary px-2 py-1 text-sm text-text-primary"
          >
            <option value="view">view</option>
            <option value="comment">comment</option>
            <option value="approve">approve</option>
          </select>
        </div>
        <label className="flex items-center gap-2 text-sm text-text-secondary">
          <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} />
          Email them
        </label>
      </div>
      {error && <p role="alert" className="mt-3 text-xs text-status-error">{error}</p>}
      <div className="mt-5 flex justify-between gap-2">
        <Button variant="ghost" size="sm" onClick={remove} disabled={busy || !email.trim()}>
          Remove their access
        </Button>
        <div className="flex gap-2">
          <Button variant="secondary" size="sm" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button size="sm" onClick={share} loading={busy} disabled={!email.trim()}>Share</Button>
        </div>
      </div>
    </Shell>
  )
}

function ManageLinksDialog({
  projectId, onClose, onDone, rights,
}: {
  projectId: string
  onClose: () => void
  onDone: (message: string, isError?: boolean) => void
  rights: VisibilityRights
}) {
  const { links, hiddenById, refresh } = useProjectLinks(projectId)
  const [picked, setPicked] = React.useState<Set<string>>(new Set())
  const [busy, setBusy] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [expiry, setExpiry] = React.useState('')
  // Delete asks twice: the second click within the same pick deletes.
  const [confirmDelete, setConfirmDelete] = React.useState(false)
  const all = links.data ?? []
  const allPicked = all.length > 0 && picked.size === all.length

  const toggle = (id: string) => { setConfirmDelete(false); setPicked((prev) => {
    const next = new Set(prev)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  }) }

  async function apply(body: Record<string, unknown>, message: string) {
    setBusy(true)
    setError(null)
    try {
      await api.post(`/ext/projects/${projectId}/share-links/bulk`, { link_ids: Array.from(picked), ...body })
      onDone(message)
      refresh()
      if (body.action === 'delete') { setPicked(new Set()); setConfirmDelete(false) }
    } catch (err) {
      setError(errorText(err, 'Could not change the links'))
    } finally {
      setBusy(false)
    }
  }

  const n = picked.size
  const what = plural(n, 'link')
  return (
    <Shell title="Share links" description="Pick links and change them together. “Hidden” counts videos a link would show once they are shown to the client." onClose={onClose} wide>
      <div className="max-h-80 overflow-y-auto rounded-lg border border-border">
        <label className="flex items-center gap-3 border-b border-border bg-bg-tertiary/50 px-3 py-2 text-xs font-medium uppercase tracking-wide text-text-tertiary">
          <input
            type="checkbox" checked={allPicked}
            onChange={() => { setConfirmDelete(false); setPicked(allPicked ? new Set() : new Set(all.map((l) => l.id))) }}
            aria-label="Pick all links"
          />
          <span className="flex-1">Link</span>
          <span className="w-20">Access</span>
          <span className="w-24">Expires</span>
          <span className="w-16 text-right">Hidden</span>
        </label>
        {!links.data && <p className="p-3 text-sm text-text-tertiary">Loading…</p>}
        {links.data && all.length === 0 && <p className="p-3 text-sm text-text-tertiary">No share links yet.</p>}
        {all.map((l) => (
          <label key={l.id} className="flex cursor-pointer items-center gap-3 border-b border-border px-3 py-2 text-sm last:border-b-0 hover:bg-bg-hover">
            <input type="checkbox" checked={picked.has(l.id)} onChange={() => toggle(l.id)} />
            <span className={cn('min-w-0 flex-1 truncate', l.is_enabled ? 'text-text-primary' : 'text-text-tertiary line-through')}>
              {l.title || l.target_name}
            </span>
            <span className="w-20 text-text-secondary">{l.permission}</span>
            <span className="w-24 text-text-tertiary">
              {l.expires_at ? new Date(l.expires_at).toLocaleDateString() : '—'}
            </span>
            <span className="w-16 text-right text-text-tertiary">
              {hiddenById.get(l.id) ? (
                <span className="inline-flex items-center gap-1" title="Hidden videos this link would show"><EyeOff className="h-3 w-3" />{hiddenById.get(l.id)}</span>
              ) : '—'}
            </span>
          </label>
        ))}
      </div>

      <div className={cn('mt-4 flex flex-wrap items-center gap-2', n === 0 && 'pointer-events-none opacity-50')}>
        <span className="text-sm text-text-secondary">{n ? `${what}:` : 'Pick links to change them'}</span>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => apply({ is_enabled: true }, `Turned on ${what}`)}>Turn on</Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => apply({ is_enabled: false }, `Turned off ${what}`)}>Turn off</Button>
        <select
          disabled={busy}
          defaultValue=""
          onChange={(e) => {
            const v = e.target.value
            e.target.value = ''
            if (v) apply({ permission: v }, `${what} set to ${v}`)
          }}
          className="h-8 rounded border border-border bg-bg-tertiary px-2 text-sm text-text-primary"
          aria-label="Set access"
        >
          <option value="">Access…</option>
          <option value="view">View</option>
          <option value="comment">Comment</option>
          <option value="approve">Approve</option>
        </select>
        <select
          disabled={busy}
          defaultValue=""
          onChange={(e) => {
            const v = e.target.value
            e.target.value = ''
            if (v) apply({ allow_download: v === 'on' }, `Downloads ${v} for ${what}`)
          }}
          className="h-8 rounded border border-border bg-bg-tertiary px-2 text-sm text-text-primary"
          aria-label="Downloads"
        >
          <option value="">Downloads…</option>
          <option value="on">Allow</option>
          <option value="off">Don’t allow</option>
        </select>
        <input
          type="date" value={expiry} onChange={(e) => setExpiry(e.target.value)}
          className="h-8 rounded border border-border bg-bg-tertiary px-2 text-sm text-text-primary"
          aria-label="Expiry date"
        />
        <Button
          size="sm" variant="secondary" disabled={busy || !expiry}
          onClick={() => apply({ expires_at: new Date(`${expiry}T23:59:59`).toISOString() }, `Expiry set on ${what}`)}
        >
          Set expiry
        </Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => apply({ clear_expiry: true }, `Expiry removed from ${what}`)}>No expiry</Button>
        {rights.team && (
          <Button
            size="sm" variant="destructive" disabled={busy}
            onClick={() => (confirmDelete ? apply({ action: 'delete' }, `Deleted ${what}`) : setConfirmDelete(true))}
          >
            {confirmDelete ? `Delete ${what} for good?` : 'Delete'}
          </Button>
        )}
      </div>
      {error && <p role="alert" className="mt-3 text-xs text-status-error">{error}</p>}
    </Shell>
  )
}

// ── Where the tools are offered ────────────────────────────────────────────────

function describe(sel: GridSelection) {
  const parts = []
  if (sel.folderIds.length) parts.push(plural(sel.folderIds.length, 'folder'))
  if (sel.assetIds.length) parts.push(plural(sel.assetIds.length, 'video'))
  return parts.join(' and ')
}

/**
 * In the selection bar: pick by visibility, then hide, show, publish, add to a
 * share link or share with a person. A selected folder stands for everything in it.
 */
export function SelectionVisibilityActions({
  selection, assets, rights,
}: {
  selection: GridSelection
  /** What the grid shows now, for "select every hidden one". */
  assets: Pick<Asset, 'id' | 'visibility'>[]
  rights: VisibilityRights
}) {
  const { run } = useActions()
  if (!rights.team) return null
  const sel: Selection = { asset_ids: selection.assetIds, folder_ids: selection.folderIds }
  const label = describe(selection)
  const pick = (v: AssetVisibility) =>
    selection.select(assets.filter((a) => (a.visibility ?? 'public') === v).map((a) => a.id), selection.folderIds)

  return (
    <div className="flex flex-wrap items-center gap-1" data-testid="bulk-visibility-actions">
      <DropdownMenu.Root>
        <DropdownMenu.Trigger asChild>
          <Button variant="ghost" size="sm" className="gap-1">Select <ChevronDown className="h-3.5 w-3.5" /></Button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content className={menuContentClass} sideOffset={6}>
            <DropdownMenu.Item className={menuItemClass} onSelect={() => selection.select(assets.map((a) => a.id), selection.folderIds)}>
              Every video shown here
            </DropdownMenu.Item>
            <DropdownMenu.Item className={menuItemClass} onSelect={() => pick('internal')}>
              <EyeOff className="h-4 w-4" /> Only hidden videos
            </DropdownMenu.Item>
            <DropdownMenu.Item className={menuItemClass} onSelect={() => pick('public')}>
              <Eye className="h-4 w-4" /> Only visible videos
            </DropdownMenu.Item>
            <DropdownMenu.Item
              className={menuItemClass}
              onSelect={() => {
                const chosen = new Set(selection.assetIds)
                selection.select(assets.filter((a) => !chosen.has(a.id)).map((a) => a.id), [])
              }}
            >
              Invert (videos)
            </DropdownMenu.Item>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
      <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => run({ kind: 'hide', selection: sel, label })}>
        <EyeOff className="h-4 w-4" /> Hide
      </Button>
      {rights.manager && (
        <>
          <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => run({ kind: 'show', selection: sel, label })}>
            <Eye className="h-4 w-4" /> Show
          </Button>
          <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => run({ kind: 'publish', selection: sel, label })}>
            <Upload className="h-4 w-4" /> Publish latest
          </Button>
        </>
      )}
      <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => run({ kind: 'add-to-link', selection: sel, label })}>
        <Link2 className="h-4 w-4" /> Add to link
      </Button>
      <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => run({ kind: 'share-person', selection: sel, label })}>
        <UserPlus className="h-4 w-4" /> Share with…
      </Button>
    </div>
  )
}

/**
 * In the toolbar: what the grid shows, and the same tools for the folder that
 * is open (or the whole project) without selecting anything.
 */
export function VisibilityToolbar({
  rights, currentFolderId, currentFolderName, filter, onFilterChange,
}: {
  rights: VisibilityRights
  currentFolderId: string | null
  currentFolderName?: string
  filter: VisibilityFilter
  onFilterChange: (f: VisibilityFilter) => void
}) {
  const { run } = useActions()
  if (!rights.team) return null
  const sel: Selection = currentFolderId ? { folder_ids: [currentFolderId] } : { whole_project: true }
  const label = currentFolderId ? `everything in “${currentFolderName ?? 'this folder'}”` : 'everything in the project'
  const filterLabel = { all: 'All videos', public: 'Visible to client', internal: 'Hidden from client' }[filter]

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <Button variant="secondary" size="sm" className="gap-1.5" aria-label="Client visibility" title="Client visibility">
          {filter === 'internal' ? <EyeOff className="h-4 w-4" /> : <SlidersHorizontal className="h-4 w-4" />}
          {/* The toolbar is full: the label only while a filter is on. */}
          {filter !== 'all' && <span className="hidden sm:inline">{filterLabel}</span>}
          <ChevronDown className="h-3.5 w-3.5" />
        </Button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content className={menuContentClass} sideOffset={6} align="end">
          <DropdownMenu.Label className={menuLabelClass}>Show</DropdownMenu.Label>
          <DropdownMenu.RadioGroup value={filter} onValueChange={(v) => onFilterChange(v as VisibilityFilter)}>
            {(['all', 'public', 'internal'] as const).map((f) => (
              <DropdownMenu.RadioItem key={f} value={f} className={menuItemClass}>
                <span className="w-3">{filter === f ? '✓' : ''}</span>
                {{ all: 'All videos', public: 'Visible to client', internal: 'Hidden from client' }[f]}
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
          <DropdownMenu.Separator className="my-1 h-px bg-border" />
          <DropdownMenu.Label className={menuLabelClass}>
            {currentFolderId ? 'This folder, subfolders too' : 'Whole project'}
          </DropdownMenu.Label>
          <DropdownMenu.Item className={menuItemClass} onSelect={() => run({ kind: 'hide', selection: sel, label })}>
            <EyeOff className="h-4 w-4" /> Hide all from client
          </DropdownMenu.Item>
          {rights.manager && (
            <>
              <DropdownMenu.Item className={menuItemClass} onSelect={() => run({ kind: 'show', selection: sel, label })}>
                <Eye className="h-4 w-4" /> Show all to client
              </DropdownMenu.Item>
              <DropdownMenu.Item className={menuItemClass} onSelect={() => run({ kind: 'publish', selection: sel, label })}>
                <Send className="h-4 w-4" /> Publish all latest versions
              </DropdownMenu.Item>
            </>
          )}
          <DropdownMenu.Separator className="my-1 h-px bg-border" />
          <DropdownMenu.Item className={menuItemClass} onSelect={() => run({ kind: 'links' })}>
            <Link2 className="h-4 w-4" /> Manage share links…
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  )
}

/** The name of folder `id` in the project's folder tree. */
export function folderNameIn(
  tree: { id: string; name: string; children?: unknown[] }[] | undefined,
  id: string | null,
): string | undefined {
  if (!tree || !id) return undefined
  for (const node of tree) {
    if (node.id === id) return node.name
    const found = folderNameIn(node.children as typeof tree, id)
    if (found) return found
  }
  return undefined
}
