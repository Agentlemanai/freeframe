'use client'

/**
 * Garlomedia fork: in the compare view, the main comment panel shows either
 * version's comments. Reading the earlier version's notes while the new one
 * plays beside it is how you check that a fix landed: clicking a comment seeks
 * both pictures to that moment.
 *
 * Colours follow the compare view: the left version is sky, the right emerald.
 */

import * as React from 'react'
import { cn } from '@/lib/utils'

export function topLevelCount(comments: { parent_id?: string | null; deleted_at?: string | null }[]): number {
  return comments.filter((c) => !c.parent_id && !c.deleted_at).length
}

export function CompareCommentTabs({
  side, onChange, labelA, labelB, countA, countB,
}: {
  side: 'a' | 'b'
  onChange: (side: 'a' | 'b') => void
  labelA: string
  labelB: string
  countA: number
  countB: number
}) {
  const tab = (value: 'a' | 'b', label: string, count: number, hint: string) => {
    const active = side === value
    return (
      <button
        type="button"
        role="tab"
        aria-selected={active}
        title={hint}
        onClick={() => onChange(value)}
        className={cn(
          'flex flex-1 items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium transition-colors',
          active ? 'bg-bg-hover text-text-primary' : 'text-text-tertiary hover:text-text-secondary',
        )}
      >
        <span className={cn('h-2 w-2 rounded-full', value === 'a' ? 'bg-sky-500' : 'bg-emerald-500')} />
        {label} comments
        <span className="tabular-nums text-text-tertiary">{count}</span>
      </button>
    )
  }
  return (
    <div role="tablist" aria-label="Whose comments" className="flex shrink-0 gap-1 border-b border-border p-1.5">
      {tab('a', labelA, countA, 'Comments made on the left version; click one to see that moment in both')}
      {tab('b', labelB, countB, 'Comments made on the right version')}
    </div>
  )
}
