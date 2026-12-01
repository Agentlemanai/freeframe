import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SWRConfig } from 'swr'
import type { Asset, Folder } from '@/types'

// What the server answers (apps/api/ext/bulk.py decides all of it).
const server = vi.hoisted(() => ({
  posts: [] as Array<[string, unknown]>,
  summary: { total: 3, hidden: 1, visible: 2, unpublished_latest: 1, assets: [] },
}))

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api')
  return {
    ...actual,
    api: {
      get: vi.fn(async (url: string) => {
        if (url.endsWith('/share-links')) return [
          { id: 'l1', title: 'Client cut', target_name: 'x', is_enabled: true, permission: 'comment', expires_at: null },
          { id: 'l2', title: 'Raw review', target_name: 'y', is_enabled: false, permission: 'view', expires_at: null },
        ]
        if (url.endsWith('/share-links/hidden')) return [{ link_id: 'l2', hidden: 4 }]
        return []
      }),
      post: vi.fn(async (url: string, body: unknown) => {
        server.posts.push([url, body])
        if (url.endsWith('/bulk/resolve')) return server.summary
        if (url.endsWith('/bulk/visibility')) return { changed: 2, unchanged: 1, asset_ids: [] }
        if (url.endsWith('/items')) return { added: 2, already_included: 0 }
        if (url.endsWith('/direct-share')) return { shared: 2, removed: 0 }
        return { updated: 1, deleted: 0 }
      }),
    },
  }
})

const mockViewState = vi.hoisted(() => ({ layout: 'grid' as 'grid' | 'list' }))
vi.mock('@/stores/view-store', () => ({
  useViewStore: () => ({
    layout: mockViewState.layout, cardSize: 'M', aspectRatio: 'landscape', thumbnailScale: 'fill',
    showCardInfo: true, titleLines: '2', flattenFolders: false, showFileSize: true, showUploader: true,
    sortKey: 'custom', sortDirection: 'asc',
  }),
}))

import { AssetGrid } from '@/components/projects/asset-grid'
import {
  BulkVisibilityProvider, HiddenMark, SelectionVisibilityActions, VisibilityToolbar,
  filterByVisibility, folderInfoFor, folderNameIn, type VisibilityRights,
} from '../bulk-visibility'

function asset(n: number, visibility: 'public' | 'internal' = 'public'): Asset {
  return {
    id: `a${n}`, project_id: 'p1', name: `Clip ${n}`, description: null, asset_type: 'video',
    status: 'in_review', rating: null, assignee_id: null, folder_id: null, due_date: null, keywords: [],
    created_by: 'u1', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
    deleted_at: null, visibility,
  }
}
const assets = [asset(1), asset(2, 'internal'), asset(3, 'internal')]
const folder = { id: 'f1', project_id: 'p1', parent_id: null, name: 'Raw', item_count: 2, created_at: '2026-01-01T00:00:00Z' } as unknown as Folder

const OWNER: VisibilityRights = { team: true, manager: true }
const EDITOR: VisibilityRights = { team: true, manager: false }
const CLIENT: VisibilityRights = { team: false, manager: false }

function Page({ rights, onDone = vi.fn(), onChanged = vi.fn() }: {
  rights: VisibilityRights; onDone?: (m: string) => void; onChanged?: () => void
}) {
  return (
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <BulkVisibilityProvider projectId="p1" rights={rights} onChanged={onChanged} onDone={onDone}>
        <AssetGrid
          assets={assets}
          folders={[folder]}
          projectId="p1"
          selectionShortcuts
          assetBadge={(a) => <HiddenMark asset={a} />}
          folderInfo={folderInfoFor(new Map([['f1', { folder_id: 'f1', total: 2, hidden: 2 }]]))}
          selectionExtras={(sel) => <SelectionVisibilityActions selection={sel} assets={assets} rights={rights} />}
          actions={<VisibilityToolbar rights={rights} currentFolderId={null} filter="all" onFilterChange={vi.fn()} />}
        />
      </BulkVisibilityProvider>
    </SWRConfig>
  )
}

function selectedCount(): number {
  const bar = screen.queryByText(/items? selected/i)
  return bar ? parseInt(bar.textContent!, 10) : 0
}

beforeEach(() => {
  server.posts = []
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
  }))
})
afterEach(() => vi.unstubAllGlobals())

/** Radix menus open on pointerdown, not click. */
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
}

describe('marks', () => {
  it('marks a hidden video, and nothing on a visible one', () => {
    render(<Page rights={OWNER} />)
    expect(screen.getAllByTestId('hidden-mark')).toHaveLength(2)
  })

  it('says how much of a folder is hidden', () => {
    render(<Page rights={OWNER} />)
    expect(screen.getByTestId('folder-hidden-info').textContent).toContain('hidden from client')
    const partly = folderInfoFor(new Map([['f1', { folder_id: 'f1', total: 12, hidden: 3 }]]))(folder)
    render(<p>{partly}</p>)
    expect(screen.getByText(/3 of 12 hidden/)).toBeTruthy()
    expect(folderInfoFor(new Map([['f1', { folder_id: 'f1', total: 5, hidden: 0 }]]))(folder)).toBeNull()
  })

  it('filters what the grid shows', () => {
    expect(filterByVisibility(assets, 'all')).toHaveLength(3)
    expect(filterByVisibility(assets, 'internal').map((a) => a.id)).toEqual(['a2', 'a3'])
    expect(filterByVisibility(assets, 'public').map((a) => a.id)).toEqual(['a1'])
  })

  it('finds the open folder’s name in the tree', () => {
    const tree = [{ id: 'f1', name: 'Raw', children: [{ id: 'f2', name: 'Day 2', children: [] }] }]
    expect(folderNameIn(tree, 'f2')).toBe('Day 2')
    expect(folderNameIn(tree, null)).toBeUndefined()
  })
})

describe('the selection bar', () => {
  it('offers show and publish to an owner only', () => {
    const { unmount } = render(<Page rights={OWNER} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    expect(screen.getByRole('button', { name: /^Show$/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /Publish latest/ })).toBeTruthy()
    unmount()

    render(<Page rights={EDITOR} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    expect(screen.getByRole('button', { name: /^Hide$/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /^Show$/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /Publish latest/ })).toBeNull()
  })

  it('offers nothing to a client', () => {
    render(<Page rights={CLIENT} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    expect(screen.queryByTestId('bulk-visibility-actions')).toBeNull()
    expect(screen.queryByRole('button', { name: /Client visibility/ })).toBeNull()
  })

  it('narrows a selection to the hidden videos', async () => {
    render(<Page rights={OWNER} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    expect(selectedCount()).toBe(4)          // three clips and the folder
    openMenu(screen.getByRole('button', { name: /Select/ }))
    fireEvent.click(await screen.findByText('Only hidden videos'))
    await waitFor(() => expect(selectedCount()).toBe(3))   // two hidden clips, and the folder stays
  })

  it('hides the selection after showing what it stands for', async () => {
    const onDone = vi.fn()
    const onChanged = vi.fn()
    render(<Page rights={OWNER} onDone={onDone} onChanged={onChanged} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    fireEvent.click(screen.getByRole('button', { name: /^Hide$/ }))
    expect(await screen.findByText(/2 videos will be hidden from the client/)).toBeTruthy()
    const resolve = server.posts.find(([url]) => url.endsWith('/bulk/resolve'))
    expect(resolve?.[1]).toEqual({ asset_ids: ['a1', 'a2', 'a3'], folder_ids: ['f1'] })
    await act(async () => { fireEvent.click(screen.getAllByRole('button', { name: /^Hide$/ }).at(-1)!) })
    await waitFor(() => expect(onDone).toHaveBeenCalledWith('Hid 2 videos'))
    expect(onChanged).toHaveBeenCalled()
    expect(server.posts.at(-1)).toEqual([
      '/ext/projects/p1/bulk/visibility',
      { selection: { asset_ids: ['a1', 'a2', 'a3'], folder_ids: ['f1'] }, visibility: 'internal' },
    ])
  })

  it('adds the selection to a share link picked from the list', async () => {
    const onDone = vi.fn()
    render(<Page rights={EDITOR} onDone={onDone} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    fireEvent.click(screen.getByRole('button', { name: /Add to link/ }))
    fireEvent.click(await screen.findByText('Client cut'))
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    expect(server.posts.at(-1)).toEqual([
      '/ext/share-links/l1/items', { asset_ids: ['a1', 'a2', 'a3'], folder_ids: ['f1'] },
    ])
  })

  it('shares the selection with a person by email', async () => {
    const onDone = vi.fn()
    render(<Page rights={EDITOR} onDone={onDone} />)
    fireEvent.keyDown(document.body, { key: 'a', metaKey: true })
    fireEvent.click(screen.getByRole('button', { name: /Share with/ }))
    fireEvent.change(await screen.findByPlaceholderText('name@company.com'), { target: { value: 'colourist@studio.hu' } })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /^Share$/ })) })
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    expect(server.posts.at(-1)).toEqual(['/ext/projects/p1/bulk/direct-share', {
      selection: { asset_ids: ['a1', 'a2', 'a3'], folder_ids: ['f1'] },
      email: 'colourist@studio.hu', permission: 'comment', notify: true,
    }])
  })
})

describe('the toolbar', () => {
  it('turns off several share links at once and shows their hidden counts', async () => {
    render(<Page rights={OWNER} />)
    openMenu(screen.getByRole('button', { name: /Client visibility/ }))
    fireEvent.click(await screen.findByText(/Manage share links/))
    expect(await screen.findByText('Raw review')).toBeTruthy()
    await waitFor(() => expect(screen.getByTitle('Hidden videos this link would show').textContent).toBe('4'))
    fireEvent.click(screen.getByLabelText('Pick all links'))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Turn off' })) })
    expect(server.posts.at(-1)).toEqual([
      '/ext/projects/p1/share-links/bulk', { link_ids: ['l1', 'l2'], is_enabled: false },
    ])
  })

  it('asks once more before deleting links', async () => {
    render(<Page rights={OWNER} />)
    openMenu(screen.getByRole('button', { name: /Client visibility/ }))
    fireEvent.click(await screen.findByText(/Manage share links/))
    await screen.findByText('Raw review')
    fireEvent.click(screen.getByLabelText('Pick all links'))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(server.posts.some(([url]) => url.endsWith('/share-links/bulk'))).toBe(false)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Delete 2 links for good/ })) })
    expect(server.posts.at(-1)).toEqual([
      '/ext/projects/p1/share-links/bulk', { link_ids: ['l1', 'l2'], action: 'delete' },
    ])
  })

  it('hides the whole project when no folder is open', async () => {
    render(<Page rights={EDITOR} />)
    openMenu(screen.getByRole('button', { name: /Client visibility/ }))
    fireEvent.click(await screen.findByText('Hide all from client'))
    await screen.findByText(/will be hidden from the client/)
    expect(server.posts.find(([url]) => url.endsWith('/bulk/resolve'))?.[1]).toEqual({ whole_project: true })
    expect(screen.queryByText('Show all to client')).toBeNull()
  })
})
